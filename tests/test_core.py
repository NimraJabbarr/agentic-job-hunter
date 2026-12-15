"""Offline tests: no keys and no internet needed."""
import io
import json
from dataclasses import replace

import pytest

from backend import job_sources
from backend.agents import matcher, searcher, writer
from backend.config import settings
from backend.cv_parser import CVError, extract_text, heuristic_profile
from backend.db import SQLiteStore, SupabaseStore
from backend.llm import Gemini, LLMError, parse_json
from backend.rag import Retriever, chunk_text
from backend.service import AppError, JobHunterService, owner_from_token
from backend.skills import find_skills

CV = ("Ali Example\nali@example.com\nSkills: Python, FastAPI, SQL, React, Git\n"
      "Projects: Built a REST API with FastAPI and PostgreSQL for a library system.\n")
NO_AI = Gemini("", (), "none")
OFFLINE = replace(settings, gemini_api_key="", serpapi_key="", jsearch_key="",
                  supabase_url="", supabase_key="", on_vercel=False)


def job(title="Python Intern", company="Acme", location="Lahore, Pakistan", remote=False,
        description="Python and FastAPI internship"):
    return job_sources.make_job(title=title, company=company, location=location, remote=remote,
                                description=description, url="https://example.com/j", source="test")


def test_roman_urdu_intent():
    intent = searcher.heuristic_intent("Mujhe Lahore me Internship chahiye", {"skills": ["Python"]})
    assert (intent["city"], intent["country_code"], intent["job_type"]) == ("Lahore", "pk", "internship")


def test_clean_filters_and_dedupes():
    intent = searcher.heuristic_intent("Lahore me internship", {})
    jobs = [job(), job(), job(location="Berlin"), job(title="Senior Architect"),
            job(title="Dev", remote=True, location="USA Only"),
            job(title="Remote Intern", remote=True, location="Worldwide")]
    assert [j["title"] for j in searcher.clean(jobs, intent)] == ["Python Intern", "Remote Intern"]


def test_unsafe_links_are_dropped():
    assert job_sources.make_job(title="x", company="y", location="", description="",
                                url="javascript:alert(1)", source="t") is None


def test_skill_detection_is_precise():
    assert find_skills("We go to market and excel at work with JavaScript") == ["JavaScript"]
    assert {"C++", "C#", "Node.js"} <= set(find_skills("C++, C#, Node.js"))


def test_scoring_prefers_the_relevant_job():
    profile = heuristic_profile(CV)
    intent = searcher.heuristic_intent("Lahore me python internship", profile)
    good, bad = job(), job(title="Senior Sales Manager", description="Sales and SEO", location="")
    for j in (good, bad):
        j.update(searcher.clean([dict(j)], intent)[0] if j is good else {"location_fit": "unknown"})
    assert matcher.rule_score(good, profile, intent)["score"] > matcher.rule_score(bad, profile, intent)["score"] + 30


def test_rag_keyword_retrieval():
    chunks = chunk_text("Cooking and painting hobbies.\n" * 5 + "FastAPI PostgreSQL project.", 80, 0)
    assert "FastAPI" in Retriever(chunks, None, NO_AI).search("FastAPI developer", 1)[0]


def test_long_lines_are_chunked():
    assert all(len(c) <= 700 for c in chunk_text("word " * 1000))


def test_parse_json_with_noise():
    assert parse_json('```json\n[{"a":1}]\n```') == [{"a": 1}]
    assert parse_json('Sure: {"a": 2} done') == {"a": 2}
    with pytest.raises(LLMError):
        parse_json("nothing here")


class Reply:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data
        self.text = json.dumps(data)
        self.content = self.text.encode()

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.replies.pop(0)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.replies.pop(0)


def test_gemini_retries_then_falls_back_to_next_model():
    ok = Reply(200, {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]})
    session = FakeSession([Reply(429), Reply(429), ok])
    llm = Gemini("k", ("big", "small"), "e", session=session, sleep=lambda s: None)
    assert llm.generate("x") == "hi"
    assert "small" in session.calls[-1][0] and "k" not in session.calls[-1][0].split("/")


def test_supabase_new_keys_use_apikey_header_only():
    assert "Authorization" not in SupabaseStore("https://x", "sb_secret_abc").headers
    assert "Authorization" in SupabaseStore("https://x", "eyJabc").headers


def test_bad_letters_are_rejected():
    assert not writer.is_valid("Dear [Hiring Manager], " + "word " * 100)
    assert "Python" in writer.template_letter(job(), {"name": "Ali", "skills": ["Python"]})
    assert writer.is_valid("Dear team, " + "word " * 100)


def test_cv_validation():
    assert "FastAPI" in extract_text("cv.txt", CV.encode())
    for name, data in (("cv.exe", b"x" * 200), ("cv.pdf", b"not a pdf"), ("cv.txt", b""), ("cv.txt", b"short")):
        with pytest.raises(CVError):
            extract_text(name, data)


def test_docx_with_table():
    from docx import Document

    doc, buffer = Document(), io.BytesIO()
    doc.add_paragraph("Ali Example, computer science student looking for an internship in Lahore.")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "Skills: Python and Django web development"
    doc.save(buffer)
    assert "Django" in extract_text("cv.docx", buffer.getvalue())


def test_store_isolation_and_status_is_kept(tmp_path):
    store = SQLiteStore(str(tmp_path / "db"))
    record = {**job(), "score": 80, "cover_letter": "old letter"}
    first = store.upsert_jobs("me", "cv", [record])[0]
    store.update_job("me", first["id"], {"status": "applied"})
    again = store.upsert_jobs("me", "cv", [{**record, "cover_letter": None}])[0]
    assert (again["id"], again["status"], again["cover_letter"]) == (first["id"], "applied", "old letter")
    assert store.list_jobs("someone-else") == []
    assert store.get_job("someone-else", first["id"]) is None
    store.delete_all("me")
    assert store.list_jobs("me") == []


def test_token_and_csv_safety(tmp_path):
    with pytest.raises(AppError):
        owner_from_token("short")
    service = JobHunterService(OFFLINE, llm=NO_AI, store=SQLiteStore(str(tmp_path / "db")))
    service.store.upsert_jobs("me", "cv", [{**job(title="=HYPERLINK(1)"), "score": 1}])
    assert "'=HYPERLINK(1)" in service.export_csv("me")


def test_full_hunt_pipeline(tmp_path, monkeypatch):
    pytest.importorskip("langgraph")
    broken = lambda q, i, k: (_ for _ in ()).throw(RuntimeError("HTTP 500"))
    monkeypatch.setattr(job_sources, "providers",
                        lambda s: [("Google Jobs", lambda q, i, k: [job()], "k"), ("Down", broken, "")])
    job_sources._cache.clear()
    service = JobHunterService(OFFLINE, llm=NO_AI, store=SQLiteStore(str(tmp_path / "db")))
    cv = service.upload_cv("me", "cv.txt", CV.encode())
    events = [json.loads(line) for line in service.hunt("me", cv["cv_id"], "Lahore me internship chahiye")]
    result = events[-1]
    assert result["type"] == "result", result
    assert result["jobs"][0]["title"] == "Python Intern" and result["jobs"][0]["cover_letter"]
    assert any("fail hua" in e.get("message", "") for e in events)
    assert service.chat("me", "best job?", [], cv["cv_id"])["mode"] == "offline"
    with pytest.raises(AppError):
        service.rewrite_letter("other", result["jobs"][0]["id"])


def test_section_heading_is_not_taken_as_name():
    assert heuristic_profile("Ali Example\nEducation\nBS CS")["name"] == "Ali Example"
    assert heuristic_profile("(header)\nEducation\nBS CS")["name"] == ""


def test_supabase_update_job_headers_payload_and_autoapply_graceful_store_error(monkeypatch, tmp_path):
    from backend import autoapply
    from backend.db import StoreError

    # 1. PATCH sends Content-Type, Prefer, and minimal status payload
    row = {"id": "job-1", "cv_id": "cv-1", "status": "saved", "data": {"title": "Dev"}}
    session = FakeSession([Reply(200, [row]), Reply(204, None)])
    store = SupabaseStore("https://x.supabase.co", "sb_secret_abc", session=session)
    updated = store.update_job("me", "job-1", {"status": "applied"})
    assert updated["status"] == "applied"
    method, url, kw = session.calls[-1]
    assert method == "PATCH"
    assert kw["headers"]["Content-Type"] == "application/json"
    assert kw["headers"]["Prefer"] == "return=minimal"
    assert kw["json"]["status"] == "applied"
    assert "data" not in kw["json"]

    # 2. If status causes 400 alongside data changes, retry data-only PATCH
    session2 = FakeSession([Reply(200, [row]), Reply(400, {"message": "bad status"}), Reply(204, None)])
    store2 = SupabaseStore("https://x.supabase.co", "sb_secret_abc", session=session2)
    updated2 = store2.update_job("me", "job-1", {"status": "failed_verification", "cover_letter": "Hi"})
    assert updated2["cover_letter"] == "Hi"
    assert "status" not in session2.calls[-1][2]["json"]
    assert session2.calls[-1][2]["json"]["data"]["cover_letter"] == "Hi"

    # 3. _run_auto_apply does not crash when store.update_job raises StoreError
    class BrokenStatusStore(SQLiteStore):
        def update_job(self, owner, job_id, changes):
            raise StoreError("Supabase error 400", status_code=400)

    svc = JobHunterService(OFFLINE, llm=NO_AI, store=BrokenStatusStore(str(tmp_path / "db")))
    monkeypatch.setattr(autoapply, "run", lambda *a, **kw: {"status": "applied", "steps": ["done"], "message": "ok"})
    res = svc._run_auto_apply("me", {"id": "job-1", "url": "https://example.com"}, {"cover_file": ""})
    assert res["status"] == "applied"


def test_smart_mode_easy_apply_filtering(tmp_path):
    assert job_sources.is_aggregator_url("https://jobicy.com/jobs/python-dev") is True
    assert job_sources.is_aggregator_url("https://remotive.com/remote-jobs/python") is True
    assert job_sources.is_aggregator_url("https://www.jobleads.com/job/123") is True
    assert job_sources.is_aggregator_url("https://www.expertini.com/jobs/data-science-intern") is True
    assert job_sources.is_direct_ats_url("https://boards.greenhouse.io/acme/jobs/1") is True
    assert job_sources.is_direct_ats_url("https://jobs.lever.co/acme/123") is True
    assert job_sources.is_direct_ats_url("https://apply.workable.com/acme/j/123") is True

    easy = job_sources.make_job(
        title="Backend Intern", company="Acme", location="Remote",
        description="Python", url="https://boards.greenhouse.io/acme/jobs/1", source="Google Jobs"
    )
    jobicy_job = job_sources.make_job(
        title="Remote Python", company="Beta", location="Worldwide",
        description="Python", url="https://jobicy.com/jobs/123", source="Jobicy"
    )
    remotive_job = job_sources.make_job(
        title="Remote Dev", company="Gamma", location="Worldwide",
        description="Python", url="https://remotive.com/remote-jobs/123", source="Remotive"
    )
    assert easy["auto_applicable"] is True and easy["direct_apply_only"] is False
    assert jobicy_job["auto_applicable"] is False and jobicy_job["direct_apply_only"] is True
    assert remotive_job["auto_applicable"] is False and remotive_job["direct_apply_only"] is True

    store = SQLiteStore(str(tmp_path / "db"))
    svc = JobHunterService(OFFLINE, llm=NO_AI, store=store)
    store.upsert_jobs("me", "cv-1", [{**easy, "score": 70}, {**jobicy_job, "score": 90}, {**remotive_job, "score": 85}])
    assert len(svc.jobs("me")) == 3
    filtered = svc.jobs("me", easy_apply_only=True)
    assert [j["title"] for j in filtered] == ["Backend Intern"]


def test_supabase_status_constraint_fallback_and_failed_status_saved(monkeypatch, tmp_path):
    from backend import autoapply

    # Status-only update hitting 400 constraint error falls back to data.last_apply_status
    row = {"id": "job-1", "cv_id": "cv-1", "status": "saved", "data": {"title": "Dev"}}
    session = FakeSession([Reply(200, [row]), Reply(400, {"message": "check constraint"}), Reply(204, None)])
    store = SupabaseStore("https://x.supabase.co", "sb_secret_abc", session=session)
    updated = store.update_job("me", "job-1", {"status": "failed_verification"})
    assert updated["status"] == "failed_verification"
    retry_json = session.calls[-1][2]["json"]
    assert "status" not in retry_json
    assert retry_json["data"]["last_apply_status"] == "failed_verification"
    # Reading back restores the status from data.last_apply_status
    restored = store._job({"id": "job-1", "cv_id": "cv-1", "status": "saved", "data": retry_json["data"]})
    assert restored["status"] == "failed_verification"

    # Subsequent failed/failed_verification updates on the same store skip the failing status PATCH
    session.replies.extend([Reply(200, [row]), Reply(204, None)])
    calls_before = len(session.calls)
    updated_again = store.update_job("me", "job-1", {"status": "failed"})
    assert updated_again["status"] == "failed"
    assert len(session.calls) - calls_before == 2  # GET + single data-only PATCH (no 400)
    assert session.calls[-1][2]["json"]["data"]["last_apply_status"] == "failed"

    # _run_auto_apply persists "failed" status + apply_error in SQLite
    sql_store = SQLiteStore(str(tmp_path / "db"))
    svc = JobHunterService(OFFLINE, llm=NO_AI, store=sql_store)
    saved = sql_store.upsert_jobs("me", "cv-1", [{**job(), "score": 80}])[0]
    monkeypatch.setattr(autoapply, "run", lambda *a, **kw: {"status": "failed", "steps": [], "message": "Login required"})
    res = svc._run_auto_apply("me", saved, {"cover_file": ""})
    assert res["status"] == "failed"
    db_job = sql_store.get_job("me", saved["id"])
    assert db_job["status"] == "failed"
    assert db_job["apply_error"] == "Login required"


def test_modal_interceptor_closes_blocking_dialog():
    from backend import autoapply as aa

    clicked = []
    pressed = []

    class FakeLoc:
        def __init__(self, count_val, has_submit=False, on_click=None):
            self._count = count_val
            self._has_submit = has_submit
            self._on_click = on_click
            self.first = self

        def count(self):
            return self._count

        def locator(self, sel):
            return FakeLoc(1 if self._has_submit else 0)

        def click(self, timeout=2000):
            if self._on_click:
                self._on_click()

    class FakeKeyboard:
        def press(self, key):
            pressed.append(key)

    class FakePage:
        def __init__(self, has_close=True, has_submit=False):
            self.has_close = has_close
            self.has_submit = has_submit
            self.keyboard = FakeKeyboard()

        def locator(self, sel):
            if "aria-label" in sel:
                return FakeLoc(1 if self.has_close else 0, on_click=lambda: clicked.append(sel))
            if "social-onboarding-modal" in sel or "dialog[open]" in sel:
                return FakeLoc(1, has_submit=self.has_submit)
            return FakeLoc(0)

        def wait_for_timeout(self, ms):
            pass

    steps = []
    assert aa._dismiss_blocking_modals(FakePage(has_close=True), steps) is True
    assert len(clicked) == 1 and "Popup modal band kiya" in steps

    assert aa._dismiss_blocking_modals(FakePage(has_close=False), steps) is True
    assert pressed == ["Escape"]

    # Should NOT dismiss a dialog that contains the form's submit button
    assert aa._dismiss_blocking_modals(FakePage(has_close=True, has_submit=True)) is False


def test_frontend_smart_mode_popups_and_tabs_present():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "public"
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    assert 'id="applyResultDialog"' in html
    assert 'id="tabEasy"' in html and 'id="tabManual"' in html
    assert "🎉 Mubarak ho! Aapki application successfully submit ho gayi. Aapki CV attach ho chuki hai." in js
    assert "showApplyResultPopup" in js
    assert '"expertini."' in js and '"jobicy."' in js and '"remotive."' in js
    assert "err.status === 400" in js
    assert "Yeh job auto-apply ke liye valid nahi hai, manually apply karein." in js


def test_direct_ats_sources_and_keywords(monkeypatch):
    # 1. All free direct ATS + remote providers are active even without API keys
    provider_names = [name for name, _, _ in job_sources.providers(OFFLINE)]
    for expected in ("Greenhouse", "Lever", "Ashby", "Himalayas", "Remotive", "Jobicy"):
        assert expected in provider_names

    # 2. resolve_apply_url prioritizes direct ATS links over generic links
    url, direct_only = job_sources.resolve_apply_url(
        "https://www.jobleads.com/job/1",
        options=[
            {"link": "https://example.org/careers/1"},
            {"link": "https://boards.greenhouse.io/stripe/jobs/99"},
        ],
    )
    assert url == "https://boards.greenhouse.io/stripe/jobs/99"
    assert direct_only is False

    # 3. Greenhouse, Lever, Ashby return auto-applicable Easy Apply jobs matching query
    monkeypatch.setattr(job_sources, "GREENHOUSE_BOARDS", ("stripe",))
    monkeypatch.setattr(job_sources, "LEVER_BOARDS", ("plaid",))
    monkeypatch.setattr(job_sources, "ASHBY_BOARDS", ("linear",))

    def fake_fetch(board_url):
        if "greenhouse.io" in board_url:
            return {"jobs": [
                {"title": "Python Backend Engineer", "location": {"name": "Remote"},
                 "content": "<p>FastAPI & Python</p>", "absolute_url": "https://boards.greenhouse.io/stripe/jobs/1",
                 "updated_at": "2026-12-01T00:00:00Z"},
                {"title": "Account Executive", "location": {"name": "NYC"},
                 "content": "Sales", "absolute_url": "https://boards.greenhouse.io/stripe/jobs/2"},
            ]}
        if "lever.co" in board_url:
            return [
                {"text": "Python Platform Intern", "hostedUrl": "https://jobs.lever.co/plaid/abc",
                 "categories": {"location": "Remote", "commitment": "Intern"},
                 "descriptionPlain": "Python systems", "workplaceType": "remote", "createdAt": 1700000000000},
            ]
        if "ashbyhq.com" in board_url:
            return {"jobs": [
                {"title": "Senior Python Engineer", "location": "Remote",
                 "jobUrl": "https://jobs.ashbyhq.com/linear/xyz",
                 "descriptionPlain": "Python and SQL", "isRemote": True, "publishedAt": "2026-12-02"},
            ]}
        return None

    monkeypatch.setattr(job_sources, "_fetch_board_json", fake_fetch)
    gh_jobs = job_sources.greenhouse("Python", {})
    lv_jobs = job_sources.lever("Python", {})
    as_jobs = job_sources.ashby("Python", {})
    assert len(gh_jobs) == 1 and gh_jobs[0]["auto_applicable"] is True and gh_jobs[0]["source"] == "Greenhouse"
    assert len(lv_jobs) == 1 and lv_jobs[0]["auto_applicable"] is True and lv_jobs[0]["source"] == "Lever"
    assert len(as_jobs) == 1 and as_jobs[0]["auto_applicable"] is True and as_jobs[0]["source"] == "Ashby"

    # 4. Himalayas resolves direct ATS link and avoids aggregator via/source blocking
    monkeypatch.setattr(job_sources, "_get", lambda u, p, h=None: {"jobs": [{
        "title": "Python Developer", "companyName": "Acme",
        "locationRestrictions": ["Worldwide"], "description": "Python",
        "applicationLink": "https://boards.greenhouse.io/acme/jobs/7",
        "pubDate": "2026-12-05",
    }]})
    him_jobs = job_sources.himalayas("Python", {})
    assert len(him_jobs) == 1
    assert him_jobs[0]["auto_applicable"] is True
    assert him_jobs[0]["source"] == "Direct ATS" and him_jobs[0]["via"] == "Direct Apply"

    # 5. Searcher builds direct ATS keywords for keyed search providers
    intent = {"keywords": ["Python"], "city": "", "country": "", "country_code": "", "job_type": "internship", "remote": False}
    assert searcher.build_ats_queries(intent, 0) == ["Python internship greenhouse"]
    assert searcher.build_ats_queries(intent, 1) == ["Python internship lever", "Python internship ashby"]

    seen_calls = []
    monkeypatch.setattr(job_sources, "providers", lambda s: [("Google Jobs", lambda *a: [], "key"), ("Greenhouse", lambda *a: [], "")])
    monkeypatch.setattr(job_sources, "run_provider", lambda name, func, key, q, it: seen_calls.append((name, q)) or [])
    searcher.search(intent, 0, OFFLINE, lambda *a: None)
    assert ("Google Jobs", "Python internship") in seen_calls
    assert ("Google Jobs", "Python internship greenhouse") in seen_calls
    assert ("Greenhouse", "Python") in seen_calls
