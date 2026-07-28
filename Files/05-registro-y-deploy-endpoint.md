# Paso 5 — Registro en Unity Catalog y Databricks Model Serving endpoint

## Qué se hizo

- **`src/chat_agent.py`** — el agente ReAct de `src/agent.py` envuelto en el patrón `mlflow.pyfunc.ChatAgent` (`AdventureWorksChatAgent`), el contrato estándar de Databricks para agentes conversacionales servidos: `predict(messages, context, custom_inputs) -> ChatAgentResponse`. Stateless en dos sentidos: (1) de cara al protocolo, no depende del `MemorySaver` en RAM de `src/agent.py` — cada request trae la lista completa de mensajes de la conversación, sin persistencia server-side; (2) de cara a la serialización del objeto, `predict()` nunca cachea el agente LangGraph construido en `self` — lo arma como variable local en cada llamada (ver "Bugs encontrados" más abajo, por qué esto es necesario y no opcional).
- **`ops/admin_auth.py`** — helper compartido (`identidad_admin()`, context manager) con la identidad ADMIN para operaciones que `sp-text2sql-agent` no puede hacer: registrar un modelo en Unity Catalog, administrar un serving endpoint, cargar secrets. Usa un **perfil de Databricks CLI** (`text2sql-admin`, autenticado por OAuth con tu propio usuario), no variables de entorno ni un PAT de scopes acotados — ver "Bugs encontrados" por qué se descartaron esas dos alternativas.
- **`ops/register_model.py`** — registra `AdventureWorksChatAgent` (una instancia, no una ruta a archivo — ver bugs) como nueva versión de modelo en `sales_prod.models.adventureworks_text2sql_agent`. Fuerza el tracking de MLflow al perfil admin (`databricks://text2sql-admin`) porque el registro en UC necesita que el run viva en un experimento real del workspace. Declara `resources=[DatabricksSQLWarehouse(...)]` y `code_paths=["src"]` para empaquetar el módulo `src` completo (el runtime real del agente; `ops/` — scripts de administración ejecutados a mano — queda deliberadamente afuera del artefacto servido).
- **`ops/deploy_endpoint.py`** — crea o actualiza (idempotente) el serving endpoint `adventureworks-text2sql-agent`, apuntando siempre a la última versión registrada. Activa Inference Tables **vía AI Gateway** (`ai_gateway=AiGatewayConfig(inference_table_config=...)`, no el `auto_capture_config` "legacy" — deprecado en este workspace) sobre `sales_prod.models`. Las credenciales que el agente necesita **dentro del contenedor de serving** (client id/secret de `sp-text2sql-agent`, API key de OpenAI) se referencian como variables de entorno del served entity con `{{secrets/scope/key}}`.
- **`ops/cargar_secreto_openai.py`** — script de una sola vez para subir `OPENAI_API_KEY` al secret scope por SDK (alternativa al CLI, usado antes de tener el CLI instalado).
- **`Tests/test_endpoint_serving.py`** — smoke test que pega por HTTP directo (`requests` + `client.config.authenticate()`) al endpoint desplegado y valida que responde con el dato real esperado (52.801 ventas de internet en 2013). Deliberadamente **no** usa `client.serving_endpoints.query()` del SDK — ver bugs.

## Para qué

Hasta el paso 4, el agente solo corría in-process (tests, scripts locales). Este paso lo convierte en un servicio real con API HTTP versionada: es lo que el futuro frontend va a consumir, y habilita versionado champion/challenger de aquí en adelante.

## Resultado final (verificado contra Databricks real)

- Modelo registrado: `sales_prod.models.adventureworks_text2sql_agent`, versión 6 (`READY`).
- Endpoint `adventureworks-text2sql-agent`: estado `READY`.
- Smoke test: pregunta *"Cuantas ventas de internet hubo en 2013?"* → respuesta real del endpoint: *"En 2013 hubo un total de 52.801 ventas de internet"* — coincide con el valor ya validado en pasos anteriores (in-process y evaluación).
- Inference Table `sales_prod.models.adventureworks_text2sql_agent_payload` creada vía AI Gateway (población de filas es asíncrona/batch — no instantánea, no es un bug si tarda unos minutos en aparecer).

## Bugs encontrados y corregidos en el camino

Este paso fue el más largo del roadmap hasta ahora — varios problemas reales de la plataforma, no errores triviales de código:

1. **Serialización del `ChatAgent` con cloudpickle fallaba** (`cannot pickle '_thread.RLock' object`): `mlflow.pyfunc.log_model` para modelos `ChatAgent` **siempre** corre un `predict()` real de validación contra el `input_example` antes de guardar el modelo — sin importar si se pasa `input_example` o no. Si `predict()` cachea el agente LangGraph construido en `self` (para reusarlo en llamadas futuras), esa instancia queda con locks de threads (del cliente HTTP de OpenAI, del checkpointer) que `cloudpickle` no puede serializar.
   - Primer intento de fix: patrón "Models from code" (loguear una ruta a archivo en vez de un objeto, con `mlflow.models.set_model(...)`). Evita el problema de pickling, pero introdujo el bug #2.
   - Fix definitivo: `AdventureWorksChatAgent.predict()` nunca cachea el agente en `self` — lo reconstruye como variable local en cada llamada. La instancia queda siempre trivial de serializar. Se volvió al patrón de objeto instanciado (`python_model=crear_chat_agente()`), sin `set_model()`. Costo: cada request reconstruye el agente completo (incluida la consulta de esquema a Databricks), no hay reuso entre requests — aceptable para este proyecto, optimizable después si hiciera falta.
2. **"Models from code" rompía en el contenedor de serving (Linux) aunque funcionaba en local (Windows)**: `FileNotFoundError: /model/C:\Users\...\chat_agent.py`. MLflow resuelve el `python_model` recibido a una ruta ABSOLUTA con `Path(...).resolve()` sin importar si se pasa relativa o absoluta, y la guarda tal cual en el `MLmodel` (`model_code_path`). El loader hace `os.path.basename(esa_ruta)` para ubicar el archivo dentro del artifact — pero `os.path.basename()` en Linux solo reconoce `/` como separador, así que una ruta con backslashes de Windows no se recorta y el contenedor busca un archivo con nombre literal `C:\Users\...\chat_agent.py`, que no existe. Es un bug real de compatibilidad Windows-al-loguear / Linux-al-servir en `mlflow[databricks]==3.14.0` con "models from code", no algo evitable eligiendo qué string pasar. Resuelto abandonando "models from code" (ver bug #1, fix definitivo).
3. **Ambigüedad de autenticación** (`more than one authorization method configured: oauth and pat`) **y** **URLs sin scheme** (`No scheme supplied`): al intentar usar variables de entorno (`DATABRICKS_HOST`/`TOKEN`) para simular una "identidad admin" temporal (sacando `DATABRICKS_CLIENT_ID`/`SECRET` del entorno con `pop()`/restore), el mecanismo se rompía en cuanto cualquier módulo intermedio volvía a importar `src/db.py` — que llama `load_dotenv()` en su import, y `python-dotenv` (`override=False`, el default) rellena cualquier variable **ausente**, reintroduciendo las credenciales del service principal a mitad de la operación. Un intento intermedio con `auth_type="pat"` explícito resolvía la ambigüedad de auth, pero el problema de fondo (mezclar credenciales por variables de entorno del mismo proceso) seguía siendo frágil.
4. **`sql-connect` de un token de scopes acotados**: `DATABRICKS_EVAL_TOKEN` (el PAT armado en el paso 4 solo con `model-serving`+`mlflow`) daba `PermissionDenied: ... does not have required scopes: unity-catalog` (y también `secrets`) al intentar registrar el modelo o administrar secrets. No alcanzaba para las operaciones de este paso.
   - **Fix definitivo a los bugs #3 y #4 juntos**: identidad admin vía **perfil de Databricks CLI** (`databricks auth login --profile text2sql-admin`, OAuth con tu propio usuario), referenciado por nombre en las URIs de MLflow (`databricks://text2sql-admin`, `databricks-uc://text2sql-admin`) y en `WorkspaceClient(profile="text2sql-admin")` — sin tocar `os.environ` en ningún momento, así que no hay nada que otro módulo pueda pisar ni reintroducir a mitad de camino, y sin las limitaciones de scope de un PAT armado a mano.
5. **`src/agent.py` reconfiguraba el tracking de MLflow con solo importarlo**: `chat_agent.py` importa `crear_agente` de `agent.py`, y el módulo tenía `mlflow.set_tracking_uri(...)`/`mlflow.set_experiment(...)` a nivel de módulo — se disparaban en cuanto `chat_agent.py` se importaba durante el registro, pisando el experimento de registro con el nombre corto del agente conversacional (inválido fuera de un tracking_uri local). Fix: esa inicialización se movió a una función lazy (`_inicializar_trazabilidad()`), llamada solo al construir el agente de verdad, con una bandera de escape (`VAR_SALTEAR_TRAZABILIDAD`) para cuando el proceso llamador (como el registro) ya armó su propio contexto de tracking.
6. **Inference Tables "legacy" (`auto_capture_config` directo en el endpoint) deprecadas** en este workspace: `InvalidParameterValue: Legacy inference tables have been deprecated. ... Please use AI Gateway inference tables instead`. Fix: `AiGatewayConfig(inference_table_config=AiGatewayInferenceTableConfig(...))`, pasado en `create()`/`put_ai_gateway()` en vez de `auto_capture_config`.
7. **Falta la dependencia de storage de Azure** para subir artefactos a Unity Catalog (`ModuleNotFoundError: No module named 'azure'`): agregado `mlflow[databricks]` a `requirements.txt`.
8. **El método tipado `client.serving_endpoints.query()` del SDK descarta la respuesta de un `ChatAgent`**: el dataclass `QueryEndpointResponse` de `databricks-sdk` no tiene un campo `messages` (asume el esquema estándar de OpenAI, con `choices`) — la respuesta real del endpoint (`{"messages": [...]}`, esquema `ChatAgent`) se pierde silenciosamente al parsearla a ese tipo, aunque el endpoint responda bien. El smoke test pega por HTTP directo (`requests` + `client.config.authenticate()`) en vez de usar `.query()`.
9. Un registro fallido a mitad de subida (por el bug #7, antes de instalar la dependencia faltante) dejó la versión 1 del modelo trabada en `PENDING_REGISTRATION` para siempre — se identificó como inofensivo (el endpoint sirve la última versión, no esa) y se borró (`client.model_versions.delete(...)`) para mantener el historial limpio.

Ninguno de estos bugs afecta la arquitectura de seguridad del proyecto: `sp-text2sql-agent` nunca se usó ni se amplió para ninguna de estas operaciones administrativas; solo la identidad admin (tu usuario, vía CLI) las hizo.

## Decisiones de arquitectura tomadas con el usuario

1. **Ubicación del modelo en Unity Catalog**: `sales_prod.models` (schema nuevo, separado de `gold`).
2. **Credenciales del endpoint en runtime**: Secret Scope de Databricks (`sp-text2sql-agent`, keys `client-id` / `client-secret` / `openai-api-key`), referenciado por el served entity — nunca hardcodeado ni pasado por `.env` al contenedor de serving.
3. **Identidad de registro/deploy**: perfil de Databricks CLI (`text2sql-admin`), no `DATABRICKS_EVAL_TOKEN` ni un service principal nuevo — ver bug #3/#4 arriba para el porqué. `sp-text2sql-agent` sigue limitado exclusivamente a `Databricks SQL access`.
4. **Memoria conversacional en el endpoint**: no hay, por ahora — `ChatAgent.predict()` es stateless y espera el historial completo en cada request.

## Setup manual previo (una sola vez, no lo hace ningún script)

0. **Databricks CLI + perfil admin**:
   ```bash
   databricks auth login --profile text2sql-admin
   ```
   Tu usuario necesita permisos de Unity Catalog (crear versión de modelo, gestionar secrets) y de Model Serving (crear/actualizar endpoint) en el workspace.
1. **Schema de modelos en Unity Catalog**:
   ```sql
   CREATE SCHEMA IF NOT EXISTS sales_prod.models;
   ```
2. **Secret scope con las tres credenciales** que necesita el contenedor de serving:
   ```bash
   databricks secrets create-scope sp-text2sql-agent   # si no existe
   databricks secrets put-secret sp-text2sql-agent client-id
   databricks secrets put-secret sp-text2sql-agent client-secret
   databricks secrets put-secret sp-text2sql-agent openai-api-key
   ```
3. **Completar en `.env`**: `DATABRICKS_REGISTER_EXPERIMENT_PATH` (ruta de experimento dentro de tu carpeta personal del workspace). `DATABRICKS_SECRET_SCOPE`/`OPENAI_SECRET_KEY` solo si usaste otros nombres que los default.

## Cómo correrlo

```bash
python -m ops.register_model     # registra una nueva version del modelo en UC
python -m ops.deploy_endpoint    # crea o actualiza el endpoint con esa version
python Tests/test_endpoint_serving.py   # smoke test contra el endpoint real
```

## Qué sigue

Paso 6 del roadmap: autenticación (token/OAuth) para quien consuma la API del endpoint desde el frontend — capa separada del service principal de acceso a datos.
