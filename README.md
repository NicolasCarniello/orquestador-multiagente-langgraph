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

`OrchestratorState` hereda de `MessagesState` y suma:

| Campo | Quién lo escribe | Para qué |
|---|---|---|
| `question` | entrada | Pregunta original, siempre disponible |
| `next_agent`, `current_task`, `supervisor_reasoning` | supervisor | Ruteo + **instrucción acotada** para el especialista |
| `iteration_count`, `revision_count` | supervisor | Guardas anti-bucle (`revision_count` usa un reducer de merge) |
| `research_findings`, `retrieved_documents`, `sources` | researcher | Datos literales, documentos recuperados `{id, source, score}` y fuentes `kb://…` |
| `analysis` | analyst | Resultados calculados con herramientas |
| `validation`, `evidence_status` | validator | `{approved, score, issues, target_agent, feedback}` y `suficiente / insuficiente / sin_evidencia` |
| `final_answer`, `task_completed` | synthesizer | Salida |
| `contributions` | **todos** (append-only, `operator.add`) | **Trazabilidad:** qué agente aportó qué, en qué paso y con qué herramientas |
| `errors` | todos (append-only) | Errores capturados sin romper el grafo |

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
pytest -q                          # 12 tests (usan el modo mock)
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
