"""Agent 4: persist the results and produce the final summary."""
from __future__ import annotations

FIELDS = ("fingerprint", "title", "company", "location", "description", "url", "source", "via",
          "posted", "job_type", "salary", "remote", "location_fit", "is_internship", "score",
          "reason", "scored_by", "matched_skills", "missing_skills", "cover_letter", "letter_by")


def save(jobs: list[dict], owner: str, cv_id: str, store, emit) -> list[dict]:
    records = [{key: job.get(key) for key in FIELDS} for job in jobs]
    saved = store.upsert_jobs(owner, cv_id, records)
    emit("manager", f"{len(saved)} jobs database mein save ho gayin")
    return saved


def summarise(saved: list[dict], intent: dict, has_google_source: bool) -> dict:
    notes = []
    if not has_google_source:
        notes.append("Google Jobs key set nahi, is liye sirf remote job boards search hue. "
                     "City-wise jobs ke liye SERPAPI_KEY ya JSEARCH_API_KEY add karein.")
    if intent["job_type"] == "internship" and saved and not any(j.get("is_internship") for j in saved):
        notes.append("Clear 'internship' wali posting nahi mili; list mein qareeb tareen jobs hain.")
    city = intent.get("city")
    if city and saved and not any(j.get("location_fit") == "city" for j in saved):
        notes.append(f"{city} ki exact posting nahi mili; list mein remote ya doosri jagah ki jobs hain.")
    if not saved:
        notes.append("Koi matching job nahi mili. Request mein field ya city badal kar dekhein.")
    return {"total": len(saved), "best_score": max((j["score"] for j in saved), default=0),
            "intent": intent, "notes": notes}
