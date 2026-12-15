"""Tests for the Auto Apply bot. Pure-function tests run anywhere; browser tests use local mock
HTML forms (tests/fixtures) so no real website is touched. They are skipped if Chromium is missing."""
from pathlib import Path

import pytest

from backend import autoapply as aa
from backend.cv_parser import clean_entries, WORK_KEYS, build_profile, heuristic_profile, missing_profile_fields
from backend.llm import Gemini

FIXTURES = Path(__file__).parent / "fixtures"


def url(name: str) -> str:
    return (FIXTURES / name).as_uri()


# ---------- pure helpers ----------
def test_classify_common_fields():
    assert aa.classify("email address", "email") == "email"
    assert aa.classify("mobile number", "tel") == "phone"
    assert aa.classify("first name", "text") == "first_name"
    assert aa.classify("full name", "text") == "full_name"
    assert aa.classify("company name", "text") == ""
    assert aa.classify("technical skills", "text") == "skills"
    assert aa.classify("cover letter", "file") == "cover_file"
    assert aa.classify("resume", "file") == "resume"


def test_section_classification_is_separate_for_work_and_education():
    assert aa.classify_section("work", "company name") == "company"
    assert aa.classify_section("work", "job title") == "title"
    assert aa.classify_section("education", "university") == "school"
    assert aa.classify_section("education", "field of study") == "field"


def test_date_formatting_for_input_types():
    assert aa.format_date("Jan 2022", "month") == "2022-01"
    assert aa.format_date("03/2020", "date") == "2020-03-01"
    assert aa.format_date("2021", "month") == "2021-01"
    assert aa.format_date("2021", "text") == "2021"
    assert aa.format_date("Present", "month") == ""
    assert aa.is_present("Present") and aa.is_present("current")


def test_option_picking_ignores_placeholder():
    options = [("", "Select..."), ("usd", "USD"), ("pkr", "PKR")]
    assert aa.pick_option(options, ["pkr"]) == "pkr"
    assert aa.pick_option(options, ["gbp"]) is None
    assert aa.pick_option(options, ["select"]) is None


def test_answers_come_from_user_then_defaults():
    answers = {"Desired Salary Currency": "PKR"}
    assert aa.find_answer("Desired salary currency", answers) == ["PKR"]
    assert "other" in aa.find_answer("How did you hear about us?", {})
    assert aa.find_answer("Favourite colour", answers) == []


def test_cv_entries_are_cleaned():
    rows = clean_entries([{"company": "Acme", "title": "Dev", "extra": "x"}, "junk", {"company": "", "title": ""}],
                         WORK_KEYS, 5)
    assert rows == [{"company": "Acme", "title": "Dev", "start": "", "end": "", "description": ""}]
    assert clean_entries("not a list", WORK_KEYS, 5) == []


def test_cv_parser_strips_null_strings_and_maps_aliases():
    rows = clean_entries(
        [{"employer": "Beta", "role": "Engineer", "start_date": "2023", "end_date": "null", "description": "N/A"}],
        WORK_KEYS,
        5,
    )
    assert rows == [{"company": "Beta", "title": "Engineer", "start": "2023", "end": "", "description": ""}]

    class NullLLM(Gemini):
        available = True

        def __init__(self):
            pass

        def generate_json(self, prompt, system=""):
            return {
                "name": "Ali",
                "phone": "null",
                "location": "N/A",
                "skills": ["Python", "null"],
                "work_history": [{"company": "Acme", "title": "Dev", "start": "2022", "end": "null"}],
                "education": [{"university": "NUST", "degree": "BS", "major": "CS", "start": "2018", "end": "2022"}],
            }

    profile = build_profile("Ali\nali@example.com\n" + "Python developer. " * 10, NullLLM())
    assert profile["phone"] == ""
    assert profile["location"] == ""
    assert profile["skills"] == ["Python"]
    assert profile["work_history"][0]["end"] == ""
    assert profile["education"][0]["school"] == "NUST"
    assert profile["education"][0]["field"] == "CS"


def test_profile_gets_work_history_and_education_from_ai():
    class FakeLLM(Gemini):
        available = True

        def __init__(self):
            pass

        def generate_json(self, prompt, system=""):
            return {"name": "Ali", "skills": ["Python"],
                    "work_history": [{"company": "Acme", "title": "Dev", "start": "2022", "end": "Present"}],
                    "education": [{"school": "PU", "degree": "BSCS", "start": "2018", "end": "2022"}]}

    profile = build_profile("Ali Example\nali@example.com\n" + "Python developer. " * 10, FakeLLM())
    assert profile["work_history"][0]["company"] == "Acme"
    assert profile["education"][0]["school"] == "PU"
    assert profile["email"] == "ali@example.com"


def test_heuristic_cv_parser_ignores_dates_and_extracts_links_and_sections():
    cv_text = (
        "Sara Khan\n"
        "sara@example.com | +92 (300) 123-4567\n"
        "linkedin.com/in/sara-khan | github.com/sarakhan\n"
        "Work Experience\n"
        "Software Engineer at Acme Corp (Jan 2022 - Present)\n"
        "Education\n"
        "BS Computer Science, Lahore University (2018 - 2022)\n"
        "Skills\n"
        "Python, FastAPI, React\n"
    )
    profile = heuristic_profile(cv_text)
    assert profile["phone"] == "+92 (300) 123-4567"
    assert profile["linkedin"] == "https://linkedin.com/in/sara-khan"
    assert profile["github"] == "https://github.com/sarakhan"
    assert profile["work_history"] and profile["work_history"][0]["company"] == "Acme Corp"
    assert profile["education"] and "Lahore University" in profile["education"][0]["school"]
    assert missing_profile_fields(profile) == []
    assert "Phone Number" in missing_profile_fields({"name": "Ali", "email": "a@b.com"})


def test_has_form_ignores_jobleads_and_login_walls():
    class FakeLocator:
        def __init__(self, count_val):
            self._count = count_val

        def count(self):
            return self._count

    class FakePage:
        def __init__(self, url, has_password, has_email):
            self.url = url
            self._pw = has_password
            self._email = has_email

        def locator(self, selector):
            if "password" in selector:
                return FakeLocator(1 if self._pw else 0)
            return FakeLocator(1 if self._email else 0)

    assert aa._has_form(FakePage("https://www.jobleads.com/job/123", False, True)) is False
    assert aa._has_form(FakePage("https://ats.example.com/login", True, True)) is False
    assert aa._has_form(FakePage("https://ats.example.com/apply", False, True)) is True


def test_open_form_switches_to_new_tab_and_handles_same_tab_redirect(monkeypatch):
    class FakeBtn:
        def __init__(self, on_click, text="Apply now"):
            self._on_click = on_click
            self._text = text

        def inner_text(self):
            return self._text

        def get_attribute(self, _name):
            return None

        def is_visible(self):
            return True

        def scroll_into_view_if_needed(self, timeout=2000):
            pass

        def click(self, timeout=5000):
            self._on_click()

    class FakePage:
        def __init__(self, url):
            self.url = url
            self.brought_to_front = False
            self.load_states = []
            self.default_timeout = None

        def wait_for_load_state(self, state="load", timeout=None):
            self.load_states.append(state)

        def wait_for_timeout(self, _ms):
            pass

        def set_default_timeout(self, ms):
            self.default_timeout = ms

        def bring_to_front(self):
            self.brought_to_front = True

    class FakeExpectPage:
        def __init__(self, target_page=None):
            self.value = target_page

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            if exc_type is None and self.value is None:
                raise TimeoutError("no popup")
            return False

    class FakeContext:
        def __init__(self, target_page=None):
            self._target = target_page

        def expect_page(self, timeout=5000):
            return FakeExpectPage(self._target)

    # Case 1: JobLeads opens a new tab with the ATS form
    jobleads = FakePage("https://www.jobleads.com/job/123")
    ats_tab = FakePage("https://boards.greenhouse.io/acme/jobs/1")
    monkeypatch.setattr(aa, "_has_form", lambda p: "greenhouse.io" in p.url)
    monkeypatch.setattr(aa, "_apply_candidates", lambda p: [FakeBtn(lambda: None)] if p is jobleads else [])

    steps = []
    result_page = aa._open_form(jobleads, FakeContext(ats_tab), steps)
    assert result_page is ats_tab
    assert ats_tab.brought_to_front is True
    assert "domcontentloaded" in ats_tab.load_states
    assert any("naya tab khula" in s for s in steps)

    # Case 2: No new tab opens, same tab redirects to ATS form
    same_page = FakePage("https://www.jobleads.com/job/456")

    def redirect_same_tab():
        same_page.url = "https://boards.greenhouse.io/acme/jobs/2"

    monkeypatch.setattr(aa, "_apply_candidates", lambda p: [FakeBtn(redirect_same_tab)] if "jobleads" in p.url else [])
    steps2 = []
    result_page2 = aa._open_form(same_page, FakeContext(None), steps2)
    assert result_page2 is same_page
    assert any("usi tab mein redirect hua" in s for s in steps2)


def test_human_gate_detects_cloudflare_challenge_and_login():
    class FakeLocator:
        def __init__(self, count_val):
            self._count = count_val

        def count(self):
            return self._count

    class FakePage:
        def __init__(self, url, cf=False, pw=False, title="", body=""):
            self.url = url
            self._cf = cf
            self._pw = pw
            self._title = title
            self._body = body

        def locator(self, selector):
            if "challenges.cloudflare.com" in selector:
                return FakeLocator(1 if self._cf else 0)
            if "password" in selector:
                return FakeLocator(1 if self._pw else 0)
            return FakeLocator(0)

        def title(self):
            return self._title

        def inner_text(self, _sel):
            return self._body

    assert aa._human_gate(FakePage("https://www.jobleads.com/job/1", cf=True)) == "challenge"
    assert aa._human_gate(FakePage("https://www.jobleads.com/job/1", title="Just a moment...")) == "challenge"
    assert aa._human_gate(FakePage("https://www.jobleads.com/login", pw=True)) == "login"
    assert aa._human_gate(FakePage("https://www.jobleads.com/job/1?__cf_chl_rt_tk=abc", body="Data Science Intern")) is None


def test_pick_apply_url_prefers_direct_ats_over_jobleads():
    from backend.job_sources import _pick_apply_url

    options = [
        {"title": "Apply on JobLeads", "link": "https://www.jobleads.com/pk/job/123"},
        {"title": "Apply on Greenhouse", "link": "https://boards.greenhouse.io/acme/jobs/1"},
    ]
    assert _pick_apply_url(options, None) == "https://boards.greenhouse.io/acme/jobs/1"
    only_agg = [{"title": "Apply on JobLeads", "link": "https://www.jobleads.com/pk/job/123"}]
    assert _pick_apply_url(only_agg, None) == "https://www.jobleads.com/pk/job/123"


# ---------- browser tests against mock forms ----------
@pytest.fixture(scope="session")
def chromium_available():
    """Launch and close once. Closed before tests run, so aa.run() can start its own Playwright."""
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        with sync_api.sync_playwright() as p:
            p.chromium.launch(headless=True).close()
    except Exception as exc:  # browser not installed
        pytest.skip(f"Chromium not available: {exc}")


@pytest.fixture
def browser(chromium_available):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


@pytest.fixture
def data(tmp_path):
    resume = tmp_path / "cv.txt"
    resume.write_text("Ali Example CV")
    cover = tmp_path / "cover.txt"
    cover.write_text("Dear team")
    return {"name": "Ali Example", "email": "ali@example.com", "phone": "+923001234567",
            "resume_file": str(resume), "cover_file": str(cover), "cover_letter": "Dear team, I am keen.",
            "summary": "Python developer",
            "work_history": [
                {"company": "Acme", "title": "Developer", "start": "Jan 2022", "end": "Present", "description": ""},
                {"company": "Beta", "title": "Intern", "start": "2021", "end": "Dec 2021", "description": ""}],
            "education": [
                {"school": "PU Lahore", "degree": "BSCS", "start": "2018", "end": "2022", "field": ""},
                {"school": "College X", "degree": "FSc", "start": "2016", "end": "2018", "field": ""}],
            "answers": {"desired salary currency": "PKR", "authorized to work": "Yes"}}


def values(page, name):
    return page.eval_on_selector_all(f"[name='{name}']", "els => els.map(e => e.value)")


def test_fills_contact_work_education_selects_and_radios(browser, data):
    page = browser.new_page()
    page.goto(url("mock_ats.html"))
    filler = aa.FormFiller(page, data, [])
    assert filler.fill_all() > 0
    assert filler.missing == []
    assert values(page, "email") == ["ali@example.com"]
    assert values(page, "company") == ["Acme", "Beta"]  # "Add Position" was clicked for both entries
    assert values(page, "jtitle") == ["Developer", "Intern"]
    assert values(page, "wstart")[0] == "2022-01"
    assert values(page, "wend") == ["", "2021-12"]  # "Present" leaves the end date empty
    assert page.is_checked("input[name=current]") is True  # first job ticked as current
    assert values(page, "school") == ["PU Lahore", "College X"]  # existing block, then "add another"
    assert values(page, "degree") == ["BSCS", "FSc"]
    assert page.eval_on_selector("[name=currency]", "e => e.value") == "pkr"
    assert page.eval_on_selector("[name=source]", "e => e.value") == "jb"  # safe default
    assert page.is_checked("input[name=auth][value=yes]")
    assert page.is_checked("input[name=privacy]")
    assert page.eval_on_selector("[name=resume]", "e => e.files.length") == 1
    page.close()


def test_unknown_required_question_is_reported_not_guessed(browser, data):
    data["answers"] = {}
    page = browser.new_page()
    page.goto(url("mock_ats.html"))
    filler = aa.FormFiller(page, data, [])
    filler.fill_all()
    joined = " ".join(filler.missing).lower()
    assert "currency" in joined and "authorized" in joined
    assert page.eval_on_selector("[name=currency]", "e => e.value") == ""
    page.close()


def test_run_applies_when_site_confirms(chromium_available, data, tmp_path):
    out = aa.run(url("mock_ats.html"), data, True, str(tmp_path / "profile"))
    assert out["status"] == "applied", out


def test_run_follows_apply_link_from_job_description(chromium_available, data, tmp_path):
    out = aa.run(url("job_description.html"), data, True, str(tmp_path / "profile"))
    assert out["status"] == "applied", out


def test_run_reports_missing_answers_instead_of_submitting(chromium_available, data, tmp_path):
    data["answers"] = {}
    out = aa.run(url("mock_ats.html"), data, True, str(tmp_path / "profile"))
    assert out["status"] == "failed" and out["missing"]


def test_headless_switches_to_visible_on_captcha_and_marks_failed_verification(monkeypatch, data, tmp_path):
    """When headless=True hits a verification wall, it relaunches with headless=False,
    emits needs_manual_verification, and returns failed_verification if abandoned."""
    import playwright.sync_api as sync_api

    launch_calls = []

    class FakeLocator:
        def __init__(self, count_val=0):
            self._count = count_val

        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        def count(self):
            return self._count

    class FakePage:
        def __init__(self, url="https://example.com/apply"):
            self.url = url
            self._closed = False

        def set_default_timeout(self, _ms):
            pass

        def goto(self, url, wait_until="domcontentloaded"):
            self.url = url

        def wait_for_load_state(self, *_a, **_kw):
            pass

        def wait_for_timeout(self, _ms):
            pass

        def bring_to_front(self):
            pass

        def is_closed(self):
            return self._closed

        def locator(self, selector):
            if "recaptcha" in selector or "cf-turnstile" in selector:
                return FakeLocator(1)
            return FakeLocator(0)

        def title(self):
            return "Just a moment..."

        def inner_text(self, _sel):
            return "Verify you are human"

    class FakeContext:
        def __init__(self):
            self.pages = [FakePage()]
            self.saved_paths = []
            self.closed = False

        def new_page(self):
            return self.pages[0]

        def storage_state(self, path):
            self.saved_paths.append(path)

        def close(self):
            self.closed = True

    class FakePlaywright:
        class chromium:
            @staticmethod
            def launch_persistent_context(profile_dir, headless=False, **_kw):
                launch_calls.append((profile_dir, headless))
                return FakeContext()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePlaywright())
    # Simulate user abandoning the manual verification immediately (timeout=0 / wait_seconds=0)
    statuses = []
    out = aa.run(
        "https://example.com/apply",
        data,
        headless=True,
        profile_dir=str(tmp_path / "profile"),
        wait_seconds=0,
        status_callback=statuses.append,
    )
    assert launch_calls == [(str(tmp_path / "profile"), True), (str(tmp_path / "profile"), False)]
    assert any(s["status"] == "needs_manual_verification" for s in statuses)
    assert out["status"] == "failed_verification"


def test_persistent_context_saves_session_and_resumes_after_manual_verification(monkeypatch, data, tmp_path):
    """Mock launch_persistent_context and manual verification wait: once cleared, form fills and submits."""
    import playwright.sync_api as sync_api

    contexts = []

    class FakeLocator:
        def __init__(self, count_val=0):
            self._count = count_val

        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        def count(self):
            return self._count

        def click(self):
            pass

    class FakePage:
        def __init__(self):
            self.url = "https://boards.greenhouse.io/acme/jobs/1"
            self.gate_checks = 0

        def set_default_timeout(self, _ms):
            pass

        def goto(self, url, wait_until="domcontentloaded"):
            self.url = url

        def wait_for_load_state(self, *_a, **_kw):
            pass

        def wait_for_timeout(self, _ms):
            pass

        def bring_to_front(self):
            pass

        def is_closed(self):
            return False

        def locator(self, selector):
            if "submit" in selector:
                return FakeLocator(1)
            return FakeLocator(0)

        def get_by_role(self, *_a, **_kw):
            return FakeLocator(1)

        def inner_text(self, _sel):
            return "Thank you for applying!"

    class FakeContext:
        def __init__(self):
            self.pages = [FakePage()]
            self.saved_paths = []

        def new_page(self):
            return self.pages[0]

        def storage_state(self, path):
            self.saved_paths.append(path)

        def close(self):
            pass

    class FakePlaywright:
        class chromium:
            @staticmethod
            def launch_persistent_context(profile_dir, headless=False, **_kw):
                ctx = FakeContext()
                contexts.append((profile_dir, headless, ctx))
                return ctx

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    gate_sequence = iter(["challenge", None, None, None])
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePlaywright())
    monkeypatch.setattr(aa, "_human_gate", lambda _p: next(gate_sequence, None))
    monkeypatch.setattr(aa, "_has_form", lambda _p: True)
    monkeypatch.setattr(aa.FormFiller, "fill_all", lambda self: 3)

    statuses = []
    out = aa.run(
        "https://boards.greenhouse.io/acme/jobs/1",
        data,
        headless=False,
        profile_dir=str(tmp_path / "browser_profile"),
        wait_seconds=5,
        status_callback=statuses.append,
    )
    assert out["status"] == "applied"
    assert contexts[0][0] == str(tmp_path / "browser_profile")
    assert contexts[0][1] is False
    assert any(s["status"] == "needs_manual_verification" for s in statuses)
    assert any(s["status"] == "running" for s in statuses)
    assert str(tmp_path / "browser_profile" / "storage_state.json") in contexts[0][2].saved_paths


def test_resolve_apply_url_filters_aggregators_and_marks_direct_only(monkeypatch):
    from backend import job_sources

    # Direct URL passes through
    assert job_sources.resolve_apply_url("https://boards.greenhouse.io/acme/1") == (
        "https://boards.greenhouse.io/acme/1", False
    )
    # Embedded redirect param resolves to employer URL
    assert job_sources.resolve_apply_url(
        "https://www.indeed.com/rc/clk?url=https%3A%2F%2Fjobs.lever.co%2Facme%2F123"
    ) == ("https://jobs.lever.co/acme/123", False)

    # HTTP redirect resolves aggregator to employer URL
    class FakeResp:
        url = "https://apply.workable.com/acme/j/123"

    monkeypatch.setattr(job_sources.requests, "head", lambda *a, **kw: FakeResp())
    assert job_sources.resolve_apply_url("https://www.jobleads.com/job/999") == (
        "https://apply.workable.com/acme/j/123", False
    )

    # Unresolvable aggregator is marked Direct Apply Only
    monkeypatch.setattr(
        job_sources.requests,
        "head",
        lambda *a, **kw: type("R", (), {"url": "https://www.jobleads.com/login"})(),
    )
    url_out, direct_only = job_sources.resolve_apply_url("https://www.jobleads.com/job/999")
    assert url_out == "https://www.jobleads.com/job/999"
    assert direct_only is True
    job = job_sources.make_job(
        title="Dev", company="Acme", location="Remote", description="Python",
        url=url_out, source="test", direct_apply_only=direct_only,
    )
    assert job["direct_apply_only"] is True


def test_service_logs_failed_verification_and_blocks_direct_apply_only(monkeypatch, tmp_path):
    from dataclasses import replace
    from backend import autoapply
    from backend.config import settings
    from backend.db import SQLiteStore
    from backend.llm import Gemini
    from backend.service import AppError, JobHunterService

    store = SQLiteStore(str(tmp_path / "test.db"))
    svc = JobHunterService(replace(settings, on_vercel=False), Gemini("", (), "none"), store)
    owner = "owner-hash"
    cv = store.save_cv(owner, {"filename": "cv.txt", "profile": {"name": "Ali", "email": "a@b.com", "phone": "123"}, "chunks": ["cv"], "vectors": []})
    cv_dir = tmp_path / "cvs"
    cv_dir.mkdir()

    # Aggregator job is blocked with AppError
    agg_job = store.upsert_jobs(owner, cv["id"], [{
        "fingerprint": "fp-agg", "title": "Dev", "company": "Acme", "location": "Remote",
        "description": "Python", "url": "https://www.jobleads.com/job/1", "source": "Google Jobs",
        "score": 80, "direct_apply_only": True, "cover_letter": "Hi",
    }])[0]
    with pytest.raises(AppError, match="Direct Apply Only"):
        svc.auto_apply(owner, agg_job["id"], {})

    # Direct job that fails verification updates DB status to failed_verification
    direct_job = store.upsert_jobs(owner, cv["id"], [{
        "fingerprint": "fp-dir", "title": "Dev", "company": "Acme", "location": "Remote",
        "description": "Python", "url": "https://boards.greenhouse.io/acme/1", "source": "Google Jobs",
        "score": 85, "direct_apply_only": False, "cover_letter": "Hi",
    }])[0]
    monkeypatch.setattr(svc, "_prepare_auto_apply", lambda o, jid, ex: (direct_job, {"cover_file": ""}))
    monkeypatch.setattr(autoapply, "run", lambda *a, **kw: {"status": "failed_verification", "message": "Timed out", "steps": []})
    res = svc.auto_apply(owner, direct_job["id"], {})
    assert res["status"] == "failed_verification"
    assert store.get_job(owner, direct_job["id"])["status"] == "failed_verification"


def test_open_form_falls_back_to_js_click_and_html_inspection(monkeypatch):
    class FakeBtn:
        def __init__(self, on_force=None, on_eval=None, eval_urls=None):
            self._on_force = on_force
            self._on_eval = on_eval
            self._eval_urls = eval_urls or []

        def inner_text(self):
            return "Apply"

        def get_attribute(self, _name):
            return None

        def is_visible(self):
            return True

        def scroll_into_view_if_needed(self, timeout=2000):
            pass

        def click(self, timeout=5000, force=False):
            if force and self._on_force:
                self._on_force()

        def evaluate(self, script):
            if "el.click()" in script and self._on_eval:
                self._on_eval()
            if "getAttribute" in script:
                return self._eval_urls
            return None

    class FakePage:
        def __init__(self, url, dom_links=None, html=""):
            self.url = url
            self._dom_links = dom_links or []
            self._html = html

        def wait_for_load_state(self, *_a, **_kw):
            pass

        def wait_for_timeout(self, _ms):
            pass

        def goto(self, url, wait_until="domcontentloaded"):
            self.url = url

        def evaluate(self, script):
            if "querySelectorAll" in script:
                return self._dom_links
            return None

        def content(self):
            return self._html

    class FakeExpectPage:
        def __enter__(self):
            return type("P", (), {"value": None})()

        def __exit__(self, exc_type, *_a):
            if exc_type is None:
                raise TimeoutError("no popup")
            return False

    class FakeContext:
        def expect_page(self, timeout=3000):
            return FakeExpectPage()

    # Case 1: Normal click does nothing, force=True click triggers same-tab redirect
    p1 = FakePage("https://remotive.com/remote-jobs/dev-1")
    btn1 = FakeBtn(on_force=lambda: setattr(p1, "url", "https://boards.greenhouse.io/acme/jobs/1"))
    monkeypatch.setattr(aa, "_has_form", lambda p: "greenhouse.io" in p.url)
    monkeypatch.setattr(aa, "_apply_candidates", lambda p: [btn1] if "remotive.com" in p.url else [])
    steps1 = []
    out1 = aa._open_form(p1, FakeContext(), steps1)
    assert out1.url == "https://boards.greenhouse.io/acme/jobs/1"

    # Case 2: Both normal and JS clicks do nothing; HTML inspection finds target="_blank" ATS link
    p2 = FakePage(
        "https://remotive.com/remote-jobs/dev-2",
        dom_links=[{"href": "https://jobs.lever.co/acme/123", "txt": "Apply for this job", "blank": True}],
    )
    btn2 = FakeBtn()
    monkeypatch.setattr(aa, "_has_form", lambda p: "lever.co" in p.url)
    monkeypatch.setattr(aa, "_apply_candidates", lambda p: [btn2] if "remotive.com" in p.url else [])
    steps2 = []
    out2 = aa._open_form(p2, FakeContext(), steps2)
    assert out2.url == "https://jobs.lever.co/acme/123"
    assert any("HTML/JS link" in s for s in steps2)


def test_autoapply_returns_failed_reason_on_invalid_url_or_400(monkeypatch, tmp_path):
    from backend import autoapply as aa

    # Invalid URL returns structured failure without launching browser
    res_invalid = aa.run("not-a-valid-url", {"name": "A", "email": "a@b.com", "phone": "123"}, headless=True)
    assert res_invalid["status"] == "failed"
    assert res_invalid["reason"] == "Invalid URL / Form not found"

    # HTTP 400 from page.goto returns structured failure instead of crashing
    class FakeResp:
        status = 400

    class FakePage:
        url = "https://example.com/bad-job"

        def set_default_timeout(self, _ms):
            pass

        def goto(self, _url, wait_until="domcontentloaded"):
            return FakeResp()

        def content(self):
            return "<html><body>400 Bad Request</body></html>"

        def inner_text(self, _sel):
            return "400 Bad Request"

        def locator(self, _sel):
            return type("L", (), {"count": lambda self: 0})()

    class FakeContext:
        pages = [FakePage()]

        def storage_state(self, path=None):
            pass

        def close(self):
            pass

    class FakePW:
        def __enter__(self):
            return object()

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: FakePW())
    monkeypatch.setattr(aa, "_launch_context", lambda _p, _dir, _headless: FakeContext())
    monkeypatch.setattr(aa, "_save_storage_state", lambda _ctx, _dir: None)

    res_400 = aa.run(
        "https://example.com/bad-job",
        {"name": "A", "email": "a@b.com", "phone": "123"},
        headless=True,
        profile_dir=str(tmp_path / "prof"),
    )
    assert res_400["status"] == "failed"
    assert res_400["reason"] == "Invalid URL / Form not found"


def test_manual_submit_fills_skips_captcha_gate_and_waits_for_user(monkeypatch, data, tmp_path):
    """When manual_submit=True, bot fills form, skips CAPTCHA gate & auto-click, emits ready_to_submit,
    and marks applied as soon as confirmation text appears."""
    import playwright.sync_api as sync_api

    submit_clicks = []
    human_gate_calls = []

    class FakeLocator:
        def __init__(self, count_val=0):
            self._count = count_val

        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        def count(self):
            return self._count

        def scroll_into_view_if_needed(self, timeout=2000):
            pass

        def click(self):
            submit_clicks.append(True)

    class FakePage:
        def __init__(self):
            self.url = "https://jobs.ashbyhq.com/supabase/123/application"
            self._polls = 0
            self._closed = False

        def set_default_timeout(self, _ms):
            pass

        def goto(self, url, wait_until="domcontentloaded"):
            self.url = url
            return type("Resp", (), {"status": 200})()

        def wait_for_load_state(self, *_a, **_kw):
            pass

        def wait_for_timeout(self, _ms):
            pass

        def bring_to_front(self):
            pass

        def is_closed(self):
            return self._closed

        def locator(self, selector):
            if "recaptcha" in selector or "data-sitekey" in selector:
                return FakeLocator(1)  # CAPTCHA present on AshbyHQ form
            if "submit" in selector:
                return FakeLocator(1)
            return FakeLocator(0)

        def get_by_role(self, *_a, **_kw):
            return FakeLocator(1)

        def inner_text(self, _sel):
            self._polls += 1
            if self._polls >= 2:
                return "Thank you for applying! Your application has been submitted."
            return "Application form"

        def title(self):
            return "Apply"

    page = FakePage()

    class FakeContext:
        pages = [page]

        def new_page(self):
            return page

        def storage_state(self, path=None):
            pass

        def close(self):
            pass

    class FakePW:
        def __enter__(self):
            return object()

        def __exit__(self, *_a):
            pass

    class FakeFiller:
        def __init__(self, _page, _data, _steps):
            self.missing = []

        def fill_all(self):
            return 5

    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePW())
    monkeypatch.setattr(aa, "_launch_context", lambda _p, _dir, _headless: FakeContext())
    monkeypatch.setattr(aa, "_save_storage_state", lambda _ctx, _dir: None)
    monkeypatch.setattr(aa, "_open_form", lambda p, _ctx, _steps: p)
    monkeypatch.setattr(aa, "_has_form", lambda _p: True)
    monkeypatch.setattr(aa, "_human_gate", lambda _p: None)
    monkeypatch.setattr(aa, "_handle_human_gate", lambda *a, **kw: human_gate_calls.append(a))
    monkeypatch.setattr(aa, "FormFiller", FakeFiller)

    statuses = []
    out = aa.run(
        "https://jobs.ashbyhq.com/supabase/123",
        data,
        headless=False,
        profile_dir=str(tmp_path / "prof"),
        wait_seconds=10,
        status_callback=statuses.append,
        manual_submit=True,
    )
    assert out["status"] == "applied"
    assert submit_clicks == []  # Bot did NOT click submit
    assert human_gate_calls == []  # Bot did NOT block on CAPTCHA_SELECTOR
    assert any(s["status"] == "ready_to_submit" for s in statuses)


def test_manual_submit_returns_failed_when_browser_closed(monkeypatch, data, tmp_path):
    class ClosedPage:
        def bring_to_front(self):
            pass

        def is_closed(self):
            return True

    steps = []
    outcome = aa._wait_for_manual_submit(ClosedPage(), 5, steps)
    assert outcome == "abandoned"


def test_classify_country_cover_letter_and_referrer():
    assert aa.classify("passport country", "text") == "country"
    assert aa.classify("country of residence", "text") == "country"
    assert aa.classify("city location", "text") == "location"
    assert aa.classify("why would you like to work with us and in this role?", "textarea") == "cover_letter"
    assert aa.classify("referrer name (if relevant)", "text") == ""
    assert aa.classify("full name", "text") == "full_name"


def test_default_answers_and_dummy_text_for():
    assert "yes" in aa.find_answer("Are you over the age of 18?", {})
    assert "yes" in aa.find_answer("Will you require employer sponsorship for a visa or work authorization?", {})
    assert "linkedin" in aa.find_answer("Where did you hear about this vacancy?", {})

    data = {"cover_letter": "I love building backend systems.", "summary": "Python dev", "location": "Sahiwal, Pakistan"}
    assert aa.dummy_text_for({"text": "x / twitter profile", "type": "url", "tag": "input"}, data) == "https://x.com"
    assert aa.dummy_text_for({"text": "x / twitter profile", "type": "text", "tag": "input"}, data) == "N/A"
    assert aa.dummy_text_for({"text": "referrer name (if relevant)", "type": "text", "tag": "input"}, data) == "N/A"
    assert aa.dummy_text_for({"text": "expected compensation", "type": "text", "tag": "input"}, data) == "100000"
    assert aa.dummy_text_for({"text": "expected compensation", "type": "number", "tag": "input"}, data) == "100000"
    assert aa.dummy_text_for({"text": "tell us more", "type": "textarea", "tag": "textarea"}, data) == "I love building backend systems."


def test_fill_defaults_handles_checkbox_groups_custom_radios_and_unknown_fields():
    checked_boxes = []
    filled_values = []
    clicked_custom = []

    class FakeEl:
        def __init__(self, info, options=None):
            self._info = info
            self._options = options or []

        def evaluate(self, script):
            if "[...e.options]" in script:
                return self._options
            if "selectedIndex" in script:
                return False
            if "e.click()" in script:
                checked_boxes.append(self._info["own"] or self._info["question"])
                return None
            return self._info

        def check(self, force=False):
            checked_boxes.append(self._info["own"] or self._info["question"])

        def fill(self, val):
            filled_values.append((self._info["question"], val))

        def select_option(self, val):
            filled_values.append((self._info["question"], val))

    class FakeGroupBtn:
        def __init__(self, label):
            self._label = label

        def click(self, timeout=3000):
            clicked_custom.append(self._label)

    class FakeGroupLoc:
        def __init__(self, grp_info, labels):
            self._grp_info = grp_info
            self._labels = labels

        def count(self):
            return 1

        def nth(self, idx):
            if idx == 0 and isinstance(self._labels, list):
                return self
            return FakeGroupBtn(self._labels[idx])

        def evaluate(self, _script):
            return self._grp_info

        def locator(self, _sel):
            return type("Btns", (), {"nth": lambda _s, i: FakeGroupBtn(self._labels[i])})()

    fields_list = [
        FakeEl({"text": "passport country", "own": "passport country", "group": "", "question": "Passport Country",
                "name": "passport", "section": "", "type": "text", "tag": "input", "required": True,
                "visible": True, "filled": False, "checked": False}),
        FakeEl({"text": "referrer name (if relevant)", "own": "referrer name", "group": "", "question": "Referrer name",
                "name": "referrer", "section": "", "type": "text", "tag": "input", "required": False,
                "visible": True, "filled": False, "checked": False}),
        FakeEl({"text": "where did you hear about this vacancy? supabase", "own": "supabase platform / newsletter",
                "group": "where did you hear about this vacancy?", "question": "Supabase", "name": "hear1",
                "section": "", "type": "checkbox", "tag": "input", "required": True,
                "visible": True, "filled": False, "checked": False}),
        FakeEl({"text": "where did you hear about this vacancy? linkedin", "own": "linkedin",
                "group": "where did you hear about this vacancy?", "question": "Linkedin", "name": "hear2",
                "section": "", "type": "checkbox", "tag": "input", "required": True,
                "visible": True, "filled": False, "checked": False}),
        FakeEl({"text": "favorite framework", "own": "favorite framework", "group": "", "question": "Favorite framework",
                "name": "fw", "section": "", "type": "select-one", "tag": "select", "required": True,
                "visible": True, "filled": False, "checked": False},
               options=[("", "Select..."), ("pg", "Postgres"), ("py", "Python")]),
    ]

    grp_info = {"question": "Are you over the age of 18?", "anyChecked": False, "opts": [("0", "Yes"), ("1", "No")]}

    class FakePage:
        def locator(self, sel):
            if "role=radiogroup" in sel:
                return FakeGroupLoc(grp_info, ["Yes", "No"])
            return type("Empty", (), {"count": lambda _s: 0})()

    fake_page = FakePage()
    filler = aa.FormFiller(
        fake_page,
        {"name": "Nimra Jabbar", "email": "n@example.com", "location": "Sahiwal, Pakistan"},
        [],
        fill_defaults=True,
    )
    filler.fields = lambda: fields_list
    count = filler.fill_all()

    assert count >= 5
    assert filler.missing == []
    assert ("Passport Country", "Pakistan") in filled_values
    assert ("Referrer name", "N/A") in filled_values
    assert ("Favorite framework", "pg") in filled_values
    assert "linkedin" in checked_boxes
    assert "Yes" in clicked_custom


def test_ashby_plain_yesno_buttons_and_compensation_text():
    clicked = []
    filled_values = []

    yesno_groups = [
        {
            "idx": 0,
            "question": "Will you be legally authorized to work in the country?",
            "opts": [("0", "Yes"), ("1", "No")],
        },
        {
            "idx": 1,
            "question": "Will you require employer sponsorship for a visa or work authorization?",
            "opts": [("0", "Yes"), ("1", "No")],
        },
        {
            "idx": 2,
            "question": "Are you over the age of 18?",
            "opts": [("0", "Yes"), ("1", "No")],
        },
    ]

    class FakeBtn:
        def __init__(self, sel):
            self._sel = sel

        def click(self, timeout=3000):
            clicked.append(self._sel)

    class FakeCompEl:
        def __init__(self):
            self._info = {
                "text": "what are your compensation expectations?",
                "own": "what are your compensation expectations?",
                "group": "",
                "question": "What are your compensation expectations?",
                "name": "compensation",
                "section": "",
                "type": "text",
                "tag": "input",
                "required": True,
                "visible": True,
                "filled": False,
                "checked": False,
            }

        def evaluate(self, _script):
            return self._info

        def fill(self, val):
            filled_values.append((self._info["question"], val))

    class FakeAshbyPage:
        def evaluate(self, _script):
            return yesno_groups

        def locator(self, sel):
            if "data-jh-yesno" in sel:
                return type("Loc", (), {"first": FakeBtn(sel)})()
            return type("Empty", (), {"count": lambda _s: 0})()

    filler = aa.FormFiller(FakeAshbyPage(), {"name": "Asad", "email": "a@example.com"}, [], fill_defaults=False)
    filler.fields = lambda: [FakeCompEl()]
    count = filler.fill_all()

    assert count == 4
    assert clicked == ['[data-jh-yesno="0:0"]', '[data-jh-yesno="1:0"]', '[data-jh-yesno="2:0"]']
    assert filled_values == [("What are your compensation expectations?", "100000")]


def test_ashby_yesno_survives_react_rerender_and_conditional_questions():
    # Simulate React wiping data-jh-yesno after clicking the first group, and revealing a conditional 2nd group.
    state = {"selected": set(), "stamped": set()}
    all_questions = [
        "Will you be legally authorized to work in the country?",
        "Will you require employer sponsorship for a visa or work authorization?",
        "Are you over the age of 18?",
    ]

    class FakeBtn:
        def __init__(self, sel):
            self._sel = sel

        def click(self, timeout=3000, force=False):
            if self._sel not in state["stamped"]:
                raise TimeoutError(f"missing {self._sel}")
            idx = int(self._sel.split('"')[1].split(":")[0])
            visible_qs = [q for q in all_questions if q not in state["selected"]]
            if not state["selected"]:
                # Before first click, conditional sponsorship question wasn't even mounted yet.
                visible_qs = [all_questions[0], all_questions[2]]
            state["selected"].add(visible_qs[idx])
            # React re-render wipes all data-jh-yesno attributes from the DOM.
            state["stamped"].clear()

    class FakeReactAshbyPage:
        def evaluate(self, _script):
            state["stamped"].clear()
            visible_qs = [q for q in all_questions if q not in state["selected"]]
            if not state["selected"]:
                visible_qs = [all_questions[0], all_questions[2]]
            groups = []
            for idx, q in enumerate(visible_qs):
                state["stamped"].add(f'[data-jh-yesno="{idx}:0"]')
                state["stamped"].add(f'[data-jh-yesno="{idx}:1"]')
                groups.append({"idx": idx, "question": q, "opts": [("0", "Yes"), ("1", "No")]})
            return groups

        def locator(self, sel):
            if "data-jh-yesno" in sel:
                return type("Loc", (), {"first": FakeBtn(sel)})()
            return type("Empty", (), {"count": lambda _s: 0})()

        def wait_for_timeout(self, _ms):
            pass

    filler = aa.FormFiller(FakeReactAshbyPage(), {"name": "Asad", "email": "a@example.com"}, [], fill_defaults=False)
    filler.fields = lambda: []
    count = filler.fill_all()

    assert count == 3
    assert state["selected"] == set(all_questions)
