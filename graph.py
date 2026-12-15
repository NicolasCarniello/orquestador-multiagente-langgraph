"""Construcción del StateGraph jerárquico (Supervisor + especialistas)."""

from __future__ import annotations

from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from agents import (
    analyst_node,
    research_node,
    route_from_supervisor,
    supervisor_node,
    synthesizer_node,
    validator_node,
)
from state import OrchestratorState


def build_graph(checkpointer=None):
    builder = StateGraph(OrchestratorState)

    builder.add_node("supervisor", supervisor_node)
    builder.add_node("researcher", research_node)
    builder.add_node("analyst", analyst_node)
    builder.add_node("validator", validator_node)
    builder.add_node("synthesizer", synthesizer_node)

    builder.add_edge(START, "supervisor")
    # El supervisor decide dinámicamente a quién delegar (route_from_supervisor -> Literal[...])
    builder.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {"researcher": "researcher", "analyst": "analyst", "validator": "validator", "synthesizer": "synthesizer"},
    )
    # Topología hub-and-spoke: todo especialista devuelve el control al supervisor
    for worker in ("researcher", "analyst", "validator"):
        builder.add_edge(worker, "supervisor")
    # Única salida del grafo: la síntesis final
    builder.add_edge("synthesizer", END)

    return builder.compile(checkpointer=checkpointer or InMemorySaver())


def export_diagram(graph, out_dir: str | Path = "docs") -> str:
    """Guarda el diagrama Mermaid (.mmd) y, si hay conexión, el PNG."""
    out = Path(out_dir)
    out.mkdir(exist_ok=True)
    mermaid = graph.get_graph().draw_mermaid()
    (out / "graph.mmd").write_text(mermaid, encoding="utf-8")
    try:
        (out / "graph.png").write_bytes(graph.get_graph().draw_mermaid_png())
    except Exception as e:  # draw_mermaid_png usa la API de mermaid.ink
        print(f"(PNG no generado: {e})")
    return mermaid


graph = build_graph()
