"""
Crea o actualiza el Databricks Model Serving endpoint que sirve el agente
Text-to-SQL registrado en Unity Catalog (ops/register_model.py). Paso 5 del
roadmap. Activa Inference Tables via AI Gateway (las Inference Tables
"legacy", configuradas con auto_capture_config directo en el endpoint, estan
deprecadas en este workspace — Databricks devuelve InvalidParameterValue si
se intenta usarlas) para que cada request/response del endpoint quede
persistido automaticamente en una tabla Delta, ademas de las trazas de MLflow.

Idempotente: si el endpoint ya existe, actualiza su config para apuntar a la
ultima version registrada del modelo; si no existe, lo crea.

Identidad: se administra con la identidad ADMIN (ops/admin_auth.py), igual
que el registro del modelo — sp-text2sql-agent no tiene permiso para
administrar serving endpoints, solo para leer datos.

Credenciales en tiempo de ejecucion del endpoint: dentro del contenedor de
serving, el agente (via src/db.py) necesita autenticarse contra el SQL
Warehouse como sp-text2sql-agent y contra OpenAI. Esas credenciales viven en
un Secret Scope de Databricks ya creado a mano (nunca hardcodeadas ni en
texto plano en la config del endpoint) y se referencian como variables de
entorno del served entity con la sintaxis "{{secrets/scope/key}}", que
Databricks resuelve en runtime. Ver Files/05-registro-y-deploy-endpoint.md
para como crear el scope y cargar los secrets.

Corre con: python -m ops.deploy_endpoint
"""
from __future__ import annotations

import os

from databricks.sdk.errors import NotFound
from databricks.sdk.service.serving import (
    AiGatewayConfig,
    AiGatewayInferenceTableConfig,
    EndpointCoreConfigInput,
    ServedEntityInput,
)

from ops.admin_auth import identidad_admin
from ops.register_model import NOMBRE_MODELO_UC
from src.config import NOMBRE_ENDPOINT
from src.db import CATALOG, HOST, HTTP_PATH, SCHEMA

# Secret scope con las credenciales de sp-text2sql-agent y de OpenAI, creado
# a mano en Databricks (ver Files/05-registro-y-deploy-endpoint.md).
SECRET_SCOPE = os.environ.get("DATABRICKS_SECRET_SCOPE", "sp-text2sql-agent")
SECRET_KEY_CLIENT_ID = "client-id"
SECRET_KEY_CLIENT_SECRET = "client-secret"
SECRET_KEY_OPENAI = os.environ.get("OPENAI_SECRET_KEY", "openai-api-key")

# Schema de Unity Catalog donde se registran las Inference Tables generadas
# por el endpoint (mismo catalog que el modelo, schema separado de gold para
# no mezclar tablas de observabilidad con datos de negocio).
SCHEMA_INFERENCE_TABLES = "models"

# Experimento de MLflow donde el endpoint traza cada conversacion en runtime.
# Sin esto, src/agent.py cae a su default (sqlite local dentro del
# contenedor efimero de serving) y las trazas nunca llegan a Databricks. Se
# reusa el mismo experimento de registro (DATABRICKS_REGISTER_EXPERIMENT_PATH
# en el .env, ver ops/register_model.py) para no dispersar el registro y las
# trazas de conversaciones reales en dos lugares distintos del workspace.
MLFLOW_EXPERIMENT_PATH_SERVING = os.environ.get("DATABRICKS_REGISTER_EXPERIMENT_PATH")
if not MLFLOW_EXPERIMENT_PATH_SERVING:
    raise RuntimeError(
        "Falta DATABRICKS_REGISTER_EXPERIMENT_PATH en el .env: se reusa como "
        "experimento de trazas del endpoint en runtime."
    )


def _referencia_secreto(clave: str) -> str:
    return f"{{{{secrets/{SECRET_SCOPE}/{clave}}}}}"


def _ultima_version(client) -> str:
    versiones = list(client.model_versions.list(full_name=NOMBRE_MODELO_UC))
    if not versiones:
        raise RuntimeError(
            f"No hay ninguna version registrada de {NOMBRE_MODELO_UC}. "
            "Corre primero: python -m ops.register_model"
        )
    return str(max(int(v.version) for v in versiones))


def _config_endpoint(entity_version: str) -> EndpointCoreConfigInput:
    return EndpointCoreConfigInput(
        name=NOMBRE_ENDPOINT,
        served_entities=[
            ServedEntityInput(
                name="chat-agent",
                entity_name=NOMBRE_MODELO_UC,
                entity_version=entity_version,
                workload_size="Small",
                scale_to_zero_enabled=True,
                environment_vars={
                    "DATABRICKS_HOST": HOST,
                    "DATABRICKS_HTTP_PATH": HTTP_PATH,
                    "DATABRICKS_CATALOG": CATALOG,
                    "DATABRICKS_SCHEMA": SCHEMA,
                    "DATABRICKS_CLIENT_ID": _referencia_secreto(SECRET_KEY_CLIENT_ID),
                    "DATABRICKS_CLIENT_SECRET": _referencia_secreto(SECRET_KEY_CLIENT_SECRET),
                    "OPENAI_API_KEY": _referencia_secreto(SECRET_KEY_OPENAI),
                    "MLFLOW_TRACKING_URI": "databricks",
                    "MLFLOW_EXPERIMENT_NAME": MLFLOW_EXPERIMENT_PATH_SERVING,
                },
            )
        ],
    )


def _config_ai_gateway() -> AiGatewayConfig:
    return AiGatewayConfig(
        inference_table_config=AiGatewayInferenceTableConfig(
            catalog_name=CATALOG,
            schema_name=SCHEMA_INFERENCE_TABLES,
            table_name_prefix="adventureworks_text2sql_agent",
            enabled=True,
        )
    )


def main():
    with identidad_admin() as client:
        entity_version = _ultima_version(client)
        config = _config_endpoint(entity_version)
        ai_gateway = _config_ai_gateway()

        try:
            client.serving_endpoints.get(NOMBRE_ENDPOINT)
            existe = True
        except NotFound:
            existe = False

        if existe:
            print(
                f"Endpoint '{NOMBRE_ENDPOINT}' ya existe, actualizando a version {entity_version}...")
            client.serving_endpoints.update_config_and_wait(
                name=NOMBRE_ENDPOINT,
                served_entities=config.served_entities,
            )
            client.serving_endpoints.put_ai_gateway(
                name=NOMBRE_ENDPOINT,
                inference_table_config=ai_gateway.inference_table_config,
            )
        else:
            print(
                f"Creando endpoint '{NOMBRE_ENDPOINT}' con version {entity_version}...")
            client.serving_endpoints.create_and_wait(
                name=NOMBRE_ENDPOINT, config=config, ai_gateway=ai_gateway
            )

        print(f"Endpoint listo: https://{HOST}/ml/endpoints/{NOMBRE_ENDPOINT}")


if __name__ == "__main__":
    main()
