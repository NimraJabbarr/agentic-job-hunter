"""LangGraph workflow:

    planner -> searcher --(too few results, first try)--> searcher
                        \\--> matcher -> writer -> manager -> END
"""
from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import job_sources
from .agents import manager, matcher, searcher, writer

MIN_RESULTS = 6


class HuntState(TypedDict, total=False):
    message: str
    intent: dict
    attempt: int
    raw_jobs: list
    jobs: list
    saved: list
    summary: dict


def build_graph(*, owner: str, cv: dict, retriever, llm, store, settings, emit) -> Any:
    profile = cv["profile"]

    def planner_node(state: HuntState) -> dict:
        emit("searcher", "Request samajh kar search plan bana raha hoon", "running")
        intent = searcher.plan(state["message"], profile, llm)
        place = intent["city"] or intent["country"] or ("Remote" if intent["remote"] else "Any location")
        emit("searcher", f"Plan: {', '.join(intent['keywords'])} | {intent['job_type']} | {place}")
        return {"intent": intent, "attempt": 0, "raw_jobs": []}

    def searcher_node(state: HuntState) -> dict:
        raw = state["raw_jobs"] + searcher.search(state["intent"], state["attempt"], settings, emit)
        jobs = searcher.clean(raw, state["intent"])
        emit("searcher", f"Filter aur duplicates ke baad {len(jobs)} jobs")
        return {"raw_jobs": raw, "jobs": jobs, "attempt": state["attempt"] + 1}

    def should_retry(state: HuntState) -> str:
        if len(state["jobs"]) < MIN_RESULTS and state["attempt"] < 2:
            emit("searcher", "Results kam hain, wider search kar raha hoon")
            return "searcher"
        return "matcher"

    def matcher_node(state: HuntState) -> dict:
        emit("searcher", "Search mukammal", "done")
        emit("matcher", f"{len(state['jobs'])} jobs ko CV se compare kar raha hoon (RAG)", "running")
        jobs = matcher.match(state["jobs"], profile, state["intent"], retriever, llm,
                             settings.max_jobs, emit)
        emit("matcher", f"Top {len(jobs)} jobs rank ho gayin", "done")
        return {"jobs": jobs}

    def writer_node(state: HuntState) -> dict:
        emit("writer", "Top jobs ke liye cover letters likh raha hoon", "running")
        writer.write_letters(state["jobs"][:settings.letters_per_hunt], profile, llm, emit)
        emit("writer", "Writing mukammal", "done")
        return {"jobs": state["jobs"]}

    def manager_node(state: HuntState) -> dict:
        emit("manager", "Results database mein save kar raha hoon", "running")
        saved = manager.save(state["jobs"], owner, cv["id"], store, emit)
        has_google = any(name in ("Google Jobs", "JSearch")
                         for name, _, _ in job_sources.providers(settings))
        summary = manager.summarise(saved, state["intent"], has_google)
        emit("manager", "Hunt complete", "done")
        return {"saved": saved, "summary": summary}

    graph = StateGraph(HuntState)
    for name, node in (("planner", planner_node), ("searcher", searcher_node),
                       ("matcher", matcher_node), ("writer", writer_node),
                       ("manager", manager_node)):
        graph.add_node(name, node)
    graph.add_edge(START, "planner")
    graph.add_edge("planner", "searcher")
    graph.add_conditional_edges("searcher", should_retry, {"searcher": "searcher", "matcher": "matcher"})
    graph.add_edge("matcher", "writer")
    graph.add_edge("writer", "manager")
    graph.add_edge("manager", END)
    return graph.compile()
