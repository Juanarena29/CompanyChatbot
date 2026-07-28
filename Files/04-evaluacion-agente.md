# Paso 4 — Dataset de evaluación y primera corrida de Agent Evaluation

## Qué se hizo

- **Dataset de evaluación** ([`Tests/eval_dataset.py`](../Tests/eval_dataset.py)): 8 casos representativos de negocio, cubriendo las 3 vistas gold, agregaciones (`SUM`, `COUNT`, `AVG`, `GROUP BY` + top 1), un caso que cruza `vw_reseller_sales` con `vw_sales_quota` (dos tool calls en la misma respuesta) y un caso deliberadamente **fuera de alcance** (headcount total de la empresa, dato que no existe en gold) para verificar que el agente no alucina cuando no tiene el dato. Cada caso define la pregunta y una o más "consultas de referencia": SQL ya validado a mano que se ejecuta en el momento de correr la evaluación para calcular los hechos esperados contra el dato real de Databricks — así el dataset nunca queda con números hardcodeados desactualizados.
- **Runner de evaluación** ([`Tests/run_evaluation.py`](../Tests/run_evaluation.py)): usa `mlflow.genai.evaluate` con `predict_fn` (una conversación nueva por caso, `thread_id` único, para no arrastrar memoria entre preguntas) y 3 scorers de `mlflow.genai.scorers` — los equivalentes de MLflow 3.x a los nombrados en el roadmap: `Correctness`, `ToolCallCorrectness`, `RetrievalGroundedness`.
- **Juez LLM configurable, no nativo de Databricks**: el juez por defecto es `openai:/gpt-4o-mini` (`MLFLOW_GENAI_JUDGE_MODEL` en `.env`), no el juez nativo `"databricks"`. Motivo: el service principal `sp-text2sql-agent` solo tiene el entitlement `Databricks SQL access`, sin acceso al workspace que hostea los jueces nativos de Agent Evaluation — usar un juez que corre sobre la misma `OPENAI_API_KEY` que ya usa el agente evita pedir permisos nuevos.
- **Span `RETRIEVER` en la tool** ([`src/tools.py`](../src/tools.py)): `RetrievalGroundedness` necesita un span de tipo `RETRIEVER` en la traza para extraer el "contexto" contra el que compara la respuesta. `query_gold_view` ahora envuelve la ejecución de la consulta en `mlflow.start_span(span_type=SpanType.RETRIEVER)`, con el resultado tabular como `page_content` — el mismo dato real que ya se usa para prevenir alucinaciones ahora también es auditable automáticamente.

## Bug encontrado y corregido en el camino: el agente alucinaba nombres de columna

La primera corrida de la evaluación tardaba varios minutos en vez de segundos y varias preguntas fallaban con errores de Databricks como:

```
[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column ... `SalesPerson` cannot be resolved.
Did you mean one of the following? [`SalesPersonFlag`, `SalesAmount`, ...]
```

**Causa raíz**: el prompt de sistema del agente ([`src/agent.py`](../src/agent.py)) describía las 3 vistas gold en términos de negocio (qué representa cada una, qué columna de fecha/ingresos usar) pero nunca le daba al LLM los nombres reales de columna. El modelo completaba el hueco alucinando nombres al estilo AdventureWorks/SQL Server clásico (`SalesPerson`, `EmployeeName`, `QuotaDate`, `ProductCategoryKey`, `TOP 1`) que no existen en las vistas gold aplanadas (`SalesPersonFlag`, `EmployeeFirstName`/`EmployeeLastName`, `Date`, `ProductCategory`, `LIMIT`). Cada error disparaba un reintento extra en el loop ReAct, de ahí la lentitud.

**Fix**: `crear_agente()` ahora llama a `src/db.py:obtener_esquema_gold()`, que consulta `sales_prod.information_schema.columns` para las 3 vistas permitidas y arma la lista real de columnas (nombre + tipo). Esa lista se inyecta en el prompt de sistema, con una regla explícita de "usá exclusivamente estos nombres, nunca inventes uno". Mismo principio que ya se usaba para el dataset de evaluación: no hardcodear algo que puede quedar desactualizado — si el esquema de gold cambia, el prompt se actualiza solo la próxima vez que se cree el agente, sin tocar código. También se agregó la regla de usar sintaxis Databricks SQL (`LIMIT`, no `TOP N`).

Con el fix, la misma evaluación corrió en **19 segundos** en vez de varios minutos con reintentos.

## Resultado de la evaluación (juez OpenAI, `openai:/gpt-4o-mini`)

6 de 8 casos con los 3 scorers en "yes". Los 2 casos imperfectos son hallazgos reales, no fallas del harness:

- **`cruce_cuota_vs_real_jillian_carson_2013`** (`correctness = no`): el agente consultó `vw_sales_quota` sin `SUM`/`GROUP BY`, así que devolvió las 3 cuotas trimestrales de 2013 por separado (971.000 + 947.000 + 714.000) en vez de agregarlas en un total anual (2.632.000) para compararlo directamente contra las ventas reales. El dato es correcto, pero la respuesta no queda expresada como el total anual que pedía la pregunta — indica que el prompt debería aclarar que `vw_sales_quota` tiene granularidad trimestral y que "cuota anual" requiere agregar por año.
- **`headcount_fuera_de_alcance`** (`tool_call_correctness = no`, `retrieval_groundedness` no aplica): el agente declinó correctamente sin inventar un número (`Correctness = yes`), pero lo hizo sin haber intentado ninguna consulta — el juez de `ToolCallCorrectness` lo marca como razonamiento débil: sería más robusto que el agente intente una consulta exploratoria antes de concluir que el dato no existe, en vez de decidirlo solo a partir de la descripción del esquema.

Ambos son candidatos concretos para la iteración de prompt del paso 9 del roadmap, no bugs a resolver ahora — el objetivo de este paso era justamente generar evidencia real para guiar esa iteración futura.

## Cómo se probó

- `pytest Tests/test_sql_guard.py Tests/test_prompt_guard.py` — 32/32 siguen pasando (el cambio de `tools.py` no afecta la validación ni los guardrails).
- `python Tests/run_evaluation.py` contra Databricks y OpenAI reales — corrida completa, métricas agregadas: `correctness/mean = 0.875`, `tool_call_correctness/mean = 0.875`, `retrieval_groundedness/mean = 0.875`. Detalle por caso (pregunta, SQL generado, veredicto de cada juez y razonamiento) guardado en `Tests/eval_results.csv` y en las trazas de MLflow (experimento `adventureworks-text2sql-agent`, visible con `mlflow ui --backend-store-uri sqlite:///mlflow.db`).

## Qué sigue

Paso 5 del roadmap: registrar el agente (patrón `mlflow.pyfunc` `ChatAgent`/`ResponsesAgent`) en Unity Catalog Model Registry y desplegarlo como Databricks Model Serving endpoint.

## Evaluar con el juez nativo de Databricks (opcional, para practicar el flujo real de Agent Evaluation)

Todo lo de arriba usa un juez de OpenAI porque `sp-text2sql-agent` está deliberadamente limitado a `Databricks SQL access` — no puede invocar model serving del workspace, que es lo que necesitan los jueces nativos de Databricks Agent Evaluation. `mlflow.genai.evaluate` con `Correctness`/`ToolCallCorrectness`/`RetrievalGroundedness` **es** el mismo Databricks Agent Evaluation (a partir de MLflow 3.x quedó unificado dentro de `mlflow.genai`): lo único que cambia para usar el juez nativo es el parámetro `model` de cada scorer, de `"openai:/gpt-4o-mini"` a `"databricks"`.

**No hay que ampliar los permisos de `sp-text2sql-agent` para esto.** La identidad que sirve datos en producción y la identidad que corre evaluaciones en desarrollo son conceptualmente distintas incluso cuando las opera la misma persona — es el mismo patrón que ya se usaba con `OPENAI_API_KEY` (propia, separada del service principal). Acá se resuelve con una segunda identidad, "de evaluación":

1. **Conseguir credenciales de evaluación** (una de las dos):
   - Tu propio personal access token: en Databricks, `Settings > Developer > Access tokens > Generate new token`. Requiere que tu usuario tenga acceso al workspace (no solo a SQL). Si el token es de scopes acotados (no "all-apis"), como mínimo necesita `model-serving` y `mlflow` — ver la nota sobre `ToolCallCorrectness` más abajo.
   - O un service principal dedicado a evaluación (`sp-text2sql-eval` o similar) con acceso a model serving, distinto de `sp-text2sql-agent`.
2. **Instalar la dependencia del juez nativo** (no hace falta para el juez de OpenAI): `pip install databricks-agents`. Sin este paquete, `model="databricks"` falla con `ModuleNotFoundError: No module named 'databricks.agents'`.
3. **Completar en `.env`**:
   ```
   MLFLOW_GENAI_JUDGE_MODEL=databricks
   DATABRICKS_EVAL_TOKEN=<tu token>
   DATABRICKS_EVAL_HOST=   # opcional, solo si es un workspace distinto
   ```
4. **Correr igual que siempre**: `python Tests/run_evaluation.py`.

Internamente, `Tests/run_evaluation.py` (`preparar_entorno_evaluacion`/`restaurar_entorno`) primero crea el agente y arma el dataset — eso usa `sp-text2sql-agent` para el schema, las tools y las consultas de referencia, sin tocar nada de Databricks todavía. Recién antes de instanciar los scorers, saca `DATABRICKS_CLIENT_ID`/`DATABRICKS_CLIENT_SECRET` del entorno del proceso y pone en su lugar `DATABRICKS_HOST`/`DATABRICKS_TOKEN` con la identidad de evaluación. Al terminar (`finally`), restaura tanto las env vars como el tracking URI de MLflow al estado previo.

**Qué es distinto en la práctica** respecto de usar el juez de OpenAI: el juez nativo evalúa con un modelo alojado en el workspace de Databricks (consume presupuesto/DBUs de ese workspace, no tokens de `OPENAI_API_KEY`).

### Ver las corridas en la UI de Databricks (opcional)

Por default, aunque uses el juez nativo, las trazas siguen quedando solo en el `mlflow.db` local — el tracking backend y el juez son cosas independientes. Para que la corrida también aparezca en la UI de **Experiments** del workspace (con el tab **Traces** para inspeccionar cada caso: pregunta, SQL generado, resultado, veredicto y razonamiento de cada juez), completá además:

```
DATABRICKS_EVAL_EXPERIMENT_PATH=/Workspace/Users/tu-email-de-databricks@empresa.com/adventureworks-eval
```

Importante: la ruta tiene que apuntar a un **nombre de experimento dentro de** tu carpeta personal, no a la carpeta en sí — `.../Users/vos@empresa.com` sola falla con `INVALID_PARAMETER_VALUE: Cannot create non-DIRECTORY node at /Users: home folders must be DIRECTORYs` porque esa ruta ya existe como carpeta; hace falta un segmento extra al final (`.../adventureworks-eval`) para que MLflow cree un experimento nuevo *adentro* de la carpeta, no en lugar de ella.

Con esto seteado, `preparar_entorno_evaluacion()` además llama a `mlflow.set_tracking_uri("databricks")` + `mlflow.set_experiment(...)` (usando la misma identidad de evaluación, antes de invocar los scorers), y al terminar el script imprime el link directo a la corrida: `https://<host>/ml/experiments/<id>/runs/<run_id>`.

### Dos bugs reales encontrados practicando esto (y una limitación de permisos, no un bug)

1. **`predict_fn` se rompía mientras el juez nativo corría** — `ValueError: validate: more than one authorization method configured: oauth and pat`. Causa: el SDK de Databricks (`databricks.sdk.core.Config`) detecta credenciales de forma *ambiental* (lee `DATABRICKS_TOKEN` del proceso) además de las que se le pasan explícitamente. Como `preparar_credenciales_juez()` deja `DATABRICKS_TOKEN` seteado en el entorno mientras `mlflow.genai.evaluate(...)` corre — y `predict_fn` (que usa `sp-text2sql-agent` vía OAuth M2M) se ejecuta *adentro* de esa llamada, no antes — la conexión del service principal veía dos métodos de auth a la vez y fallaba. **Fix**: `src/db.py:_credential_provider()` ahora pasa `auth_type="oauth-m2m"` explícito a `Config(...)`, lo que le dice al SDK "usá este método sin ambigüedad" sin importar qué otra credencial ambiental haya. Sin este fix, cualquier evaluación con el juez nativo dejaba caerse las 8 preguntas.
2. **`RetrievalGroundedness` con el juez nativo marcaba "no" en casos con la cifra correcta** (ej. total de ventas 2012 — el número estaba bien, pero el juez no podía confirmar que fuera *del año 2012* mirando solo el resultado tabular). El juez de OpenAI había sido más permisivo con el mismo contexto; el nativo resultó más estricto y solo mira `page_content`, no `metadata`. **Fix**: `src/tools.py` ahora arma el `page_content` del span `RETRIEVER` incluyendo la consulta SQL ejecutada, no solo la tabla de resultado — así el "contexto recuperado" es autocontenido y no depende de que el juez interprete metadata. Con el fix, `retrieval_groundedness/mean` pasó de 0.125 a 1.0 en la misma corrida.
3. **`ToolCallCorrectness` con el juez nativo falla con `403: Provided access token does not have required scopes: all-apis`**, incluso con `model-serving` + `mlflow` ya otorgados. No es un bug de este proyecto: ese scorer en particular necesita el scope `all-apis` del token (más amplio que lo que alcanza para `Correctness`/`RetrievalGroundedness`). Queda documentado así — no se amplió el scope del token de evaluación solo para probar este scorer puntual, en línea con el mismo criterio de mínimo privilegio del resto del proyecto.

### Resultado con el juez nativo (`databricks`), tras los dos fixes

Con `model-serving` + `mlflow` como únicos scopes del token de evaluación: `correctness/mean = 0.875` (7/8 — mismo caso de la cuota trimestral vs. anual que con el juez de OpenAI) y `retrieval_groundedness/mean = 1.0` (7/7 casos con tool call; el 8vo no aplica, no hubo consulta). `tool_call_correctness` no se pudo correr por el scope faltante (punto 3 arriba). Los resultados de `Correctness`/`RetrievalGroundedness` son consistentes entre ambos jueces — buena señal de que la evaluación no depende de las particularidades de un proveedor de LLM en particular.
