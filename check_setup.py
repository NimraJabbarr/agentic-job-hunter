"""Run `python check_setup.py` to test every key with a real call (uses a little quota)."""
import re
import sys

from backend import job_sources
from backend.config import settings
from backend.db import create_store
from backend.llm import Gemini

failed = False


def check(name, action):
    global failed
    try:
        print(f"[OK]   {name}: {action()}")
    except Exception as exc:
        failed = True
        # Network errors can include the request URL, so hide any key inside it.
        safe = re.sub(r"(api_key=)[^&\s]+", r"\1***", str(exc))
        print(f"[FAIL] {name}: {safe[:200]}")


def gemini_text():
    llm = Gemini(settings.gemini_api_key, settings.gemini_models, settings.embedding_model)
    return llm.generate("Reply with the single word: ready")[:40]


def gemini_embed():
    llm = Gemini(settings.gemini_api_key, settings.gemini_models, settings.embedding_model)
    vectors = llm.embed(["hello"])
    if not vectors:
        raise RuntimeError("embedding failed (app will use keyword search)")
    return f"{len(vectors[0])} dimensions"


if settings.gemini_api_key:
    check("Gemini text", gemini_text)
    check("Gemini embeddings", gemini_embed)
else:
    print("[SKIP] Gemini: GEMINI_API_KEY empty")

intent = {"city": "Lahore", "country": "Pakistan", "country_code": "pk"}
for name, func, key in job_sources.providers(settings):
    query = "software internship" if key else "developer"

    def search(func=func, key=key, query=query):
        jobs = [j for j in func(query, intent, key) if j]
        sample = f", e.g. {jobs[0]['title']} @ {jobs[0]['company']}" if jobs else ""
        return f"{len(jobs)} jobs{sample}"

    check(name, search)

if not (settings.serpapi_key or settings.jsearch_key):
    print("[NOTE] SERPAPI_KEY / JSEARCH_API_KEY empty: Lahore jaisi city jobs nahi aayengi")


def database():
    store = create_store(settings)
    store.list_jobs("setup-check")
    return store.name


check("Database", database)
sys.exit(1 if failed else 0)
