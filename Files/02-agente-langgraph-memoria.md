# Paso 2 — Agente LangGraph con memoria conversacional

## Qué se hizo

Se bindeó la tool `query_gold_view` (paso 1) a un agente conversacional tipo ReAct construido con `langgraph.prebuilt.create_react_agent`, en [`src/agent.py`](../src/agent.py):

- **Modelo**: `ChatOpenAI` (`gpt-4o-mini` por default, configurable con `OPENAI_MODEL` en `.env`). Es un proveedor separado del service principal de Databricks — la `OPENAI_API_KEY` vive en su propia variable de entorno, sin mezclarse con las credenciales de acceso a datos.
- **Prompt de sistema**: describe las 3 vistas gold, sus reglas de negocio (OrderDate vs DueDate/ShipDate, SalesAmount vs UnitPrice/ListPrice) y una regla anti-alucinación explícita: toda cifra en la respuesta tiene que venir de un resultado real de la tool.
- **Memoria conversacional**: `MemorySaver` (checkpointer en RAM) de LangGraph, indexado por `thread_id`. Cada conversación mantiene su propio historial de mensajes; en producción este checkpointer se reemplaza por uno persistente (Postgres, etc.) sin tocar el resto del grafo.
- **`preguntar(agente, mensaje, thread_id)`**: helper que invoca el grafo pasando el `thread_id` en la config, dejando que LangGraph recupere el historial automáticamente.

## Para qué

Es la pieza que convierte la tool aislada del paso 1 en un agente real: ahora puede mantener una conversación de varios turnos, recordando lo que se preguntó antes sin que el usuario tenga que repetir contexto (ej. "¿y en 2014?" en vez de "¿cuántas ventas de internet hubo en 2014?").

## Bug de datos encontrado y corregido en el camino

Al probar la memoria con preguntas por año, el agente respondía "no hubo ventas" tanto en 2013 como en 2014 — un resultado sospechoso dado que había 60k+ filas en las vistas. Investigando:

- `OrderDate`, `DueDate` y `ShipDate` estaban `NULL` en el 100% de las filas de `vw_internet_sales` y `vw_reseller_sales`, mientras que `CalendarYear`/`CalendarQuarter`/`MonthName` sí estaban bien pobladas.
- Causa raíz, en `pipeline_bron_sil.ipynb` (bronze→silver): las columnas de fecha se parseaban con `to_date(col("OrderDate"), "yyyy-MM-dd")`, un formato estricto. El dato de origen en bronze viene como timestamp completo (`"2010-12-29 00:00:00.000"`), que no matchea ese patrón exacto — Spark falla el parseo silenciosamente y devuelve `NULL` en cada fila, sin romper el pipeline (no había ningún `@dlt.expect` sobre esas columnas que lo detectara).
- El mismo patrón `to_date(col, "yyyy-MM-dd")` se usaba en **todas** las columnas de fecha del notebook silver (`BirthDate`, `HireDate`, `DateFirstPurchase`, `StartDate`/`EndDate`, `FullDateAlternateKey`, `Date` de sales quota), así que aunque solo se había detectado el síntoma en las 3 columnas de las fact tables, el bug era sistémico.
- **Fix**: se sacó el formato explícito en las 10 columnas afectadas, dejando `to_date(col("X"))` — Spark hace un cast lenient que interpreta tanto fechas puras como timestamps completos. No hizo falta tocar `pipeline_sil_gold.ipynb`: ese notebook ya seleccionaba `f.OrderDate` directo de la fact table de silver, así que hereda el valor corregido automáticamente en cuanto silver lo recalcula.
- Verificado post fix: `OrderDate` en ambas vistas gold, 0 nulls, rango 2010-12-29 a 2014-01-28.

Este hallazgo no estaba en el alcance original del paso 2, pero bloqueaba cualquier pregunta por período — el tipo de pregunta más común en analítica de ventas — así que se resolvió antes de seguir.

## Cómo se probó

- [`Tests/test_agent_memoria.py`](../Tests/test_agent_memoria.py) — 3 turnos en el mismo `thread_id` contra Databricks y OpenAI reales:
  1. "¿Cuántas ventas de internet hubo en 2013?" → 52.801.
  2. "¿Y en 2014?" (sin repetir "ventas de internet") → 1.970, confirma que mantuvo el tipo de vista del turno anterior.
  3. "¿Cuál de los dos años tuvo más ventas, el que te pregunté primero o el segundo?" → responde correctamente comparando ambos turnos anteriores, confirmando que la memoria conversacional funciona de punta a punta.

## Qué sigue

Paso 3 del roadmap: trazabilidad y guardrails — `mlflow.langchain.autolog()`, mitigación básica de prompt injection en la pregunta del usuario, límites de filas/timeout en las queries, y manejo controlado de errores del SQL Warehouse.
