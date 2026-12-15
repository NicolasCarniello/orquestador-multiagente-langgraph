"""Tests offline (LLM_PROVIDER=mock): cableado del grafo, herramientas y guardas."""

import os
import uuid

os.environ["LLM_PROVIDER"] = "mock"

import pytest

import config
import llm
from agents import research_agent, analyst_agent
from agents.supervisor import supervisor_node
from graph import build_graph
from main import DEMO_QUESTION
from state import initial_state
from tools.analysis_tools import analyze_sentiment, calculator, percent_change
from tools.search_tools import search_knowledge_base


def _run(question=DEMO_QUESTION):
    g = build_graph()
    cfg = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 60}
    g.invoke(initial_state(question), cfg)
    return g.get_state(cfg).values


@pytest.fixture(autouse=True)
def _fresh_agents():
    research_agent.build_research_agent.cache_clear()
    analyst_agent.build_analyst_agent.cache_clear()
    yield


# ---------------- herramientas ----------------
def test_search_finds_sales():
    out = search_knowledge_base.invoke({"query": "ventas 2025", "k": 2})
    assert "ventas-2025" in out and "fuente=kb://" in out


def test_calculator_is_safe():
    assert calculator.invoke({"expression": "(14880 - 12400) / 12400 * 100"}).endswith("= 20.0")
    assert "Error" in calculator.invoke({"expression": "__import__('os').system('ls')"})


def test_percent_change_and_sentiment():
    assert percent_change.invoke({"old": 8300, "new": 7900})["pct_change"] == -4.82
    res = analyze_sentiment.invoke({"texts": ["Excelente, me encantó", "Decepcionante, no me gustó"]})
    assert [i["label"] for i in res["items"]] == ["positivo", "negativo"]


# ---------------- flujo completo ----------------
def test_delegation_order_and_refinement():
    final = _run()
    order = [c["agent"] for c in final["contributions"] if c["agent"] != "supervisor"]
    assert order[:2] == ["researcher", "analyst"]
    assert order[-1] == "synthesizer"
    assert final["task_completed"] and final["validation"]["approved"]
    if config.MOCK_FORCE_REVISION:  # el validador rechaza una vez y el analista refina
        assert order.count("analyst") == 2 and final["revision_count"]["analyst"] == 1
    assert "Facturación" in final["analysis"]
    assert all(s.startswith("kb://") for s in final["sources"])


def test_specialists_record_tools_used():
    final = _run()
    by_agent = {c["agent"]: c for c in final["contributions"]}
    assert "search_knowledge_base" in by_agent["researcher"]["tools_used"]
    assert "analyze_sentiment" in by_agent["analyst"]["tools_used"]


# ---------------- guardas ----------------
def test_no_infinite_loop_when_validator_always_rejects(monkeypatch):
    original = llm.MockChatModel._structured

    def always_reject(self, schema, inp):
        if schema.__name__ == "ValidationVerdict":
            return schema(approved=False, score=3, issues=["nunca alcanza"], target_agent="analyst", feedback="Rehacé todo.")
        return original(self, schema, inp)

    monkeypatch.setattr(llm.MockChatModel, "_structured", always_reject)
    final = _run()
    assert final["task_completed"]
    assert final["revision_count"]["analyst"] == config.MAX_REVISIONS
    assert final["iteration_count"] <= config.MAX_ITERATIONS + 1
    assert "sin validación aprobada" in final["final_answer"]


def test_supervisor_cannot_finish_without_research(monkeypatch):
    original = llm.MockChatModel._structured

    def eager(self, schema, inp):
        if schema.__name__ == "SupervisorDecision":
            return schema(next_agent="synthesizer", task="terminá ya", reasoning="apurado")
        return original(self, schema, inp)

    monkeypatch.setattr(llm.MockChatModel, "_structured", eager)
    update = supervisor_node(initial_state("pregunta"))
    assert update["next_agent"] == "researcher"
    assert "override" in update["supervisor_reasoning"]


def test_iteration_limit_forces_synthesis():
    state = initial_state("x") | {"iteration_count": config.MAX_ITERATIONS}
    assert supervisor_node(state)["next_agent"] == "synthesizer"


# ---------------- requisitos del material de clase ----------------
OWN_FIELDS = {
    "supervisor": {"next_agent", "current_task", "supervisor_reasoning", "iteration_count", "revision_count"},
    "researcher": {"research_findings", "retrieved_documents", "sources"},
    "analyst": {"analysis"},
    "validator": {"validation", "evidence_status"},
    "synthesizer": {"final_answer", "task_completed"},
}
SHARED_LOGS = {"contributions", "messages", "errors"}


def test_each_node_writes_only_its_own_fields():
    g = build_graph()
    cfg = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 60}
    for update in g.stream(initial_state(DEMO_QUESTION), cfg, stream_mode="updates"):
        for node, data in update.items():
            extra = set(data) - OWN_FIELDS[node] - SHARED_LOGS
            assert not extra, f"{node} escribió campos ajenos: {extra}"


def test_retrieved_documents_and_evidence_status():
    final = _run()
    assert final["retrieved_documents"] and {"id", "source", "score"} <= set(final["retrieved_documents"][0])
    assert final["evidence_status"] == "suficiente"


def test_abstains_without_evidence():
    from agents.synthesizer import synthesizer_node
    out = synthesizer_node(initial_state("¿Cuál es la capital de Marte?"))
    assert "No puedo responder" in out["final_answer"] and out["task_completed"]


def test_stops_early_on_repeated_technical_errors(monkeypatch):
    from agents import research_agent as ra

    class Broken:
        def invoke(self, *a, **k):
            raise RuntimeError("403 Forbidden")

    monkeypatch.setattr(ra, "build_research_agent", lambda: Broken())
    final = _run()
    fails = [c for c in final["contributions"] if c["agent"] == "researcher"]
    assert len(fails) == config.MAX_REVISIONS
    assert "error técnico" in final["final_answer"]


# ---------------- prompt 11: recuperación adicional ----------------
def test_validator_can_send_back_to_researcher(monkeypatch):
    original = llm.MockChatModel._structured
    calls = {"n": 0}

    def reject_research_once(self, schema, inp):
        if schema.__name__ == "ValidationVerdict":
            calls["n"] += 1
            if calls["n"] == 1:
                return schema(approved=False, score=4, issues=["Faltan datos de logística"],
                              target_agent="researcher", feedback="Buscá también costos logísticos y envíos.")
        return original(self, schema, inp)

    monkeypatch.setattr(llm.MockChatModel, "_structured", reject_research_once)
    final = _run()
    order = [c["agent"] for c in final["contributions"] if c["agent"] != "supervisor"]
    assert order.count("researcher") == 2
    assert final["revision_count"]["researcher"] == 1
    # tras la nueva investigación el análisis viejo quedó obsoleto y se rehizo
    assert order.index("analyst", order.index("researcher", 1)) > order.index("researcher", 1)
    assert final["validation"]["approved"]


# ---------------- prompt 12: checkpointer y threads ----------------
def test_checkpointer_continuity_and_thread_isolation():
    from langgraph.checkpoint.memory import InMemorySaver

    g = build_graph(checkpointer=InMemorySaver())
    cfg_a = {"configurable": {"thread_id": "A"}, "recursion_limit": 60}
    cfg_b = {"configurable": {"thread_id": "B"}, "recursion_limit": 60}

    g.invoke(initial_state(DEMO_QUESTION), cfg_a)
    state_a = g.get_state(cfg_a).values
    assert state_a["task_completed"]
    # continuidad: el thread A guarda un checkpoint por paso y se puede releer
    assert len(list(g.get_state_history(cfg_a))) > 5
    assert g.get_state(cfg_a).values["final_answer"] == state_a["final_answer"]
    # aislamiento: el thread B arranca vacío y no ve nada de A
    assert g.get_state(cfg_b).values == {}
    g.invoke(initial_state("¿Qué pasó con los costos de envío?"), cfg_b)
    assert g.get_state(cfg_b).values["question"] != g.get_state(cfg_a).values["question"]
    assert g.get_state(cfg_a).values["question"] == DEMO_QUESTION


# ---------------- prompt 10: tests unitarios por nodo ----------------
def test_validator_node_deterministic_rules():
    from agents.validator import validator_node
    out = validator_node(initial_state("x"))  # sin hallazgos
    assert out["validation"]["target_agent"] == "researcher"
    assert out["evidence_status"] == "sin_evidencia"


def test_research_node_writes_documents_and_sources():
    from agents.research_agent import research_node
    out = research_node(initial_state(DEMO_QUESTION) | {"current_task": "reseñas malbec"})
    assert out["sources"] and out["retrieved_documents"]
    assert set(out) <= {"research_findings", "retrieved_documents", "sources", "contributions", "messages"}
