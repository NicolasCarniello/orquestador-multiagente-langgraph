"""CLI: corre el orquestador mostrando la delegación paso a paso.

Uso:
    python main.py                       # pregunta de demo
    python main.py "tu pregunta"
    LLM_PROVIDER=mock python main.py     # sin API key (modelo determinista)
    python main.py --diagram             # exporta docs/graph.mmd (+ png)
"""

from __future__ import annotations

import sys
import uuid

import config
from graph import build_graph, export_diagram
from state import initial_state

DEMO_QUESTION = (
    "¿Cómo perciben los clientes el Malbec Reserva, el Cabernet Sauvignon Clásico y el "
    "Torrontés Joven, y cuánto crecieron o cayeron sus ventas de 2024 a 2025? "
    "Con eso, ¿qué producto conviene priorizar el año que viene?"
)

ICONS = {"supervisor": "🧭", "researcher": "🔎", "analyst": "🧮", "validator": "✅", "synthesizer": "📝"}


def run(question: str, verbose: bool = True) -> dict:
    graph = build_graph()
    cfg = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 50}
    if verbose:
        print(f"\nProveedor LLM: {config.LLM_PROVIDER} | MAX_ITERATIONS={config.MAX_ITERATIONS} | MAX_REVISIONS={config.MAX_REVISIONS}")
        print(f"Pregunta: {question}\n" + "-" * 80)
    for update in graph.stream(initial_state(question), cfg, stream_mode="updates"):
        for node, data in update.items():
            if not verbose or not data:
                continue
            for c in data.get("contributions", []):
                tools = f" | tools: {c['tools_used']}" if c["tools_used"] else ""
                print(f"{ICONS.get(node, '•')} [{c['step']}] {node:<11} {c['summary']}{tools}")
    final = graph.get_state(cfg).values
    if verbose:
        print("-" * 80 + "\nRESPUESTA FINAL:\n")
        print(final["final_answer"])
        print("\nErrores:", final.get("errors") or "ninguno")
    return final


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--diagram":
        print(export_diagram(build_graph()))
    else:
        run(" ".join(args) if args else DEMO_QUESTION)
