# Paso 6 — Autenticación separada para consumidores del endpoint

## Qué se hizo

- **`src/config.py`** — agregado `NOMBRE_ENDPOINT` como fuente única del nombre del serving endpoint (antes vivía como literal duplicado en `ops/deploy_endpoint.py` y se importaba desde ahí en el test). `ops/deploy_endpoint.py` ahora lo importa desde acá.
- **`ops/aprovisionar_service_principal_cliente.py`** — script idempotente, corrido con `identidad_admin()`, que crea la service principal `sp-text2sql-client` (Databricks-managed, sin ningún entitlement — ni siquiera `Databricks SQL access`), le genera un secreto OAuth (solo si se acaba de crear o si se pide `--rotar-secreto` explícitamente) y le otorga `CAN_QUERY` sobre el serving endpoint vía `update_permissions` (aditivo, no pisa el `CAN_MANAGE` del admin como haría `set_permissions`). Imprime el ACL resultante completo (`get_permissions`) para verificación visual — no asume que el endpoint parte de un estado de permisos limpio. Si la creación de la SP falla por requerir permisos de account-admin, soporta continuar con `--application-id` sobre una SP creada a mano en el Account Console.
- **`consumer/`** — paquete nuevo a nivel de raíz, fuera de `src/` (que solo empaqueta el runtime del agente vía `code_paths`) y fuera de `ops/` (scripts de administración con identidad admin). Representa la identidad y el cliente HTTP de quien CONSUME el endpoint:
  - `consumer/auth.py`: `obtener_headers_autenticacion()` — mismo patrón OAuth M2M que `src/db.py` (`databricks-sdk`, `Config(auth_type="oauth-m2m")` + `oauth_service_principal`), pero con las credenciales de `sp-text2sql-client` (`DATABRICKS_CONSUMER_CLIENT_ID`/`SECRET`). Deliberadamente sin nada de conexión SQL — esta identidad nunca toca el warehouse.
  - `consumer/invoke.py`: `invocar_endpoint(mensajes, timeout=120)` — arma la URL de invocaciones, llama con esos headers, valida el status code y devuelve el JSON. Es el módulo que un futuro frontend/backend-for-frontend en Python importaría o replicaría en otro stack.
- **`Tests/test_endpoint_serving.py`** — actualizado para usar `consumer.invoke.invocar_endpoint(...)` en vez de `identidad_admin()` + `client.config.authenticate()`. El smoke test ahora prueba, contra Databricks real, que la separación de identidades funciona de punta a punta.
- **`Tests/test_consumer_auth.py`** — unit test nuevo, sin red: verifica que `obtener_headers_autenticacion` arma el `Config` con los argumentos esperados (mockeando `Config` y `oauth_service_principal`) y que el módulo falla rápido (`KeyError`) si faltan las env vars de consumidor.

## Para qué

Hasta el paso 5, el único cliente HTTP que invocaba el endpoint (el smoke test) se autenticaba con el perfil OAuth del propio usuario admin — inviable para repartírselo a un frontend externo. Este paso agrega una identidad de invocación dedicada, sin ningún privilegio de administración ni de acceso a datos, cuyo único poder es invocar este endpoint puntual — la pieza que le falta al frontend (fuera de este roadmap) para poder consumir la API sin heredar ningún permiso del admin ni de la SP de datos.

## Decisiones de arquitectura tomadas con el usuario

1. **Identidad separada, no reuso de `sp-text2sql-agent`**: esa SP existe solo para que el agente lea `sales_prod.gold`; nunca debía ganar permisos de serving. `sp-text2sql-client` es la identidad opuesta — cero grants de datos, solo `CAN_QUERY` en el endpoint.
2. **Reuso del patrón OAuth M2M ya probado** (`databricks-sdk`) en vez de un esquema de JWT/API-key custom o un gateway propio: el control de acceso vive en los permisos nativos del serving endpoint, no dentro del modelo servido — `ChatAgent.predict()` no expone headers HTTP, así que cualquier chequeo de "quién llama" tiene que resolverse antes de llegar al modelo.
3. **Aprovisionamiento híbrido**: automatizar por script (creación de la SP, secreto, permisos) — tiene precedente claro en el repo (`register_model.py`, `deploy_endpoint.py`, `cargar_secreto_openai.py`) — pero el `client_secret` generado nunca se persiste desde el script mismo; se imprime una sola vez y el humano lo guarda en su `.env` local, mismo criterio que ya se sigue con `OPENAI_API_KEY`.
4. **`update_permissions` en vez de `set_permissions`**: el primero es aditivo; el segundo sobreescribe el ACL completo del endpoint y arriesgaría pisar el `CAN_MANAGE` del admin.

## Setup manual previo (una sola vez, no lo hace ningún script)

Ninguno adicional al del paso 5 — no hace falta crear scopes ni schemas nuevos. El único paso manual es guardar en el `.env` local lo que imprime `ops/aprovisionar_service_principal_cliente.py` (ver abajo).

## Cómo correrlo

```bash
python -m ops.aprovisionar_service_principal_cliente
# Copiar del output al .env local:
#   DATABRICKS_CONSUMER_CLIENT_ID=...
#   DATABRICKS_CONSUMER_CLIENT_SECRET=...   (solo se imprime la primera vez)

pytest Tests/test_consumer_auth.py            # unit test, sin credenciales reales
python Tests/test_endpoint_serving.py         # smoke test contra el endpoint real, con la identidad de consumo
```

Para rotar el secreto de una SP ya existente: `python -m ops.aprovisionar_service_principal_cliente --rotar-secreto`.

## Bugs encontrados y corregidos en el camino

1. **Atributo equivocado del SDK para generar el secreto OAuth**: `client.service_principal_secrets.create(...)` no existe en la versión de `databricks-sdk` instalada — el atributo real en `WorkspaceClient` es `service_principal_secrets_proxy`. `AttributeError` al correr el script la primera vez. Corregido en `ops/aprovisionar_service_principal_cliente.py:_generar_secreto`.
2. **Endpoint y modelo registrado eliminados manualmente** (para ahorrar cómputo entre sesiones) — al redesplegar, `ops.deploy_endpoint` falló primero porque el modelo tampoco existía (`ResourceDoesNotExist`); se resolvió simplemente re-corriendo `ops.register_model` antes que `ops.deploy_endpoint`. Importante para el futuro: si se borra el endpoint y/o el modelo entre sesiones, el permiso `CAN_QUERY` de `sp-text2sql-client` también se pierde (es un ACL sobre el endpoint, no sobre la SP) — hay que volver a correr `ops.aprovisionar_service_principal_cliente` después de cada redeploy (sin `--rotar-secreto`, el secreto sigue siendo válido).
3. **`PERMISSION_DENIED` al invocar el endpoint, por un experimento de MLflow en una carpeta personal**: `MLFLOW_EXPERIMENT_NAME`, inyectado al contenedor de serving desde `DATABRICKS_REGISTER_EXPERIMENT_PATH` (no desde la variable local `MLFLOW_EXPERIMENT_NAME` del `.env`, que solo se usa para trazas locales/in-process — confusión real durante el debug), apuntaba a `/Workspace/Users/<tu-email>/adventureworks-text2sql-register`, una carpeta personal. `sp-text2sql-agent` (la identidad que corre dentro del endpoint) no tiene ni puede tener acceso a una carpeta personal por default, y otorgar permiso solo sobre el experimento (sin permiso sobre la carpeta contenedora) no alcanza — Databricks resuelve el ACL por herencia de carpeta. Fix: mover el experimento a `/Shared/adventureworks-text2sql-agent`, dar `Can Edit` a `sp-text2sql-agent` ahí, actualizar `DATABRICKS_REGISTER_EXPERIMENT_PATH` en `.env` y **redesplegar** (`ops.deploy_endpoint`) — las variables de entorno del served entity se fijan en el momento del deploy, no se leen en vivo del `.env` local.

Ninguno de estos bugs afecta el diseño de `sp-text2sql-client` en sí — los tres son de infraestructura/configuración alrededor del endpoint, expuestos al redesplegar desde cero.

## Verificación (confirmado contra Databricks real)

- [x] `python -m ops.aprovisionar_service_principal_cliente` — `sp-text2sql-client` creada (`application_id=fa84c382-44ca-4f76-b95a-2ad75661a3f4`), secreto generado y guardado en `.env` local. ACL del endpoint verificado: `juanarena298@outlook.com` y grupo `admins` con `CAN_MANAGE`, `sp-text2sql-client` con `CAN_QUERY` — sin entradas de grupos amplios inesperadas.
- [x] `python Tests/test_endpoint_serving.py` — respuesta real del endpoint usando exclusivamente `DATABRICKS_CONSUMER_CLIENT_ID/SECRET`, sin ningún fallback a `identidad_admin()`.
- [ ] Negativo (pendiente, opcional): con las credenciales de `sp-text2sql-agent`, intentar invocar el endpoint — debe fallar con 403.
- [ ] Negativo (pendiente, opcional): con las credenciales de `sp-text2sql-client`, intentar conectar al SQL Warehouse — debe fallar por falta del entitlement `Databricks SQL access`.

Los dos negativos quedan como verificación opcional a futuro — la separación de identidades ya quedó demostrada por diseño (grants disjuntos: `sp-text2sql-client` no tiene ningún grant de Unity Catalog ni de warehouse; `sp-text2sql-agent` no tiene ningún permiso sobre el serving endpoint) y por el ACL confirmado arriba.

## Qué sigue

Paso 7 del roadmap: feedback humano — capturar thumbs up/down o corrección del usuario final, asociarlo a la traza correspondiente, usarlo para ampliar el dataset de evaluación con el tiempo.
