"""Application use-cases, independent of the web framework (so they are easy to test)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import queue
import re
import threading
import uuid
from typing import Iterator

from pathlib import Path

from . import autoapply, chat, job_sources
from .agents import writer
from .config import ROOT
from .cv_parser import build_profile, extract_text, missing_profile_fields
from .db import STATUSES, StoreError, create_store
from .llm import Gemini
from .rag import Retriever, chunk_text

log = logging.getLogger("jobhunter")


class AppError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def owner_from_token(token: str | None) -> str:
    if not token or not re.fullmatch(r"[A-Za-z0-9-]{24,80}", token):
        raise AppError("Browser session token missing. Page refresh karein.", 401)
    return hashlib.sha256(token.encode()).hexdigest()


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise AppError("Record nahi mila.", 404) from exc


class JobHunterService:
    def __init__(self, settings, llm: Gemini | None = None, store=None):
        self.settings = settings
        self.llm = llm or Gemini(settings.gemini_api_key, settings.gemini_models, settings.embedding_model)
        self.store = store or create_store(settings)
        self._apply_tasks: dict[tuple[str, str], dict] = {}
        self._apply_lock = threading.Lock()

    def health(self) -> dict:
        return {"ok": True, "gemini": self.llm.available, "database": self.store.name,
                "sources": [name for name, _, _ in job_sources.providers(self.settings)],
                "access_code_required": bool(self.settings.access_code),
                "temporary_storage": self.settings.on_vercel and self.store.name == "sqlite"}

    # ---------- CV ----------
    def upload_cv(self, owner: str, filename: str, data: bytes) -> dict:
        text = extract_text(filename, data)
        chunks = chunk_text(text)
        cv = {"filename": filename[:120], "profile": build_profile(text, self.llm),
              "chunks": chunks, "vectors": self.llm.embed(chunks)}
        saved = self.store.save_cv(owner, cv)
        self._keep_original(saved["id"], filename, data)
        return {"cv_id": saved["id"], "profile": saved["profile"], "chunks": len(chunks),
                "rag": "embeddings" if saved["vectors"] else "keyword",
                "missing": missing_profile_fields(saved["profile"])}

    @staticmethod
    def _keep_original(cv_id: str, filename: str, data: bytes) -> None:
        """Keep the original file so Auto Apply can upload the real CV (local server only)."""
        ext = Path(filename).suffix.lower()
        if ext not in (".pdf", ".docx", ".txt"):
            return
        try:
            folder = ROOT / "data" / "cvs"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{cv_id}{ext}").write_bytes(data)
        except OSError:
            log.warning("Could not keep original CV file")

    def _prepare_auto_apply(self, owner: str, job_id: str, extra: dict) -> tuple[dict, dict]:
        if self.settings.on_vercel:
            raise AppError("Auto Apply ke liye browser chahiye: app apne computer par chalayein (run.bat).", 501)
        job = self.store.get_job(owner, _uuid(job_id))
        if not job:
            raise AppError("Job nahi mili.", 404)
        if not re.match(r"https?://", job.get("url") or ""):
            raise AppError("Is job ka apply link nahi hai.")
        if job.get("direct_apply_only") or job_sources.is_aggregator_url(job.get("url")):
            raise AppError("Direct Apply Only: aggregator site par manual apply karein (View link).", 400)
        cv = self._cv(owner, job["cv_id"])
        profile = cv["profile"]
        data = {k: (extra.get(k) or profile.get(k) or "").strip() for k in ("name", "email", "phone")}
        data.update({k: (extra.get(k) or profile.get(k) or "").strip() for k in ("linkedin", "github", "website", "location")})
        data["summary"] = profile.get("summary", "")
        data["skills"] = profile.get("skills") or []
        data["work_history"] = profile.get("work_history") or []
        data["education"] = profile.get("education") or []
        data["country"] = data["location"].split(",")[-1].strip() if "," in data["location"] else ""
        data["answers"] = {str(k)[:80]: str(v)[:200] for k, v in (extra.get("answers") or {}).items()}
        lacking = [k for k in ("name", "email", "phone") if not data[k]]
        if lacking:
            raise AppError("Yeh cheez CV mein nahi mili, please add karein: " + ", ".join(lacking), 422)
        files = sorted((ROOT / "data" / "cvs").glob(f"{_uuid(job['cv_id'])}.*"))
        if not files:
            raise AppError("Asli CV file nahi mili. CV dobara upload karein.", 404)
        data["resume_file"] = str(files[0])
        if not job.get("cover_letter"):
            job = {**self.rewrite_letter(owner, job_id)}
        data["cover_letter"] = job.get("cover_letter") or ""
        data["cover_file"] = autoapply.cover_letter_file(data["cover_letter"]) if data["cover_letter"] else ""
        return job, data

    def _run_auto_apply(self, owner: str, job: dict, data: dict, status_callback=None) -> dict:
        try:
            result = autoapply.run(
                job["url"], data, autoapply.headless_default(),
                str(ROOT / "data" / "browser_profile"),
                status_callback=status_callback,
            )
        except autoapply.ApplyError as exc:
            result = {"status": "failed", "steps": [], "message": str(exc)}
        except Exception:
            log.exception("Auto apply crashed")
            result = {"status": "failed", "steps": [], "message": "Browser automation fail ho gayi. Server log dekhein."}
        finally:
            if data.get("cover_file"):
                Path(data["cover_file"]).unlink(missing_ok=True)
        if result["status"] in ("applied", "failed_verification", "failed"):
            changes = {"status": result["status"]}
            if result["status"] != "applied" and result.get("message"):
                changes["apply_error"] = result["message"]
            try:
                self.store.update_job(owner, job["id"], changes)
            except StoreError as exc:
                log.warning("Job %s ka status '%s' DB mein save nahi ho saka: %s",
                            job["id"], result["status"], exc)
        return result

    def auto_apply(self, owner: str, job_id: str, extra: dict, status_callback=None) -> dict:
        job, data = self._prepare_auto_apply(owner, job_id, extra)
        return self._run_auto_apply(owner, job, data, status_callback=status_callback)

    def start_auto_apply(self, owner: str, job_id: str, extra: dict) -> dict:
        job, data = self._prepare_auto_apply(owner, job_id, extra)
        key = (owner, job["id"])
        with self._apply_lock:
            self._apply_tasks[key] = {"status": "running", "message": "Starting browser...", "steps": []}

        def on_status(payload: dict) -> None:
            with self._apply_lock:
                self._apply_tasks[key] = payload

        def worker() -> None:
            final = self._run_auto_apply(owner, job, data, status_callback=on_status)
            with self._apply_lock:
                self._apply_tasks[key] = final

        threading.Thread(target=worker, daemon=True).start()
        return {"status": "running", "job_id": job["id"]}

    def get_auto_apply_status(self, owner: str, job_id: str) -> dict:
        key = (owner, _uuid(job_id))
        with self._apply_lock:
            return dict(self._apply_tasks.get(key, {"status": "idle"}))

    def _cv(self, owner: str, cv_id: str) -> dict:
        cv = self.store.get_cv(owner, _uuid(cv_id))
        if not cv:
            raise AppError("CV nahi mili. Dobara upload karein.", 404)
        return cv

    # ---------- Hunt (streams NDJSON events so the UI updates live) ----------
    def hunt(self, owner: str, cv_id: str, message: str) -> Iterator[str]:
        message = (message or "").strip()[:500]
        if len(message) < 3:
            raise AppError("Batayein aap ko kaisi job chahiye.")
        cv = self._cv(owner, cv_id)  # fail early with a normal HTTP error
        events: queue.Queue = queue.Queue()

        def emit(agent: str, text: str, state: str = "log") -> None:
            events.put({"type": "agent", "agent": agent, "message": text, "state": state})

        def run() -> None:
            try:
                from .graph import build_graph

                retriever = Retriever(cv["chunks"], cv.get("vectors"), self.llm)
                app = build_graph(owner=owner, cv=cv, retriever=retriever, llm=self.llm,
                                  store=self.store, settings=self.settings, emit=emit)
                result = app.invoke({"message": message})
                events.put({"type": "result", "jobs": result["saved"], "summary": result["summary"]})
            except StoreError as exc:
                events.put({"type": "error", "message": str(exc)})
            except Exception:
                log.exception("Hunt failed")
                events.put({"type": "error", "message": "Hunt fail ho gaya. Server terminal ka log dekhein."})
            finally:
                events.put(None)

        def stream() -> Iterator[str]:
            threading.Thread(target=run, daemon=True).start()
            while True:
                try:
                    event = events.get(timeout=10)
                except queue.Empty:
                    event = {"type": "ping"}  # keeps proxies from closing an idle stream
                if event is None:
                    return
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return stream()

    # ---------- Tracker ----------
    def jobs(self, owner: str, easy_apply_only: bool = False) -> list[dict]:
        all_jobs = self.store.list_jobs(owner)
        if easy_apply_only:
            return [j for j in all_jobs if job_sources.is_auto_applicable(j)]
        return all_jobs

    def set_status(self, owner: str, job_id: str, status: str) -> dict:
        if status not in STATUSES:
            raise AppError("Invalid status.")
        job = self.store.update_job(owner, _uuid(job_id), {"status": status})
        if not job:
            raise AppError("Job nahi mili.", 404)
        return job

    def rewrite_letter(self, owner: str, job_id: str, note: str = "") -> dict:
        job = self.store.get_job(owner, _uuid(job_id))
        if not job:
            raise AppError("Job nahi mili.", 404)
        cv = self._cv(owner, job["cv_id"])
        retriever = Retriever(cv["chunks"], cv.get("vectors"), self.llm)
        job["evidence"] = retriever.search(f"{job['title']}\n{job.get('description', '')[:800]}", 3)
        extra = f"Candidate's extra request: {note[:300]}" if note.strip() else ""
        previous_kind = job.get("letter_by")
        writer.write_letters([job], cv["profile"], self.llm, lambda *a, **k: None, extra)
        if job["letter_by"] == "template" and previous_kind == "ai":
            # Never overwrite a good AI letter with the basic fallback.
            raise AppError("AI abhi available nahi. Aap ka purana letter mehfooz hai.", 503)
        return self.store.update_job(owner, job["id"], {
            "cover_letter": job["cover_letter"], "letter_by": job["letter_by"]})

    def export_csv(self, owner: str) -> str:
        columns = ("title", "company", "location", "score", "status", "source", "url", "posted", "cover_letter")
        out = io.StringIO()
        sheet = csv.writer(out)
        sheet.writerow(columns)
        for job in self.store.list_jobs(owner):
            row = [str(job.get(c) or "") for c in columns]
            # Stop spreadsheet formula injection from scraped text.
            sheet.writerow([f"'{v}" if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in row])
        return "﻿" + out.getvalue()

    def delete_data(self, owner: str) -> None:
        self.store.delete_all(owner)

    # ---------- Chat ----------
    def chat(self, owner: str, message: str, history: list[dict], cv_id: str = "") -> dict:
        message = (message or "").strip()[:1000]
        if not message:
            raise AppError("Message likhein.")
        cv = self.store.get_cv(owner, _uuid(cv_id)) if cv_id else None
        clean = [{"role": "user" if m.get("role") == "user" else "assistant",
                  "content": str(m.get("content", ""))} for m in history[-6:] if isinstance(m, dict)]
        return chat.answer(message, clean, cv, self.store.list_jobs(owner), self.llm)
