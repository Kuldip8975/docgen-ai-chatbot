"""The LangGraph workflow wiring.

                ┌──────► researcher ─► data_analyst ─► answerer ─┐
  supervisor ──►│                                                  ▼
                ├► analyst ──► (analyze) ───────────────► responder ─► END
                │      └────► researcher ─► data_analyst ─► planner ─► builder ─► validator
                │                              ▲                       │
                │                              └──── revise (≤ N) ─────┘
                ├► converter (DOCX/PPTX/XLSX → PDF) ─────────► responder
                └► (clarify / error) ─────────────────────► responder
"""
from __future__ import annotations

from functools import lru_cache

from langgraph.graph import END, START, StateGraph

from app.agents import nodes
from app.agents.state import AgentState
from app.core.config import settings


def _after_supervisor(state: AgentState) -> str:
    intent = state["route"]["intent"]
    if intent in ("edit", "generate", "analyze"):
        return "analyst"
    if intent == "convert":
        return "converter"
    if intent in ("answer", "summarize", "data", "research", "chat"):
        return "researcher"
    return "responder"


def _after_analyst(state: AgentState) -> str:
    return "responder" if state["route"]["intent"] == "analyze" else "researcher"


def _after_data(state: AgentState) -> str:
    return "planner" if state["route"]["intent"] in ("edit", "generate") else "answerer"


def _after_validator(state: AgentState) -> str:
    done = (state.get("output_file") or {}).get("id") or state.get("no_change")
    if done or state.get("revisions", 0) > settings.max_revisions or (state.get("plan") or {}).get("mode") == "error":
        return "responder"
    return "planner"


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("supervisor", nodes.supervisor)
    g.add_node("analyst", nodes.analyst)
    g.add_node("researcher", nodes.researcher)
    g.add_node("data_analyst", nodes.data_analyst)
    g.add_node("answerer", nodes.answerer)
    g.add_node("planner", nodes.planner)
    g.add_node("builder", nodes.builder)
    g.add_node("validator", nodes.validator)
    g.add_node("converter", nodes.converter)
    g.add_node("responder", nodes.responder)

    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", _after_supervisor, ["analyst", "researcher", "converter", "responder"])
    g.add_edge("converter", "responder")
    g.add_conditional_edges("analyst", _after_analyst, ["researcher", "responder"])
    g.add_edge("researcher", "data_analyst")
    g.add_conditional_edges("data_analyst", _after_data, ["planner", "answerer"])
    g.add_edge("answerer", "responder")
    g.add_edge("planner", "builder")
    g.add_edge("builder", "validator")
    g.add_conditional_edges("validator", _after_validator, ["planner", "responder"])
    g.add_edge("responder", END)
    return g.compile()


@lru_cache
def get_graph():
    return build_graph()
