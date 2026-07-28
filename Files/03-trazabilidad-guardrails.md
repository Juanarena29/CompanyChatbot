# Paso 3 — Trazabilidad y guardrails

## Qué se hizo

Se agregaron cuatro piezas de "nivel producción" al agente construido en los pasos 1 y 2, sin tocar el flujo conversacional en sí:

- **Trazabilidad con MLflow** ([`src/agent.py`](../src/agent.py)): `mlflow.langchain.autolog()` se activa al importar el módulo, junto con `mlflow.set_tracking_uri(...)` y `mlflow.set_experiment("adventureworks-text2sql-agent")`. Cada invocación del agente (`preguntar`) queda trazada automáticamente: pasos del grafo ReAct, llamadas al LLM, invocaciones de `query_gold_view` con sus inputs/outputs. Por default trackea a un `mlflow.db` (SQLite) local en la raíz del repo — no depende del service principal de Databricks, que solo tiene permiso de `SELECT` sobre `sales_prod.gold`, sin acceso al workspace de MLflow. `MLFLOW_TRACKING_URI` y `MLFLOW_EXPERIMENT_NAME` son configurables por `.env` para apuntar a un tracking server real (ej. un workspace de Databricks) en producción.
- **Mitigación básica de prompt injection** ([`src/prompt_guard.py`](../src/prompt_guard.py)): un módulo nuevo, con el mismo espíritu que `sql_guard.py` — un control determinístico y testeable por código, no solo instrucciones en el prompt de sistema. `evaluar_mensaje(mensaje)` compara el mensaje del usuario contra una lista de patrones conocidos (anular instrucciones, pedir el system prompt, "modo desarrollador"/DAN, pedir acceso directo a `silver`/`bronze`, pedir saltear la validación). Se invoca en `preguntar()` (`src/agent.py`) **antes** de llegar al LLM: si el mensaje matchea, se devuelve un mensaje de rechazo controlado sin gastar una llamada al modelo ni a la tool.
- **Límite de filas** ([`src/sql_guard.py`](../src/sql_guard.py)): `aplicar_limite_filas(statement, max_filas=1000)` recibe el AST ya validado y devuelve el SQL final con un `LIMIT` aplicado — lo agrega si no existe, lo recorta si el LLM pidió un límite mayor a 1000, y respeta límites explícitos menores. Se llama desde `query_gold_view` ([`src/tools.py`](../src/tools.py)) después de la validación y antes de ejecutar.
- **Timeout de ejecución** ([`src/db.py`](../src/db.py)): el conector `databricks-sql-connector` no expone un timeout de query nativo en `cursor.execute`, así que `ejecutar_query` corre la consulta en un thread (`ThreadPoolExecutor`) y aplica el timeout a nivel de aplicación con `future.result(timeout=...)`. Si se supera (default 60s, configurable con `DATABRICKS_QUERY_TIMEOUT_SEG`), se levanta `ConsultaTimeoutError` en vez de dejar al agente colgado esperando el warehouse.
- **Manejo controlado de errores del warehouse** ([`src/tools.py`](../src/tools.py)): `query_gold_view` ahora distingue tres casos — timeout (`ConsultaTimeoutError`, mensaje sugiriendo acotar el filtro), error del SQL Warehouse (`databricks.sql.exc.Error` — sintaxis, columnas inexistentes, etc., mensaje genérico) y cualquier otro error inesperado. En los tres casos el detalle completo se loguea server-side (`logger.warning`/`logger.exception`) pero el agente solo recibe un mensaje en español controlado — nunca un traceback crudo ni detalles de infraestructura (host, warehouse id, stack del conector).

También se creó un `.gitignore` (no existía) que excluye `.env`, `venv/`, `__pycache__/` y los artefactos locales de MLflow (`mlflow.db`, `mlruns/`).

## Para qué

Hasta el paso 2, el agente funcionaba pero era una caja negra sin instrumentación: no había forma de ver qué pasos tomó el LLM para llegar a una respuesta, ni protección contra que una pregunta devolviera 60 mil filas y volteara el contexto del modelo, ni contra que el warehouse tardara indefinidamente o devolviera un error que terminara como traceback crudo en la respuesta al usuario. Este paso cierra esos huecos antes de pasar a evaluación automatizada (paso 4), que necesita trazas confiables para poder auditar qué hizo el agente en cada corrida.

## Por qué importa (defensa en profundidad, otra vez)

El proyecto ya viene aplicando esta filosofía en `sql_guard.py`: no confiar en una sola capa. Los guardrails de este paso siguen el mismo patrón:

- El límite de filas y el timeout no reemplazan buenas prácticas de la query (filtros, agregaciones) — son un piso de seguridad independiente de lo que el LLM haya decidido escribir.
- El guardrail de prompt injection no reemplaza los grants de Unity Catalog ni `sql_guard.py` — aunque un usuario lograra convencer al LLM de intentar algo fuera de alcance, `sql_guard.py` seguiría rechazando el SQL resultante y los permisos de Unity Catalog seguirían bloqueando el acceso a nivel de datos. Es una capa adicional, barata y determinística, que corta el intento más temprano (antes de gastar una llamada al LLM) y deja rastro claro de qué se rechazó y por qué.
- El manejo controlado de errores evita que fallos internos (mensajes de conexión, IDs de warehouse, stack traces del conector) terminen filtrados al usuario final a través de la respuesta del agente.

## Cómo se probó

- **`Tests/test_sql_guard.py`** — se agregaron 3 tests nuevos para `aplicar_limite_filas`: agrega `LIMIT` cuando no existe, respeta un límite explícito menor al máximo, recorta un límite explícito mayor al máximo. Los 14 tests previos siguen pasando.
- **`Tests/test_prompt_guard.py`** — 15 tests nuevos: mensajes legítimos de negocio no se marcan como sospechosos; una batería de intentos de injection en español e inglés (anular instrucciones, pedir el system prompt, "modo DAN"/desarrollador, pedir `silver`/`bronze` directamente) sí se marcan, con motivo explicado; mensaje vacío no se marca.
- Total: **32/32 tests pasan** (`pytest Tests/test_sql_guard.py Tests/test_prompt_guard.py`).
- **`Tests/test_agent_memoria.py`** (re-ejecutado contra Databricks y OpenAI reales) — los mismos 3 turnos del paso 2 devuelven los mismos resultados (52.801 ventas en 2013, 1.970 en 2014, comparación correcta), confirmando que el límite de filas, el timeout y el guardrail de prompt injection no rompieron el flujo normal. Las trazas de esa corrida quedaron en `mlflow.db`.
- Verificación manual de que `mlflow.langchain.autolog()` inicializa sin errores y crea el experimento `adventureworks-text2sql-agent` en el tracking store local.

## Qué sigue

Paso 4 del roadmap: armar un dataset de evaluación (preguntas representativas, incluyendo cruces entre las 3 vistas gold) y correr la primera evaluación con Databricks Agent Evaluation (`ToolCallCorrectness`, `Correctness`, `RetrievalGroundedness`).
