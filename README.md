# Orquestador Multi-Agente de Análisis e Investigación

Pre-entrega 6: un sistema jerárquico en **LangGraph** donde un **Supervisor** delega en especialistas (investigación y análisis), valida los resultados con una rúbrica y recién después sintetiza la respuesta final.

**Caso de uso de la demo:** una bodega mendocina (ficticia), *Cerro Alto*, pregunta cómo perciben los clientes sus tres vinos, cuánto variaron las ventas de 2024 a 2025 y qué producto le conviene priorizar. Para responder hacen falta dos especialidades distintas, **buscar** datos (reseñas, reportes de ventas) y **computar** (sentimiento, variación porcentual, facturación), más una **síntesis** final.

---

## Diagrama del grafo

![Grafo](docs/graph.png)

```mermaid
graph TD;
	__start__([__start__]):::first
	supervisor(supervisor)
	researcher(researcher)
	analyst(analyst)
	validator(validator)
	synthesizer(synthesizer)
	__end__([__end__]):::last
	__start__ --> supervisor;
	supervisor -.-> researcher;
	supervisor -.-> analyst;
	supervisor -.-> validator;
	supervisor -.-> synthesizer;
	researcher --> supervisor;
	analyst --> supervisor;
	validator --> supervisor;
	synthesizer --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

> Generado con `graph.get_graph().draw_mermaid()` → `python main.py --diagram` (escribe `docs/graph.mmd` y, si hay conexión a mermaid.ink, `docs/graph.png`). Las líneas punteadas son **aristas condicionales** que decide el supervisor.

---

## Topología elegida y por qué

**Jerárquica, tipo hub-and-spoke:** todos los especialistas devuelven el control al supervisor, y la única salida a `END` pasa por el sintetizador.

| Nodo | Rol | Herramientas |
|---|---|---|
| `supervisor` | Router y controlador de flujo. Decide con un LLM (salida estructurada con `Literal`) y aplica guardas deterministas. **No hace el trabajo de los especialistas.** | — |
| `researcher` | `create_react_agent` que solo busca y cita datos. No calcula. | `search_knowledge_base` (BM25 sobre `data/knowledge_base.json`), `get_document`, `web_search` (Tavily, opcional) |
| `analyst` | `create_react_agent` que solo procesa los hallazgos. Todo número sale de una herramienta. | `analyze_sentiment`, `percent_change`, `calculator` (AST seguro, sin `eval`), `describe_numbers` |
| `validator` | Aplica una rúbrica de 0 a 10 (cobertura, respaldo, cálculos, coherencia) y, si rechaza, indica a qué especialista devolver la tarea. | Chequeos deterministas + LLM con salida estructurada |
| `synthesizer` | Fase final: integra hallazgos y análisis en la respuesta, con fuentes. | — |

**Por qué esta topología y no otra:**

- **Frente a una cadena lineal** (research → analyst → END), el supervisor permite *volver atrás*: si el validador detecta un problema, la tarea regresa al especialista que corresponde en lugar de entregar una respuesta mala.
- **Frente a una red (todos con todos)**, el hub centraliza las decisiones en un solo lugar. Eso hace el flujo trazable, testeable y fácil de cortar (todas las guardas viven en un nodo).
- **El validador es un nodo aparte y no un paso dentro del prompt del supervisor.** Así el supervisor coordina y el validador evalúa: separar responsabilidades evita que el mismo LLM se "auto-apruebe".

### ¿Por qué un agente y no una función?

| Tarea | ¿Agente con LLM? | Motivo |
|---|---|---|
| Investigar | **Sí** (ReAct) | Hay que decidir qué buscar, reformular consultas y elegir qué datos copiar: no es una secuencia fija. |
| Analizar | **Sí** (ReAct) | Elige qué cálculos hacen falta según la pregunta. Los cálculos en sí son **funciones** deterministas (tools). |
| Supervisar | **Híbrido** | El LLM elige la ruta, pero las reglas críticas (límites, suficiencia, no sintetizar sin aprobación) son **código**, porque tienen que cumplirse siempre. |
| Validar | **Híbrido** | Los chequeos estructurales (hay fuentes, se usaron herramientas, umbral de score) son **funciones**. Juzgar cobertura y coherencia necesita un LLM. |
| Sintetizar | LLM sin herramientas | Solo redacta; no decide nada. Podría ser una plantilla, pero perdería claridad. |
| Sentimiento, %, cálculos, búsqueda BM25 | **No: funciones** | Son deterministas y verificables. Un LLM acá solo agregaría errores. |

## Flujo de supervisión

```
START → supervisor → researcher → supervisor → analyst → supervisor → validator
      → supervisor ─┬─ aprobado  → synthesizer → END
                    └─ rechazado → analyst/researcher (REVISIÓN con feedback) → supervisor → validator …
```

El supervisor combina **decisión con LLM** y **guardas en código**:

1. **Guardas previas (sin LLM):**
   - `iteration_count > MAX_ITERATIONS` → síntesis forzada.
   - Validación aprobada → síntesis.
   - Validación rechazada y el especialista ya usó sus `MAX_REVISIONS` → síntesis con advertencia.
2. **Decisión del LLM:** `SupervisorDecision(next_agent: Literal[...], task, reasoning)`. Recibe un *resumen de estado* (qué hay y qué falta), no el historial crudo.
3. **Guardas posteriores (criterio de suficiencia estricto):**
   - No se puede analizar ni validar sin investigación.
   - No se puede validar ni sintetizar sin análisis.
   - **Nunca se sintetiza sin una validación aprobada.**
   - Si la validación fue rechazada, se va al especialista señalado, no se re-valida lo mismo.

   Cada *override* queda registrado en `supervisor_reasoning`.
4. **Ruteo:** `route_from_supervisor(state) -> Literal["researcher", "analyst", "validator", "synthesizer"]` alimenta `add_conditional_edges`.

## Estado compartido (`state.py`)

`OrchestratorState` hereda de `MessagesState` y suma estos campos. **Acumula** significa que tiene un reducer (`operator.add` o merge), y **reemplaza** significa que el último valor pisa al anterior.

| Campo | Tipo | Lo escribe | Acumula / reemplaza | Valor inicial | Validación |
|---|---|---|---|---|---|
| `messages` | `list[BaseMessage]` | todos (resúmenes de 1 línea) | acumula (`add_messages`) | `[HumanMessage(pregunta)]` | los especialistas **no** lo leen |
| `question` | `str` | entrada | reemplaza (no cambia) | la pregunta | no vacía |
| `next_agent` | `Literal[researcher, analyst, validator, synthesizer]` | supervisor | reemplaza | — | Pydantic `Literal` + guardas de suficiencia |
| `current_task` | `str` | supervisor | reemplaza | `""` | incluye `REVISIÓN…` si viene de un rechazo |
| `supervisor_reasoning` | `str` | supervisor | reemplaza | `""` | registra los overrides |
| `iteration_count` | `int` | supervisor | reemplaza | `0` | `≤ MAX_ITERATIONS` o síntesis forzada |
| `revision_count` | `dict[str, int]` | supervisor | acumula (merge) | `{researcher: 0, analyst: 0}` | `≤ MAX_REVISIONS` por agente |
| `research_findings` | `str` | researcher | reemplaza | `""` | debe haber fuentes |
| `retrieved_documents` | `list[{id, source, score}]` | researcher | reemplaza | `[]` | ids existentes en la base |
| `sources` | `list[str]` | researcher | reemplaza | `[]` | vacío → `sin_evidencia` → abstención |
| `analysis` | `str` | analyst | reemplaza | `""` | obsoleto si es anterior a la última investigación; sin herramientas → rechazo |
| `validation` | `{approved, score, issues, target_agent, feedback}` | validator | reemplaza | `{}` | `score ≥ MIN_VALIDATION_SCORE` impuesto por código |
| `evidence_status` | `Literal[pendiente, suficiente, insuficiente, sin_evidencia]` | validator | reemplaza | `"pendiente"` | — |
| `final_answer` | `str` | synthesizer | reemplaza | `""` | solo datos del estado; advertencia si no hubo aprobación |
| `task_completed` | `bool` | synthesizer | reemplaza | `False` | `True` solo al llegar a END |
| `contributions` | `list[Contribution]` | todos | acumula (`operator.add`) | `[]` | append-only: trazabilidad completa |
| `errors` | `list[str]` | todos | acumula (`operator.add`) | `[]` | 2 errores técnicos de un agente → se corta |

No se guardan secretos en el estado: las keys viven solo en variables de entorno.

**Ejemplo antes / después del nodo `researcher`** (salida real del modo mock, recortada):

```python
# ANTES (lo relevante): lo que dejó el supervisor
{"question": "¿Cómo perciben los clientes el Malbec Reserva...?",
 "current_task": "Buscá ventas 2024 y 2025, precios y reseñas de clientes de cada producto.",
 "iteration_count": 1, "research_findings": "", "retrieved_documents": [], "sources": []}

# UPDATE que devuelve el nodo: solo sus campos + los logs compartidos
{"research_findings": "HALLAZGOS (datos literales de la base):\n\n[ventas-2024] score...",
 "retrieved_documents": [{"id": "ventas-2024", "source": "kb://reportes/ventas-2024", "score": 5.639},
                         {"id": "ventas-2025", "source": "kb://reportes/ventas-2025", "score": 5.053}, ...],
 "sources": ["kb://mercado/mendoza-2025", "kb://reportes/ventas-2024", ...],
 "contributions": [{"agent": "researcher", "step": 1,
                    "task": "Buscá ventas 2024 y 2025, precios y reseñas...",
                    "summary": "2867 caracteres, 7 fuentes",
                    "tools_used": ["search_knowledge_base", "search_knowledge_base"]}]}
```

Cada nodo devuelve **solo sus propios campos**, así ningún agente pisa el trabajo de otro. Hay un test (`test_each_node_writes_only_its_own_fields`) que lo verifica en cada paso del grafo.

## Cómo manejo los conflictos entre agentes

- **Fuente de verdad jerárquica:** los datos de la base (investigador) mandan sobre la interpretación (analista). Si el análisis contradice los hallazgos, el validador lo marca en el criterio de *coherencia* y devuelve la tarea al **analista**. Si faltan datos o fuentes, la devuelve al **investigador**.
- **Invalidación por frescura (sin pisar campos ajenos):** con el log `contributions`, `fresh_analysis()` y `fresh_validation()` (en `state.py`) deducen qué quedó obsoleto. Un análisis anterior a la última investigación no cuenta, y una validación anterior al último trabajo de un especialista tampoco. Así nunca se valida o sintetiza sobre información vieja, y ningún nodo borra datos de otro.
- **Abstención:** si no hay fuentes (`evidence_status = sin_evidencia`), el sintetizador no responde de memoria: explica que no hay evidencia y sugiere cómo seguir.
- **Números verificables:** el analista no puede calcular "de cabeza". El validador rechaza por regla determinista un análisis que no usó herramientas.
- **Umbral impuesto por código:** aunque el LLM validador diga `approved=True`, si `score < MIN_VALIDATION_SCORE` el código lo rechaza.
- **Desempate final:** si un conflicto no se resuelve en `MAX_REVISIONS` intentos, el supervisor corta y el sintetizador responde **aclarando las limitaciones**, en vez de entrar en un bucle.

## Contaminación de contexto

Los especialistas **no reciben `messages`**. El investigador recibe `current_task` + la pregunta, y el analista recibe `current_task` + la pregunta + `research_findings`. El canal `messages` solo guarda resúmenes de una línea de cada agente y la respuesta final, para que el historial público no crezca con el ruido interno de los ReAct loops.

---

## Estructura

```
├── state.py              # esquema de estado compartido
├── agents/
│   ├── research_agent.py # especialista: investigación (create_react_agent)
│   ├── analyst_agent.py  # especialista: análisis/cómputo (create_react_agent)
│   ├── supervisor.py     # router + guardas + route_from_supervisor (Literal)
│   ├── validator.py      # rúbrica de validación
│   └── synthesizer.py    # síntesis final
├── tools/
│   ├── search_tools.py   # BM25 sobre la base local + Tavily opcional
│   └── analysis_tools.py # sentimiento, calculadora segura, % y estadística
├── graph.py              # StateGraph
├── main.py               # CLI con traza de delegación
├── llm.py                # factory: anthropic | openai | mock
├── config.py             # variables de entorno y límites
├── data/knowledge_base.json
├── demo.ipynb            # demo del flujo de delegación
├── docs/graph.mmd, docs/graph.png
└── tests/test_orchestrator.py
```

## Cómo correrlo

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # cargá ANTHROPIC_API_KEY, o GOOGLE_API_KEY con LLM_PROVIDER=google (Gemini gratis)

python main.py              # pregunta de demo con Claude
python main.py "¿Qué quejas hay sobre los envíos y cuánto costaría el embalaje nuevo para 2025?"
LLM_PROVIDER=google python main.py # con Gemini (free tier)
LLM_PROVIDER=mock python main.py   # sin API key: modelo determinista offline
pytest -q                          # 16 tests (usan el modo mock)
jupyter notebook demo.ipynb
```

Salida de ejemplo (modo mock):

```
🧭 [1] supervisor  → researcher
🔎 [1] researcher  2867 caracteres, 7 fuentes | tools: ['search_knowledge_base', 'search_knowledge_base']
🧭 [2] supervisor  → analyst
🧮 [2] analyst     6 llamadas a herramientas | tools: ['analyze_sentiment', ..., 'percent_change']
🧭 [3] supervisor  → validator
✅ [3] validator   RECHAZADO → analyst (score 5/10)        ← falta facturación
🧭 [4] supervisor  → analyst                               ← REVISIÓN con feedback
🧮 [4] analyst     12 llamadas a herramientas | tools: [..., 'calculator']
🧭 [5] supervisor  → validator
✅ [5] validator   APROBADO (score 9/10)
🧭 [6] supervisor  → synthesizer: Validación aprobada: criterio de suficiencia cumplido.
📝 [6] synthesizer
```

### Sobre el modo `mock`

`LLM_PROVIDER=mock` reemplaza el LLM por un modelo determinista que imita las decisiones de cada rol (incluye `bind_tools` y `with_structured_output`). **Las herramientas, el grafo, el estado, las guardas y la validación son exactamente los mismos.** Sirve para testear el cableado sin gastar tokens; la demo "real" se corre con Claude. Con `MOCK_FORCE_REVISION=1`, el analista mock omite la facturación en la primera pasada para mostrar el ciclo de refinamiento.

### Matriz de auditoría

Resultados con `pytest -q` (16 tests, modo mock) y una corrida real con Gemini (`gemini-3.5-flash-lite`), salida de `python main.py` y `demo.ipynb`.

| Requisito | Prueba | Resultado | Evidencia |
|---|---|---|---|
| Ruta normal investigador → analista → validador → síntesis | `test_delegation_order_and_refinement` + corrida Gemini | PASS | traza en `demo.ipynb` |
| Refinamiento cuando el validador rechaza al analista | `test_delegation_order_and_refinement` + corrida Gemini | PASS | Gemini: rechazo en paso 3 y aprobación 10/10 en paso 7 |
| Recuperación adicional (rechazo → investigador) | `test_validator_can_send_back_to_researcher` | PASS | el análisis viejo queda obsoleto y se rehace |
| Analista sin herramientas → rechazo por regla | `_deterministic_checks` + corrida Gemini | PASS | Gemini paso 5: "RECHAZADO (2/10, vía reglas)" |
| Sin ciclos infinitos (validador que siempre rechaza) | `test_no_infinite_loop_when_validator_always_rejects` | PASS | corta en `MAX_REVISIONS` |
| Límite de iteraciones | `test_iteration_limit_forces_synthesis` | PASS | — |
| Supervisor no puede cerrar sin investigación ni validación | `test_supervisor_cannot_finish_without_research` | PASS | override registrado |
| Error de nodo (API caída / sin red) | `test_stops_early_on_repeated_technical_errors` | PASS | también se vio con un 403 y un 404 reales |
| Abstención sin evidencia | `test_abstains_without_evidence` | PASS | — |
| Cada nodo escribe solo sus campos | `test_each_node_writes_only_its_own_fields` | PASS | verificado en cada update del stream |
| `retrieved_documents`, `sources`, `evidence_status` | `test_retrieved_documents_and_evidence_status` | PASS | — |
| Tests unitarios por nodo | `test_validator_node_deterministic_rules`, `test_research_node_writes_documents_and_sources` | PASS | — |
| Checkpointer: continuidad y aislamiento de threads | `test_checkpointer_continuity_and_thread_isolation` | PASS | `InMemorySaver` + `thread_id` |
| Herramientas funcionales (búsqueda, sentimiento, calculadora segura) | `test_search_*`, `test_calculator_is_safe`, `test_percent_change_and_sentiment` | PASS | la calculadora rechaza `__import__` |
| Búsqueda web con Tavily | — | BLOCKED | sin `TAVILY_API_KEY`; es opcional |
| Checkpointer persistente (SQLite) | — | BLOCKED | se usa `InMemorySaver`; para persistir alcanza con `langgraph-checkpoint-sqlite` |

### Correspondencia con el material de clase

| Material (semana 6) | En este repo |
|---|---|
| Supervisor / Retriever / Analyst / Validator | `supervisor` / `researcher` / `analyst` / `validator` (+ `synthesizer` para la fase de síntesis que pide la consigna) |
| Flujo START → Supervisor → Retriever → Analyst → Validator → Supervisor | Igual, con el supervisor como hub |
| Campos `question`, `retrieved_documents`, `analysis`, `validation`, `final_answer`, `sources`, `errors`, `iteration_count` | Mismos nombres. `next_action` se llama `next_agent`, como sugiere la consigna |
| `evidence_status` y abstención si falta evidencia | `evidence_status` (validador) + abstención en el sintetizador |
| Cada nodo devuelve solo sus campos | Sí, verificado por test |
| Límite de iteraciones configurable y ruta explícita a END | `MAX_ITERATIONS`, `MAX_REVISIONS`; `synthesizer → END` |
| Checkpointer asociado a `thread_id` | `InMemorySaver` + `thread_id` por ejecución |
| Credenciales solo en variables de entorno | `.env` (en `.gitignore`) |
| El supervisor coordina y no hace el trabajo de los especialistas | El supervisor no tiene herramientas |

### Notas

- `create_react_agent` (de `langgraph.prebuilt`) está marcado como deprecado en LangGraph 1.x a favor de `langchain.agents.create_agent`. Lo uso porque la consigna lo pide, y funciona hasta LangGraph 2.0 (por eso `requirements.txt` fija `<2.0`).
- La base de conocimiento es **ficticia** y simula la Vector DB de pre-entregas anteriores con BM25, así el proyecto no depende de embeddings ni de servicios externos.
