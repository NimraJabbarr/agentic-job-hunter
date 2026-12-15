"""Storage with two interchangeable backends: Supabase (cloud) and SQLite (zero setup).

Every query is filtered by `owner`, a hash of the browser's private token.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger("jobhunter.db")

STATUSES = ("saved", "applied", "interview", "offer", "rejected", "failed_verification", "failed")


class StoreError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteStore:
    name = "sqlite"

    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self._db() as db:
            db.executescript("""
            create table if not exists cvs(id text primary key, owner text, data text, created_at text);
            create table if not exists jobs(id text primary key, owner text, fingerprint text,
                cv_id text, status text, score integer, data text, updated_at text,
                unique(owner, fingerprint));
            """)

    @contextmanager
    def _db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def save_cv(self, owner: str, cv: dict) -> dict:
        record = {**cv, "id": str(uuid.uuid4())}
        with self._db() as db:
            db.execute("insert into cvs values(?,?,?,?)", (record["id"], owner, json.dumps(record), now()))
        return record

    def get_cv(self, owner: str, cv_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("select data from cvs where id=? and owner=?", (cv_id, owner)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _job(row) -> dict:
        return {**json.loads(row[3]), "id": row[0], "status": row[1], "cv_id": row[2]}

    def list_jobs(self, owner: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("select id,status,cv_id,data from jobs where owner=? "
                              "order by score desc, updated_at desc limit 200", (owner,)).fetchall()
        return [self._job(r) for r in rows]

    def get_job(self, owner: str, job_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("select id,status,cv_id,data from jobs where id=? and owner=?",
                             (job_id, owner)).fetchone()
        return self._job(row) if row else None

    def upsert_jobs(self, owner: str, cv_id: str, jobs: list[dict]) -> list[dict]:
        saved = []
        with self._db() as db:
            for job in jobs:
                old = db.execute("select id,status,cv_id,data from jobs where owner=? and fingerprint=?",
                                 (owner, job["fingerprint"])).fetchone()
                data = dict(job)
                if old and not data.get("cover_letter"):  # keep an earlier letter
                    previous = json.loads(old[3])
                    data["cover_letter"] = previous.get("cover_letter")
                    data["letter_by"] = previous.get("letter_by")
                job_id = old[0] if old else str(uuid.uuid4())
                status = old[1] if old else "saved"  # never reset "applied"
                db.execute("insert or replace into jobs values(?,?,?,?,?,?,?,?)",
                           (job_id, owner, job["fingerprint"], cv_id, status, job["score"],
                            json.dumps(data), now()))
                saved.append({**data, "id": job_id, "status": status, "cv_id": cv_id})
        return saved

    def update_job(self, owner: str, job_id: str, changes: dict) -> dict | None:
        job = self.get_job(owner, job_id)
        if not job:
            return None
        job.update(changes)
        data = {k: v for k, v in job.items() if k not in ("id", "status", "cv_id")}
        with self._db() as db:
            db.execute("update jobs set status=?, data=?, updated_at=? where id=? and owner=?",
                       (job["status"], json.dumps(data), now(), job_id, owner))
        return job

    def delete_all(self, owner: str) -> None:
        with self._db() as db:
            db.execute("delete from jobs where owner=?", (owner,))
            db.execute("delete from cvs where owner=?", (owner,))


class SupabaseStore:
    """Talks to Supabase's REST API (PostgREST). Server side only."""
    name = "supabase"

    def __init__(self, url: str, key: str, session: requests.Session | None = None):
        self.base = f"{url}/rest/v1"
        self.session = session or requests.Session()
        self.headers = {"apikey": key}
        if key.startswith("eyJ"):  # legacy JWT keys also need the Authorization header
            self.headers["Authorization"] = f"Bearer {key}"
        self._legacy_status_constraint = False

    def _call(self, method: str, table: str, params=None, body=None, prefer: str = "") -> list:
        headers = {**self.headers, **({"Prefer": prefer} if prefer else {})}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            res = self.session.request(method, f"{self.base}/{table}", params=params, json=body,
                                       headers=headers, timeout=20)
        except requests.RequestException as exc:
            raise StoreError("Supabase se connection nahi ho saka. SUPABASE_URL check karein.") from exc
        if res.status_code >= 300:
            detail = (res.text or "")[:300].strip()
            log.warning("Supabase %s %s failed (%s): %s", method, table, res.status_code, detail)
            raise StoreError(
                f"Supabase error {res.status_code}. Key check karein aur supabase/schema.sql run karein.",
                status_code=res.status_code,
            )
        return res.json() if res.content else []

    def save_cv(self, owner: str, cv: dict) -> dict:
        record = {**cv, "id": str(uuid.uuid4())}
        self._call("POST", "cvs", body={"id": record["id"], "owner": owner, "data": record})
        return record

    def get_cv(self, owner: str, cv_id: str) -> dict | None:
        rows = self._call("GET", "cvs", {"id": f"eq.{cv_id}", "owner": f"eq.{owner}", "select": "data"})
        return rows[0]["data"] if rows else None

    @staticmethod
    def _job(row: dict) -> dict:
        data = row["data"] or {}
        status = row.get("status", "saved")
        if status == "saved" and data.get("last_apply_status") in STATUSES:
            status = data["last_apply_status"]
        return {**data, "id": row["id"], "status": status, "cv_id": row["cv_id"]}

    def _rows(self, owner: str, **filters) -> list[dict]:
        return self._call("GET", "jobs", {"owner": f"eq.{owner}", "select": "*",
                                          "order": "score.desc,updated_at.desc", "limit": "200", **filters})

    def list_jobs(self, owner: str) -> list[dict]:
        return [self._job(r) for r in self._rows(owner)]

    def get_job(self, owner: str, job_id: str) -> dict | None:
        rows = self._rows(owner, id=f"eq.{job_id}")
        return self._job(rows[0]) if rows else None

    def upsert_jobs(self, owner: str, cv_id: str, jobs: list[dict]) -> list[dict]:
        if not jobs:
            return []
        prints = ",".join(j["fingerprint"] for j in jobs)
        old = {r["fingerprint"]: r for r in self._rows(owner, fingerprint=f"in.({prints})")}
        body = []
        for job in jobs:
            previous = old.get(job["fingerprint"])
            data = dict(job)
            if previous and not data.get("cover_letter"):
                data["cover_letter"] = previous["data"].get("cover_letter")
                data["letter_by"] = previous["data"].get("letter_by")
            body.append({"id": previous["id"] if previous else str(uuid.uuid4()), "owner": owner,
                         "fingerprint": job["fingerprint"], "cv_id": cv_id,
                         "status": previous["status"] if previous else "saved",
                         "score": job["score"], "data": data, "updated_at": now()})
        rows = self._call("POST", "jobs", {"on_conflict": "owner,fingerprint"}, body,
                          "resolution=merge-duplicates,return=representation")
        return sorted((self._job(r) for r in rows), key=lambda j: -j["score"])

    def update_job(self, owner: str, job_id: str, changes: dict) -> dict | None:
        job = self.get_job(owner, job_id)
        if not job:
            return None
        job.update(changes)
        data = {k: v for k, v in job.items() if k not in ("id", "status", "cv_id")}
        if "status" in changes and changes["status"] in ("saved", "applied", "interview", "offer", "rejected"):
            data.pop("last_apply_status", None)
        data_changed = any(k not in ("id", "status", "cv_id") for k in changes)
        payload = {"status": job["status"], "updated_at": now()}
        if data_changed:
            payload["data"] = data
        params = {"id": f"eq.{job_id}", "owner": f"eq.{owner}"}
        if self._legacy_status_constraint and job["status"] in ("failed", "failed_verification"):
            fallback_data = {**data, "last_apply_status": job["status"]}
            self._call("PATCH", "jobs", params, {"data": fallback_data, "updated_at": now()},
                       prefer="return=minimal")
            return job
        try:
            self._call("PATCH", "jobs", params, payload, prefer="return=minimal")
        except StoreError as exc:
            if exc.status_code == 400 and "status" in payload:
                if job["status"] in ("failed", "failed_verification"):
                    self._legacy_status_constraint = True
                log.warning("Supabase PATCH status update failed (400), retrying data-only update for job %s "
                            "(re-run supabase/schema.sql to allow '%s' in jobs.status)", job_id, job["status"])
                fallback_data = {**data, "last_apply_status": job["status"]}
                self._call("PATCH", "jobs", params, {"data": fallback_data, "updated_at": now()},
                           prefer="return=minimal")
            else:
                raise
        return job

    def delete_all(self, owner: str) -> None:
        for table in ("jobs", "cvs"):
            self._call("DELETE", table, {"owner": f"eq.{owner}"})


def create_store(settings):
    if settings.supabase_url and settings.supabase_key:
        return SupabaseStore(settings.supabase_url, settings.supabase_key)
    return SQLiteStore(settings.sqlite_path)
