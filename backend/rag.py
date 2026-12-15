"""Retrieval Augmented Generation over the CV (and saved jobs, for the chatbot).

A CV produces only a few dozen chunks, so cosine similarity in Python is enough;
a vector database would add complexity without a benefit at this size.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .llm import Gemini


def chunk_text(text: str, size: int = 600, overlap: int = 100) -> list[str]:
    """Group lines into chunks of about `size` characters with a little overlap."""
    pieces: list[str] = []
    for line in (ln.strip() for ln in text.splitlines()):
        while len(line) > size:
            cut = line.rfind(" ", 0, size)
            cut = cut if cut > size // 2 else size
            pieces.append(line[:cut])
            line = line[cut:].strip()
        if line:
            pieces.append(line)
    chunks, current = [], ""
    for piece in pieces:
        if current and len(current) + len(piece) + 1 > size:
            chunks.append(current)
            tail = current[-overlap:]
            current = tail[tail.find(" ") + 1:] if overlap else ""
        current = f"{current}\n{piece}".strip()
    if current:
        chunks.append(current)
    return chunks


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9+#]{2,}", text.lower())


def keyword_scores(query: str, docs: list[str]) -> list[float]:
    """BM25 ranking, used when embeddings are unavailable."""
    tokenised = [tokens(d) for d in docs]
    if not tokenised:
        return []
    average = sum(map(len, tokenised)) / len(tokenised) or 1
    frequency = Counter(t for doc in tokenised for t in set(doc))
    scores = []
    for doc in tokenised:
        counts = Counter(doc)
        score = 0.0
        for term in set(tokens(query)):
            tf = counts[term]
            if tf:
                idf = math.log(1 + (len(docs) - frequency[term] + 0.5) / (frequency[term] + 0.5))
                score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * len(doc) / average))
        scores.append(score)
    return scores


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class Retriever:
    def __init__(self, chunks: list[str], vectors: list[list[float]] | None, llm: Gemini):
        self.chunks = chunks
        self.vectors = vectors if vectors and len(vectors) == len(chunks) else None
        self.llm = llm

    def search_many(self, queries: list[str], k: int = 3) -> list[list[str]]:
        """Top-k chunks for every query, using a single embedding call."""
        query_vectors = self.llm.embed(queries, "RETRIEVAL_QUERY") if self.vectors else None
        results = []
        for i, query in enumerate(queries):
            if query_vectors:
                scores = [cosine(query_vectors[i], v) for v in self.vectors]
            else:
                scores = keyword_scores(query, self.chunks)
            order = sorted(range(len(self.chunks)), key=lambda j: -scores[j])
            results.append([self.chunks[j] for j in order[:k]])
        return results

    def search(self, query: str, k: int = 3) -> list[str]:
        return self.search_many([query], k)[0]
