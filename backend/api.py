"""FastAPI layer: validation, auth headers, error mapping. Logic lives in service.py."""
from __future__ import annotations

import hmac
import logging
import time
from collections import defaultdict, deque
from urllib.parse import unquote

from fastapi import Depends, FastAPI, File, Header, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import ROOT, settings
from .cv_parser import MAX_BYTES, CVError
from .db import StoreError
from .service import AppError, JobHunterService, owner_from_token

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("jobhunter.api")

app = FastAPI(title="Agentic AI Job Hunter", version="1.0.0")
service = JobHunterService(settings)
_hits: dict[str, deque] = defaultdict(deque)


class HuntRequest(BaseModel):
    cv_id: str
    message: str = Field(min_length=3, max_length=500)


class StatusRequest(BaseModel):
    status: str


class LetterRequest(BaseModel):
    note: str = Field(default="", max_length=300)


class ApplyRequest(BaseModel):
    name: str = Field(default="", max_length=100)
    email: str = Field(default="", max_length=120)
    phone: str = Field(default="", max_length=40)
    linkedin: str = Field(default="", max_length=200)
    github: str = Field(default="", max_length=200)
    website: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=100)
    answers: dict[str, str] = Field(default_factory=dict, max_length=40)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    history: list[dict] = Field(default_factory=list, max_length=20)
    cv_id: str = ""


def owner(x_client_token: str | None = Header(default=None),
          x_access_code: str | None = Header(default=None)) -> str:
    if settings.access_code and not hmac.compare_digest(
            unquote(x_access_code or "").encode(), settings.access_code.encode()):
        raise AppError("Access code ghalat hai.", 403)
    return owner_from_token(x_client_token)


def limit(request: Request, who: str = Depends(owner)) -> str:
    """Best-effort limit for expensive routes (per server instance)."""
    key = request.client.host if request.client else who
    if settings.on_vercel:  # behind Vercel's proxy the real address is in this header
        key = request.headers.get("x-real-ip") or key
    window, current = _hits[key], time.time()
    while window and current - window[0] > 60:
        window.popleft()
    if len(window) >= 15:
        raise AppError("Bohot zyada requests. Aik minute baad try karein.", 429)
    window.append(current)
    return who


@app.exception_handler(AppError)
async def app_error(_: Request, exc: AppError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


@app.exception_handler(CVError)
async def cv_error(_: Request, exc: CVError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(StoreError)
async def store_error(_: Request, exc: StoreError):
    return JSONResponse({"detail": str(exc)}, status_code=502)


@app.get("/api/health")
def health():
    return service.health()


# Plain `def` routes run in a thread pool, so slow AI calls do not block the server.
@app.post("/api/cv")
def upload_cv(file: UploadFile = File(...), who: str = Depends(limit)):
    data = file.file.read(MAX_BYTES + 1)
    return service.upload_cv(who, file.filename or "cv", data)


@app.post("/api/hunt")
def hunt(body: HuntRequest, who: str = Depends(limit)):
    return StreamingResponse(service.hunt(who, body.cv_id, body.message),
                             media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs")
def list_jobs(easy_apply_only: bool = False, who: str = Depends(owner)):
    return {"jobs": service.jobs(who, easy_apply_only=easy_apply_only)}


@app.patch("/api/jobs/{job_id}")
def set_status(job_id: str, body: StatusRequest, who: str = Depends(owner)):
    return service.set_status(who, job_id, body.status)


@app.post("/api/jobs/{job_id}/letter")
def rewrite_letter(job_id: str, body: LetterRequest, who: str = Depends(limit)):
    return service.rewrite_letter(who, job_id, body.note)


@app.post("/api/jobs/{job_id}/auto-apply")
def auto_apply(job_id: str, body: ApplyRequest, sync: bool = False, who: str = Depends(limit)):
    if sync:
        return service.auto_apply(who, job_id, body.model_dump())
    return service.start_auto_apply(who, job_id, body.model_dump())


@app.get("/api/jobs/{job_id}/auto-apply/status")
def auto_apply_status(job_id: str, who: str = Depends(owner)):
    return service.get_auto_apply_status(who, job_id)


@app.get("/api/export.csv")
def export_csv(who: str = Depends(owner)):
    return Response(service.export_csv(who), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="my_jobs.csv"'})


@app.delete("/api/data")
def delete_data(who: str = Depends(owner)):
    service.delete_data(who)
    return {"ok": True}


@app.post("/api/chat")
def chat(body: ChatRequest, who: str = Depends(limit)):
    return service.chat(who, body.message, body.history, body.cv_id)


# Vercel serves public/ from its CDN; locally FastAPI serves it.
if not settings.on_vercel:
    app.mount("/", StaticFiles(directory=ROOT / "public", html=True), name="public")
