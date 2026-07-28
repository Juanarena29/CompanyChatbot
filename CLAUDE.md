# AdventureWorks Text-to-SQL Agent — Contexto del proyecto

Este archivo es el punto de entrada de contexto para Claude Code en este repo. Léelo completo antes de tocar código.

## Qué estamos construyendo

Un chatbot conversacional de analítica de ventas (Text-to-SQL) sobre el dataset AdventureWorks, con LangChain/LangGraph, que consulta datos en Databricks Unity Catalog. El objetivo del proyecto no es solo "que responda bien" — es demostrar buenas prácticas de AI engineering de punta a punta: arquitectura de datos en capas, aislamiento de permisos real (no solo en el prompt), trazabilidad completa (MLflow), evaluación automatizada tipo LLM-as-a-judge, memoria conversacional, guardrails, servido como endpoint versionado, y un loop de feedback humano. El frontend (con una librería de skills) se construye al final y está fuera de este roadmap.

Es un proyecto de portfolio orientado a roles de ingeniería de datos / MLOps / consultoría de IA — por eso el estándar es "nivel producción", no un notebook de demo.

## Stack

- **Orquestación del agente**: LangChain / LangGraph.
- **Datos**: Databricks Unity Catalog, arquitectura medallion. Catalog `sales_prod`, schemas `bronze`, `silver` (vía DLT), `gold` (vistas de consumo).
- **Trazabilidad y evaluación**: MLflow 3.x (`mlflow.langchain.autolog()`) + Databricks Agent Evaluation (LLM-as-a-Judge: `ToolCallCorrectness`, `Correctness`, `RetrievalGroundedness`).
- **Conexión a Databricks**: `databricks-sql-connector` + `databricks-sdk`, autenticación OAuth M2M (service principal), vía `python-dotenv` para config local.

## Arquitectura de datos (Bronze → Silver → Gold)

**Por qué existe esta capa**: el agente NUNCA debe consultar el modelo estrella normalizado de 12 tablas directamente. Cada join que el LLM tiene que razonar en inferencia es una fuente de error silencioso (condición de join mal armada = alucinación difícil de detectar). Por eso:

- **Silver**: las 12 tablas de AdventureWorks (hechos: `FactInternetSales`, `FactResellerSales`, `FactSalesQuota`; dimensiones: `DimCustomer`, `DimReseller`, `DimEmployee`, `DimProduct`, `DimProductSubcategory`, `DimProductCategory`, `DimSalesTerritory`, `DimGeography`, `DimDate`) tipadas, limpias, con `@dlt.expect`. Fuente de verdad, fiel al modelo original. **El agente no tiene acceso a este schema.**
- **Gold**: 3 vistas anchas, ya aplanadas (denormalizadas) para que casi cualquier pregunta de negocio se resuelva con un `WHERE`/`GROUP BY` sobre una sola tabla, sin joins:
  - `gold.vw_internet_sales` — ventas B2C (fact + cliente + geografía + producto + fecha + territorio).
  - `gold.vw_reseller_sales` — ventas B2B (fact + reseller + geografía + empleado/vendedor + producto + fecha + territorio).
  - `gold.vw_sales_quota` — cuotas de venta por empleado y período (NO contiene ventas reales; se cruza con `vw_reseller_sales` para medir cumplimiento).
- Columnas de imagen (`LargePhoto`, `EmployeePhoto`, `SalesTerritoryImage`) existen en silver por fidelidad pero se excluyen de gold — no aportan valor a SQL y gastan tokens.
- Ambigüedades de negocio ya documentadas como comments de Unity Catalog en las columnas (visibles con `DESCRIBE TABLE EXTENDED` o `information_schema`): usar `OrderDate` (no `DueDate`/`ShipDate`) para agrupar por período salvo que se pida explícitamente otra cosa; `SalesAmount` es la métrica de ingresos recomendada (neto de descuento, antes de impuesto/flete); `UnitPrice` es histórico de la transacción, `ListPrice` es el precio actual del producto — no confundir.

**El agente solo debe leer de `sales_prod.gold`. Nunca de `silver` ni `bronze`.** Esto está reforzado con permisos reales en Unity Catalog (no solo con instrucciones de prompt) — ver sección de seguridad.

## Seguridad / acceso (ya configurado, no tocar sin avisar)

- Service principal `sp-text2sql-agent` (Databricks-managed) con entitlement único: `Databricks SQL access`. Sin acceso a creación de clusters, admin, ni consumer/workspace access.
- Grants de Unity Catalog sobre el service principal: `USE CATALOG` en `sales_prod`, `USE SCHEMA` en `sales_prod.gold`, `SELECT` (solo lectura) en `sales_prod.gold`. Cero grants sobre `silver`/`bronze` — verificado que un intento de leer silver es rechazado a nivel de datos.
- Autenticación M2M vía OAuth (`client_id` + `client_secret`), nunca tokens personales.
- Config vive en `.env` (no versionado — ver `.gitignore`). Variables esperadas: `DATABRICKS_HOST`, `DATABRICKS_HTTP_PATH`, `DATABRICKS_CLIENT_ID`, `DATABRICKS_CLIENT_SECRET`, `DATABRICKS_CATALOG` (default `sales_prod`), `DATABRICKS_SCHEMA` (default `gold`).
- **Segunda service principal, `sp-text2sql-client`** (paso 6): identidad separada para quien CONSUME el Model Serving endpoint desde afuera (frontend/backend-for-frontend) — no confundir con `sp-text2sql-agent`. Sin ningún grant de Unity Catalog ni de SQL Warehouse (ni siquiera el entitlement `Databricks SQL access`); su único privilegio es `CAN_QUERY` sobre el serving endpoint `adventureworks-text2sql-agent`, otorgado vía `ops/aprovisionar_service_principal_cliente.py`. Ninguna de las dos SPs puede hacer lo que le corresponde a la otra (verificado: `sp-text2sql-agent` recibe 403 al invocar el endpoint; `sp-text2sql-client` no puede conectar al SQL Warehouse). Autenticación M2M vía OAuth (mismo patrón que `sp-text2sql-agent`), variables `DATABRICKS_CONSUMER_CLIENT_ID` / `DATABRICKS_CONSUMER_CLIENT_SECRET` en `.env`. Ver `Files/06-autenticacion-endpoint.md`.

## Estado actual del repo

```
databricks/
├── .env                        # credenciales, NO commitear
├── .gitignore
├── requirements.txt             # databricks-sql-connector, databricks-sdk, sqlglot, langchain/langgraph, mlflow...
├── src/                          # runtime del agente: lo unico que se empaqueta y sirve en el endpoint (code_paths)
│   ├── config.py                 # CATALOG/SCHEMA de Unity Catalog (fuente unica, sin requerir credenciales)
│   ├── db.py                     # conexión OAuth M2M + ejecutar_query con timeout
│   ├── sql_guard.py              # validación SELECT-only sobre gold + límite de filas
│   ├── prompt_guard.py           # mitigación básica de prompt injection
│   ├── tools.py                  # tool query_gold_view (LangChain)
│   ├── agent.py                  # agente ReAct LangGraph, memoria, mlflow.langchain.autolog()
│   └── chat_agent.py             # wrapper mlflow.pyfunc.ChatAgent (stateless) para serving
├── ops/                          # scripts de administracion/deploy, corridos a mano con la identidad admin (nunca los importa el agente)
│   ├── admin_auth.py             # identidad admin/deploy (perfil Databricks CLI "text2sql-admin")
│   ├── register_model.py         # registra el ChatAgent en sales_prod.models (UC)
│   ├── deploy_endpoint.py        # crea/actualiza el Model Serving endpoint + Inference Tables (AI Gateway)
│   ├── cargar_secreto_openai.py  # script de una sola vez: sube OPENAI_API_KEY al secret scope
│   └── aprovisionar_service_principal_cliente.py  # crea sp-text2sql-client + le otorga CAN_QUERY en el endpoint (paso 6)
├── consumer/                     # identidad y llamada HTTP para CONSUMIR el endpoint (frontend), separada de src/ y ops/
│   ├── auth.py                   # OAuth M2M con sp-text2sql-client, headers de autenticación
│   └── invoke.py                 # invocar_endpoint(): POST a /serving-endpoints/.../invocations
├── Tests/
│   ├── testconnection.py        # test de conexión OAuth M2M
│   ├── test_sql_guard.py
│   ├── test_prompt_guard.py
│   ├── test_query_gold_tool.py
│   ├── test_agent_memoria.py
│   ├── test_consumer_auth.py     # unit test de consumer/auth.py, sin red
│   ├── test_endpoint_serving.py  # smoke test HTTP contra el endpoint desplegado, vía consumer/invoke.py
│   ├── eval_dataset.py           # casos de evaluación (ver paso 4)
│   ├── run_evaluation.py         # corre mlflow.genai.evaluate
│   └── eval_results.csv          # detalle por caso de la ultima corrida (no versionar si crece mucho)
└── Files/                       # notas de cada paso del roadmap (01, 02, 03, 04, 05, 06, ...)
```

Pasos 1 a 4 del roadmap ya implementados (ver `Files/`). El agente responde preguntas de negocio con memoria conversacional, valida el SQL en dos capas (Unity Catalog + `sql_guard`), queda trazado con MLflow, y tiene una primera evaluación automatizada corrida (6/8 casos perfectos en Correctness/ToolCallCorrectness/RetrievalGroundedness).

Paso 5 corrido de punta a punta contra Databricks real (registro del modelo, deploy del endpoint, smoke test) — ver `Files/05-registro-y-deploy-endpoint.md` para el detalle. Modelo registrado en `sales_prod.models.adventureworks_text2sql_agent`; identidad de registro/deploy: perfil de Databricks CLI `text2sql-admin` (OAuth, tu propio usuario — ver `ops/admin_auth.py`), nunca `sp-text2sql-agent`. `DATABRICKS_EVAL_TOKEN` quedó reservado para el juez nativo de evaluación (paso 4); no se usa para administrar el registro ni el endpoint.

## Roadmap completo (en orden, excluye frontend)

1. ~~Tool de LangChain/LangGraph que envuelva la conexión de `testconnection.py`, con validación de SQL usando `sqlglot`~~ — hecho, ver [`Files/01-tool-validacion-sql.md`](Files/01-tool-validacion-sql.md).
2. ~~Bindear la tool a un agente LangGraph con **memoria conversacional**~~ — hecho, ver [`Files/02-agente-langgraph-memoria.md`](Files/02-agente-langgraph-memoria.md).
3. ~~Trazabilidad y guardrails: `mlflow.langchain.autolog()`; mitigación básica de prompt injection en la pregunta del usuario; límites de filas/timeout en las queries; manejo controlado de errores del SQL Warehouse~~ — hecho, ver [`Files/03-trazabilidad-guardrails.md`](Files/03-trazabilidad-guardrails.md).
4. ~~Dataset de evaluación (preguntas representativas, incluyendo cruces entre las 3 vistas gold) y primera corrida de evaluación LLM-as-a-judge (`ToolCallCorrectness`, `Correctness`, `RetrievalGroundedness`)~~ — hecho, ver [`Files/04-evaluacion-agente.md`](Files/04-evaluacion-agente.md). Nota: el juez usa un modelo de OpenAI (`mlflow.genai.scorers`), no el juez nativo `"databricks"` de Agent Evaluation, porque el service principal no tiene acceso al workspace — solo a SQL.
5. ~~Registrar el agente (patrón `mlflow.pyfunc` `ChatAgent`/`ResponsesAgent`) en Unity Catalog Model Registry y desplegarlo como Databricks Model Serving endpoint~~ — hecho y verificado contra Databricks real, ver [`Files/05-registro-y-deploy-endpoint.md`](Files/05-registro-y-deploy-endpoint.md).
6. ~~Autenticación (token/OAuth) para quien consuma la API del endpoint desde el frontend — capa separada del service principal de acceso a datos~~ — hecho y verificado contra Databricks real, ver [`Files/06-autenticacion-endpoint.md`](Files/06-autenticacion-endpoint.md).
7. Feedback humano: capturar thumbs up/down o corrección del usuario final, asociarlo a la traza correspondiente, usarlo para ampliar el dataset de evaluación con el tiempo.
8. Observabilidad operacional: dashboard de latencia/errores/costo sobre la Inference Table (ej. Lakehouse Monitoring) — complementa (no reemplaza) las trazas de razonamiento de MLflow.
9. Iterar prompt/schema description según resultados reales de evaluación y feedback, antes de considerar tablas pre-agregadas o gráficos.

(Después: frontend con librería de skills, consumiendo el endpoint del paso 5.)

## Ideas anotadas para más adelante

- **Preview + export de resultados grandes**: si una consulta devuelve más de la cota de filas (hoy 1000, ver `MAX_FILAS_DEFAULT` en `src/sql_guard.py`), en vez de truncar sin más, mostrarle al agente/usuario solo un preview (ej. 5 filas) y generar un CSV/Excel con el resultado completo para descargar aparte. Es lógica pura de Python (pandas/csv) en la tool, sin costo de LLM — de hecho ahorra tokens comparado con mandar filas de más como texto. Tiene sentido implementarlo recién cuando exista el endpoint/frontend (pasos 5-6), porque hoy no hay a dónde "entregarle" el archivo al usuario final.

## Convenciones

- Comentarios y docstrings en español, siguiendo el estilo de `testconnection.py`.
- No commitear `.env` ni ningún secreto.
- No expandir el acceso del agente más allá de `sales_prod.gold` sin que se decida explícitamente — es una decisión de arquitectura, no un detalle de implementación.
- Antes de agregar tablas gold pre-agregadas o funcionalidad de gráficos: eso es explícitamente el último paso del roadmap (paso 9), no antes.
