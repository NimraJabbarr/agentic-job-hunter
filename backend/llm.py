"""Small, dependable Gemini REST client: retries, model fallback, JSON mode, embeddings.

Plain `requests` is used on purpose: fewer dependencies, smaller Vercel bundle,
and you can explain every line of it in a viva.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import requests

log = logging.getLogger("jobhunter.llm")
BASE = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE = {429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    pass


def parse_json(text: str) -> Any:
    """Parse model output even if it is wrapped in code fences or extra prose."""
    cleaned = re.sub(r"^\s*```(?:json)?|```\s*$", "", text.strip(), flags=re.I).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for match in re.finditer(r"[\[{]", cleaned):
            try:
                return decoder.raw_decode(cleaned[match.start():])[0]
            except json.JSONDecodeError:
                continue
    raise LLMError("Model did not return valid JSON")


class Gemini:
    def __init__(self, api_key: str, models: tuple[str, ...], embedding_model: str,
                 session: requests.Session | None = None, sleep=time.sleep):
        self.api_key = api_key
        self.models = models
        self.embedding_model = embedding_model
        self.session = session or requests.Session()
        self.sleep = sleep

    @property
    def available(self) -> bool:
        return bool(self.api_key and self.models)

    def _post(self, path: str, body: dict, timeout: int) -> requests.Response:
        # The key travels in a header so it never appears in URLs or logs.
        return self.session.post(f"{BASE}/{path}", json=body, timeout=timeout,
                                 headers={"x-goog-api-key": self.api_key})

    def generate(self, prompt: str, system: str = "", json_mode: bool = False,
                 timeout: int = 60) -> str:
        if not self.available:
            raise LLMError("GEMINI_API_KEY is not set")
        body: dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if json_mode:
            body["generationConfig"] = {"responseMimeType": "application/json"}

        last_error = "unknown error"
        for model in self.models:  # try the best model first, then cheaper ones
            for attempt in range(2):
                try:
                    res = self._post(f"models/{model}:generateContent", body, timeout)
                except requests.RequestException as exc:
                    last_error = f"{model}: {type(exc).__name__}"
                    break
                if res.status_code == 200:
                    try:
                        parts = res.json()["candidates"][0]["content"]["parts"]
                        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                    except (KeyError, IndexError, TypeError, ValueError):
                        text = ""
                    if text.strip():
                        return text.strip()
                    last_error = f"{model}: empty response"
                    break
                last_error = f"{model}: HTTP {res.status_code}"
                if res.status_code in (401, 403):
                    raise LLMError(f"Gemini rejected the API key ({last_error})")
                if res.status_code == 400 and "API_KEY_INVALID" in res.text:
                    raise LLMError("Gemini API key is invalid")
                if res.status_code not in RETRYABLE or attempt:
                    break
                self.sleep(4)
            log.warning("Gemini attempt failed: %s", last_error)
        raise LLMError(f"All Gemini models failed ({last_error})")

    def generate_json(self, prompt: str, system: str = "") -> Any:
        return parse_json(self.generate(prompt, system=system, json_mode=True))

    def embed(self, texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]] | None:
        """Return one vector per text, or None so callers can fall back to keyword search."""
        if not self.available or not texts:
            return None
        model = f"models/{self.embedding_model}"
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 50):
            body = {"requests": [
                {"model": model, "content": {"parts": [{"text": t[:6000]}]},
                 "taskType": task, "outputDimensionality": 768}
                for t in texts[start:start + 50]
            ]}
            try:
                res = self._post(f"{model}:batchEmbedContents", body, 40)
                res.raise_for_status()
                vectors.extend(item["values"] for item in res.json()["embeddings"])
            except (requests.RequestException, KeyError, ValueError) as exc:
                log.warning("Embedding failed: %s", type(exc).__name__)
                return None
        return vectors if len(vectors) == len(texts) else None
