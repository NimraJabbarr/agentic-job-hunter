"""Live job providers. Every provider returns the same normalised dictionary."""
from __future__ import annotations

import hashlib
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import requests

TIMEOUT = 25
HEADERS = {"User-Agent": "AgenticJobHunter/1.0"}
_cache: dict[tuple, tuple[float, list]] = {}
CACHE_SECONDS = 1800  # protects the small free quotas while you rehearse the demo


def strip_html(value: str) -> str:
    text = re.sub(r"<(br|/p|/li|/div|/h\d)[^>]*>", "\n", value or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", text)).strip()


def safe_url(value: str | None) -> str:
    value = (value or "").strip()
    return value if value.lower().startswith(("https://", "http://")) else ""


def fingerprint(title: str, company: str, location: str) -> str:
    key = "|".join(re.sub(r"[^a-z0-9]+", "", p.lower()) for p in (title, company, location.split(",")[0]))
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def make_job(*, title, company, location, description, url, source, via="", posted="",
             job_type="", salary="", remote=False, direct_apply_only=False) -> dict | None:
    title, company = strip_html(str(title or "")), strip_html(str(company or ""))
    url = safe_url(url)
    if not title or not url:  # a job nobody can open is useless
        return None
    location = str(location or "").strip()
    is_direct_only = bool(direct_apply_only or is_aggregator_url(url))
    return {
        "fingerprint": fingerprint(title, company, location),
        "title": title[:200], "company": company[:160] or "Company not listed",
        "location": location[:160], "description": strip_html(str(description or ""))[:4000],
        "url": url, "source": source, "via": str(via or source)[:80],
        "posted": str(posted or "")[:40], "job_type": str(job_type or "")[:60],
        "salary": str(salary or "")[:80], "remote": bool(remote),
        "direct_apply_only": is_direct_only,
        "auto_applicable": not is_direct_only,
    }


def _get(url: str, params: dict, headers: dict | None = None) -> dict:
    response = requests.get(url, params=params, headers={**HEADERS, **(headers or {})}, timeout=TIMEOUT)
    if response.status_code != 200:
        # Never include the request URL: it can contain the API key.
        raise RuntimeError(f"HTTP {response.status_code}")
    return response.json()


AGGREGATOR_HOSTS = (
    "expertini.", "jobleads.", "jobicy.", "remotive.", "jooble.", "talent.com", "glassdoor.", "indeed.", "linkedin.com",
    "ziprecruiter.", "simplyhired.", "monster.", "careerbuilder.", "lensa.",
    "adzuna.", "neuvoo.", "bebee.", "dice.", "wellfound.", "angel.co", "flexjobs.",
    "weworkremotely.", "remoteok.", "himalayas.", "workingnomads.", "nodesk.",
    "dailyremote.", "remoterocketship.", "jora.", "jobrapido.", "trovit.",
    "whatjobs.", "getwork.", "snagajob.", "reed.", "totaljobs.", "cv-library.",
    "seek.", "naukri.", "rozee.", "mustakbil.", "bayt.", "grabjobs.",
    "jobstreet.", "theladders.", "builtin.", "hired.", "otta.", "handshake.",
    "joinhandshake.", "wayup.", "themuse.", "comparably.", "recruit.net",
)
DIRECT_ATS_HOSTS = (
    "greenhouse.io", "lever.co", "workable.com", "breezy.hr", "ashbyhq.com",
    "smartrecruiters.com", "recruitee.com", "applytojob.com",
)
DIRECT_ATS_KEYWORDS = ("greenhouse", "lever", "ashby")
GREENHOUSE_BOARDS = (
    "stripe", "datadog", "cloudflare", "gitlab", "figma", "airtable",
    "coinbase", "discord", "duolingo", "instacart", "reddit", "scaleai",
    "twilio", "vercel", "anthropic",
)
LEVER_BOARDS = (
    "netflix", "palantir", "spotify", "plaid", "zoox", "wealthfront",
    "attentive", "benchling", "verkada",
)
ASHBY_BOARDS = (
    "openai", "ramp", "linear", "notion", "deel", "replit",
    "vanta", "posthog", "perplexity", "supabase",
)
_BOARD_TIMEOUT = 8
_QUERY_STOP_WORDS = frozenset({
    "in", "at", "for", "and", "or", "the", "a", "an", "job", "jobs",
    "greenhouse", "lever", "ashby", "workable", "direct", "apply",
})
_REDIRECT_PARAMS = ("url", "u", "redirect", "dest", "target", "q", "next", "apply_url")


def is_aggregator_url(url: str | None) -> bool:
    """Return True if the URL points to a known job aggregator / login-walled board."""
    clean = safe_url(url)
    if not clean:
        return False
    host = urlparse(clean).netloc.lower()
    if not host:
        return True
    return any(agg in host for agg in AGGREGATOR_HOSTS) or "expertini.com" in clean.lower()


def is_direct_ats_url(url: str | None) -> bool:
    """Return True if the URL points to a known direct ATS (Greenhouse, Lever, Workable, etc.)."""
    clean = safe_url(url)
    if not clean:
        return False
    host = urlparse(clean).netloc.lower()
    return any(ats in host for ats in DIRECT_ATS_HOSTS)


def is_auto_applicable(job: dict) -> bool:
    """Return True if a job has a direct ATS or standard non-aggregator URL."""
    url = job.get("url")
    if not safe_url(url):
        return False
    if job.get("direct_apply_only") or is_aggregator_url(url):
        return False
    return True


def _extract_redirect_param(url: str) -> str:
    """Extract an embedded direct employer URL from aggregator redirect query parameters."""
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    for key in _REDIRECT_PARAMS:
        for candidate in qs.get(key, ()):
            clean = safe_url(candidate)
            if clean and not is_aggregator_url(clean):
                return clean
    return ""


def resolve_apply_url(url: str | None, options: list[dict] | None = None, timeout: int = 8) -> tuple[str, bool]:
    """Resolve an apply URL to a direct employer/ATS link if possible.

    Returns (resolved_url, direct_apply_only). If the URL belongs to a known aggregator
    and cannot be resolved to a non-aggregator destination, direct_apply_only is True.
    """
    links = [safe_url(o.get("link")) for o in (options or []) if isinstance(o, dict)]
    links = [u for u in links if u]
    for candidate in links:
        if is_direct_ats_url(candidate):
            return candidate, False
    for candidate in links:
        if not is_aggregator_url(candidate):
            return candidate, False

    target = (links[0] if links else "") or safe_url(url)
    if not target:
        return "", False
    if not is_aggregator_url(target):
        return target, False

    embedded = _extract_redirect_param(target)
    if embedded:
        return embedded, False

    try:
        resp = requests.head(target, headers=HEADERS, allow_redirects=True, timeout=timeout)
        final_url = safe_url(resp.url)
        if final_url and not is_aggregator_url(final_url):
            return final_url, False
    except requests.RequestException:
        pass

    return target, True


def _pick_apply_url(options: list[dict], fallback: str | None) -> str:
    """Prefer direct employer/ATS links over aggregator walls like JobLeads."""
    links = [safe_url(o.get("link")) for o in options if isinstance(o, dict)]
    links = [u for u in links if u]
    for u in links:
        if not is_aggregator_url(u):
            return u
    return (links[0] if links else "") or safe_url(fallback)


def serpapi(query: str, intent: dict, key: str) -> list[dict]:
    """Google for Jobs (LinkedIn, Indeed, Rozee, company sites...) through SerpApi."""
    city, country = intent.get("city", ""), intent.get("country", "")
    params = {"engine": "google_jobs", "q": query, "hl": "en", "api_key": key}
    if intent.get("country_code"):
        params["gl"] = intent["country_code"]
    if city and city.lower() not in query.lower():
        params["q"] = f"{query} in {city}"
    if city or country:
        params["location"] = ", ".join(p for p in (city, country) if p)
    try:
        data = _get("https://serpapi.com/search.json", params)
    except RuntimeError:
        if "location" not in params:
            raise
        params.pop("location")  # unknown location names are rejected; the city stays in q
        data = _get("https://serpapi.com/search.json", params)
    jobs = []
    for item in data.get("jobs_results", []):
        options = item.get("apply_options") or []
        extra = item.get("detected_extensions") or {}
        apply_url, direct_only = resolve_apply_url(item.get("share_link"), options=options)
        jobs.append(make_job(
            title=item.get("title"), company=item.get("company_name"), location=item.get("location"),
            description=item.get("description"),
            url=apply_url,
            source="Google Jobs", via=item.get("via"), posted=extra.get("posted_at"),
            job_type=extra.get("schedule_type"), salary=extra.get("salary"),
            remote=extra.get("work_from_home"), direct_apply_only=direct_only,
        ))
    return jobs


def jsearch(query: str, intent: dict, key: str) -> list[dict]:
    """Second Google-for-Jobs provider (OpenWeb Ninja JSearch)."""
    city = intent.get("city", "")
    params = {"query": f"{query} in {city}" if city else query}
    if intent.get("country_code"):
        params["country"] = intent["country_code"]
    data = _get("https://api.openwebninja.com/jsearch/search-v2", params, {"x-api-key": key}).get("data", [])
    if isinstance(data, dict):  # v2 may nest the list next to a pagination cursor
        data = data.get("jobs", [])
    jobs = []
    for i in data:
        if not isinstance(i, dict):
            continue
        apply_url, direct_only = resolve_apply_url(i.get("job_apply_link") or i.get("job_google_link"))
        jobs.append(make_job(
            title=i.get("job_title"), company=i.get("employer_name"),
            location=", ".join(p for p in (i.get("job_city"), i.get("job_state"), i.get("job_country")) if p),
            description=i.get("job_description"), url=apply_url,
            source="JSearch", via=i.get("job_publisher"), posted=i.get("job_posted_at"),
            job_type=i.get("job_employment_type"), salary=i.get("job_salary_string"),
            remote=i.get("job_is_remote"), direct_apply_only=direct_only,
        ))
    return jobs


def remotive(query: str, intent: dict, key: str = "") -> list[dict]:
    data = _get("https://remotive.com/api/remote-jobs", {"search": query, "limit": 30})
    return [make_job(
        title=i.get("title"), company=i.get("company_name"),
        location=i.get("candidate_required_location"), description=i.get("description"),
        url=i.get("url"), source="Remotive", posted=(i.get("publication_date") or "")[:10],
        job_type=i.get("job_type"), salary=i.get("salary"), remote=True,
    ) for i in data.get("jobs", [])]


def jobicy(query: str, intent: dict, key: str = "") -> list[dict]:
    data = _get("https://jobicy.com/api/v2/remote-jobs", {"count": 30, "tag": query})
    return [make_job(
        title=i.get("jobTitle"), company=i.get("companyName"), location=i.get("jobGeo"),
        description=i.get("jobDescription") or i.get("jobExcerpt"), url=i.get("url"),
        source="Jobicy", posted=(i.get("pubDate") or "")[:10],
        job_type=", ".join(i.get("jobType") or []) if isinstance(i.get("jobType"), list) else i.get("jobType"),
        remote=True,
    ) for i in data.get("jobs", [])]


def _query_tokens(query: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9+#.]+", (query or "").lower())
            if len(t) > 1 and t not in _QUERY_STOP_WORDS]


def _matches_query(query: str, title: str, description: str = "", location: str = "") -> bool:
    tokens = _query_tokens(query)
    if not tokens:
        return True
    title_l = (title or "").lower()
    haystack = f"{title_l} {(description or '').lower()} {(location or '').lower()}"
    return any(tok in title_l for tok in tokens) or all(tok in haystack for tok in tokens)


def _fetch_board_json(url: str) -> object | None:
    try:
        response = requests.get(url, headers=HEADERS, timeout=_BOARD_TIMEOUT)
        if response.status_code != 200:
            return None
        return response.json()
    except (requests.RequestException, ValueError):
        return None


def _board_company(board: str) -> str:
    return {"scaleai": "Scale AI", "openai": "OpenAI"}.get(board.lower(), board.replace("-", " ").title())


def _collect_boards(boards: tuple[str, ...], fetcher) -> list[dict]:
    jobs: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(boards)))) as pool:
        for batch in pool.map(fetcher, boards):
            jobs.extend(batch)
    return jobs


def greenhouse(query: str, intent: dict, key: str = "") -> list[dict]:
    """Direct company jobs from public Greenhouse job boards (auto-applicable)."""
    def fetch(board: str) -> list[dict]:
        data = _fetch_board_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
        if not isinstance(data, dict):
            return []
        company = _board_company(board)
        out = []
        for item in data.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            title = item.get("title") or ""
            loc = (item.get("location") or {}).get("name") or ""
            desc = item.get("content") or ""
            if not _matches_query(query, title, desc, loc):
                continue
            job = make_job(
                title=title, company=company, location=loc, description=desc,
                url=item.get("absolute_url"), source="Greenhouse", via="Greenhouse",
                posted=(item.get("updated_at") or "")[:10],
                remote=("remote" in loc.lower() or "remote" in title.lower()),
                direct_apply_only=False,
            )
            if job:
                out.append(job)
        return out

    return _collect_boards(GREENHOUSE_BOARDS, fetch)


def lever(query: str, intent: dict, key: str = "") -> list[dict]:
    """Direct company jobs from public Lever postings API (auto-applicable)."""
    def fetch(board: str) -> list[dict]:
        data = _fetch_board_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
        if not isinstance(data, list):
            return []
        company = _board_company(board)
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            cats = item.get("categories") or {}
            title = item.get("text") or ""
            loc = cats.get("location") or ""
            desc = item.get("descriptionPlain") or item.get("description") or ""
            if not _matches_query(query, title, desc, loc):
                continue
            ts = item.get("createdAt")
            posted = (datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
                      if isinstance(ts, (int, float)) and ts > 0 else "")
            job = make_job(
                title=title, company=company, location=loc, description=desc,
                url=item.get("hostedUrl") or item.get("applyUrl"),
                source="Lever", via="Lever", posted=posted,
                job_type=cats.get("commitment") or "",
                remote=(item.get("workplaceType") == "remote" or "remote" in loc.lower()),
                direct_apply_only=False,
            )
            if job:
                out.append(job)
        return out

    return _collect_boards(LEVER_BOARDS, fetch)


def ashby(query: str, intent: dict, key: str = "") -> list[dict]:
    """Direct company jobs from public Ashby job boards (auto-applicable)."""
    def fetch(board: str) -> list[dict]:
        data = _fetch_board_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
        if not isinstance(data, dict):
            return []
        company = _board_company(board)
        out = []
        for item in data.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            title = item.get("title") or ""
            loc = item.get("location") or ""
            desc = item.get("descriptionPlain") or item.get("descriptionHtml") or ""
            if not _matches_query(query, title, desc, loc):
                continue
            job = make_job(
                title=title, company=company, location=loc, description=desc,
                url=item.get("jobUrl") or item.get("applyUrl"),
                source="Ashby", via="Ashby",
                posted=(item.get("publishedAt") or "")[:10],
                job_type=item.get("employmentType") or "",
                remote=bool(item.get("isRemote")) or "remote" in loc.lower(),
                direct_apply_only=False,
            )
            if job:
                out.append(job)
        return out

    return _collect_boards(ASHBY_BOARDS, fetch)


def himalayas(query: str, intent: dict, key: str = "") -> list[dict]:
    """Remote jobs from Himalayas; extracts direct company/ATS application links when available."""
    data = _get("https://himalayas.app/jobs/api", {"limit": 30})
    jobs = []
    for item in data.get("jobs", []):
        if not isinstance(item, dict):
            continue
        title = item.get("title") or ""
        desc = item.get("description") or item.get("excerpt") or ""
        locs = item.get("locationRestrictions") or []
        loc = ", ".join(str(x) for x in locs if x) if isinstance(locs, list) else str(locs)
        if not _matches_query(query, title, desc, loc):
            continue
        apply_url, direct_only = resolve_apply_url(item.get("applicationLink") or item.get("guid"))
        source = ("Direct ATS" if is_direct_ats_url(apply_url) else "Company Careers") if not direct_only else "Himalayas"
        via = "Direct Apply" if not direct_only else "Himalayas"
        pub = item.get("pubDate")
        posted = (datetime.fromtimestamp(pub, tz=timezone.utc).strftime("%Y-%m-%d")
                  if isinstance(pub, (int, float)) and pub > 0 else str(pub or "")[:10])
        jobs.append(make_job(
            title=title, company=item.get("companyName"), location=loc or "Worldwide",
            description=desc, url=apply_url, source=source, via=via, posted=posted,
            job_type=item.get("employmentType") or "", remote=True, direct_apply_only=direct_only,
        ))
    return jobs


def providers(settings) -> list[tuple[str, object, str]]:
    active = []
    if settings.serpapi_key:
        active.append(("Google Jobs", serpapi, settings.serpapi_key))
    if settings.jsearch_key:
        active.append(("JSearch", jsearch, settings.jsearch_key))
    active += [
        ("Greenhouse", greenhouse, ""),
        ("Lever", lever, ""),
        ("Ashby", ashby, ""),
        ("Himalayas", himalayas, ""),
        ("Remotive", remotive, ""),
        ("Jobicy", jobicy, ""),
    ]
    return active


def run_provider(name: str, func, key: str, query: str, intent: dict) -> list[dict]:
    cache_key = (name, query.lower(), intent.get("city", ""), intent.get("country_code", ""))
    hit = _cache.get(cache_key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return [dict(job) for job in hit[1]]
    jobs = [job for job in func(query, intent, key) if job]
    if len(_cache) > 200:
        _cache.clear()
    _cache[cache_key] = (time.time(), jobs)
    return [dict(job) for job in jobs]
