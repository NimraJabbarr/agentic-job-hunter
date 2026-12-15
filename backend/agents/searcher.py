"""Agent 1: understand the request, plan queries, search live sources, clean the results."""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from .. import job_sources
from ..llm import LLMError

log = logging.getLogger("jobhunter.searcher")

CITIES = {  # city -> (country, code)
    **{c: ("Pakistan", "pk") for c in (
        "Lahore", "Karachi", "Islamabad", "Rawalpindi", "Faisalabad", "Multan", "Peshawar",
        "Quetta", "Sialkot", "Gujranwala", "Hyderabad", "Bahawalpur", "Sargodha", "Abbottabad")},
    "Dubai": ("United Arab Emirates", "ae"), "Riyadh": ("Saudi Arabia", "sa"),
    "London": ("United Kingdom", "uk"),
}
OPEN_REGIONS = ("worldwide", "anywhere", "global", "asia", "pakistan", "apac", "emea")
INTERN_RE = re.compile(r"\b(intern(ship)?s?|trainee|apprentice(ship)?)\b", re.I)
SENIOR_RE = re.compile(r"\b(senior|sr\.?|lead|principal|head|manager|director|architect)\b", re.I)


def heuristic_intent(message: str, profile: dict) -> dict:
    """Works for English and Roman Urdu: 'mujhe Lahore me internship chahiye'."""
    lower = message.lower()
    city = next((c for c in CITIES if re.search(rf"\b{c.lower()}\b", lower)), "")
    country, code = CITIES.get(city, ("", ""))
    if not city and "pakistan" in lower:
        country, code = "Pakistan", "pk"
    job_type = "internship" if INTERN_RE.search(lower) else (
        "part-time" if re.search(r"part[ -]?time", lower) else "job")
    remote = bool(re.search(r"\bremote\b|work from home|ghar (se|sy)", lower))
    keywords = (profile.get("target_roles") or [])[:2] or (profile.get("skills") or [])[:2] or ["Software"]
    # An explicit field in the message wins over the CV.
    asked = re.search(
        r"\b(python|java|react|frontend|front end|backend|full stack|flutter|data|ai|ml|marketing|"
        r"design|graphic|accounting|hr|sales|seo|web|software|android|devops|qa)\b", lower)
    if asked:
        word = asked.group(1)
        keywords = [{"ai": "AI", "ml": "Machine Learning", "hr": "HR", "qa": "QA",
                     "seo": "SEO"}.get(word, word.title())]
    return {"keywords": keywords, "city": city, "country": country, "country_code": code,
            "job_type": job_type, "remote": remote}


def plan(message: str, profile: dict, llm) -> dict:
    intent = heuristic_intent(message, profile)
    if not llm.available:
        return intent
    prompt = f"""A candidate wrote (English, Urdu or Roman Urdu): <request>{message}</request>
Candidate target roles: {profile.get('target_roles')}; skills: {profile.get('skills', [])[:20]}
Return JSON: {{"keywords": [1-3 short job-search phrases in English, WITHOUT city or the word internship],
"city": "", "country": "", "country_code": "two letters lowercase or empty",
"job_type": "internship" | "job" | "part-time", "remote": true/false}}
The request overrides the CV. Do not invent a city that was not asked for."""
    try:
        data = llm.generate_json(prompt)
    except LLMError as exc:
        log.warning("Planner fallback: %s", exc)
        return intent
    if not isinstance(data, dict):
        return intent
    words = data.get("keywords")
    if isinstance(words, list):
        words = [str(w).strip()[:60] for w in words if str(w).strip()][:3]
        intent["keywords"] = words or intent["keywords"]
    for key in ("city", "country", "country_code"):
        if isinstance(data.get(key), str) and data[key].strip() and not intent[key]:
            intent[key] = data[key].strip()[:60]
    if data.get("job_type") in ("internship", "job", "part-time"):
        intent["job_type"] = data["job_type"]
    intent["remote"] = intent["remote"] or data.get("remote") is True
    return intent


def build_queries(intent: dict, attempt: int) -> list[str]:
    suffix = {"internship": " internship", "part-time": " part time", "job": ""}[intent["job_type"]]
    if attempt == 0:
        return [f"{k}{suffix}" for k in intent["keywords"][:2]]
    # Second round: widen the net when the first round found too little.
    broad = ["software", "IT"] if intent["job_type"] == "internship" else ["developer", "associate"]
    return [f"{k}{suffix}" for k in intent["keywords"][2:3] + broad][:2]


def build_ats_queries(intent: dict, attempt: int) -> list[str]:
    """Build queries with direct-ATS keywords (Greenhouse, Lever, Ashby) for Easy Apply results."""
    suffix = {"internship": " internship", "part-time": " part time", "job": ""}[intent["job_type"]]
    base = f"{intent['keywords'][0]}{suffix}" if intent.get("keywords") else f"software{suffix}"
    ats_words = job_sources.DIRECT_ATS_KEYWORDS
    if attempt == 0:
        return [f"{base} {ats_words[0]}"]
    return [f"{base} {kw}" for kw in ats_words[1:]]


def location_fit(job: dict, intent: dict) -> str:
    """Return 'city', 'country', 'remote', 'unknown' or 'elsewhere'."""
    where = job["location"].lower()
    city, country = intent.get("city", "").lower(), intent.get("country", "").lower()
    if city and city in where:
        return "city"
    if country and country in where:
        return "country"
    if job["remote"]:
        return "remote" if not where or any(r in where for r in OPEN_REGIONS) else "elsewhere"
    if not city and not country:
        return "unknown"
    return "unknown" if not where else "elsewhere"


def clean(jobs: list[dict], intent: dict) -> list[dict]:
    unique: dict[str, dict] = {}
    for job in jobs:
        fit = location_fit(job, intent)
        if fit == "elsewhere" or (intent["remote"] and not job["remote"]):
            continue
        job["location_fit"] = fit
        job["is_internship"] = bool(INTERN_RE.search(f"{job['title']} {job['job_type']}"))
        if intent["job_type"] == "internship" and not job["is_internship"] and SENIOR_RE.search(job["title"]):
            continue
        current = unique.get(job["fingerprint"])
        if not current or len(job["description"]) > len(current["description"]):
            unique[job["fingerprint"]] = job
    order = {"city": 0, "country": 1, "unknown": 2, "remote": 3}
    wants_intern = intent["job_type"] == "internship"
    return sorted(unique.values(), key=lambda j: (
        wants_intern and not j["is_internship"], order[j["location_fit"]]))


def search(intent: dict, attempt: int, settings, emit) -> list[dict]:
    queries = build_queries(intent, attempt)
    ats_queries = build_ats_queries(intent, attempt)
    tasks = []
    for name, func, key in job_sources.providers(settings):
        # Keyed providers have small monthly quotas; send one general + one direct-ATS query per round.
        if key:
            provider_queries = queries[:1] + ats_queries[:1]
        else:
            provider_queries = [re.sub(r" (internship|part time)$", "", q) for q in queries]
        for query in provider_queries:
            tasks.append((name, func, key, query))
    found: list[dict] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [(name, query, pool.submit(job_sources.run_provider, name, func, key, query, intent))
                   for name, func, key, query in tasks]
        for name, query, future in futures:
            try:
                results = future.result()
                found.extend(results)
                emit("searcher", f"{name}: \"{query}\" se {len(results)} results")
            except Exception as exc:  # one broken provider must not stop the hunt
                log.warning("%s failed: %s", name, type(exc).__name__)
                detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                emit("searcher", f"{name} fail hua ({detail}), baqi sources jari hain")
    return found
