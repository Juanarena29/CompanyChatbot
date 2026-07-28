"""
Identidad ADMIN para operaciones de gestion de Databricks que sp-text2sql-agent
no puede hacer (registrar un modelo en Unity Catalog, crear/actualizar un
Model Serving endpoint, administrar secret scopes) porque esta deliberadamente
limitado al entitlement "Databricks SQL access", sin acceso al workspace.

Se usa un perfil de Databricks CLI (`databricks auth login --profile
text2sql-admin`), autenticado por OAuth con tu propio usuario — no un
personal access token con scopes elegidos a mano. Se probaron dos
alternativas antes de esta y ambas resultaron mas fragiles:

1. Variables de entorno DATABRICKS_HOST/TOKEN "pisando" temporalmente las del
   service principal de datos (con pop/restore): se rompe en cuanto cualquier
   modulo en el medio de la operacion vuelve a importar src/db.py (ej.
   mlflow.pyfunc.log_model con "models from code" reejecuta chat_agent.py ->
   agent.py -> db.py), porque db.py llama load_dotenv() en su import y
   python-dotenv (override=False, el default) rellena cualquier variable
   AUSENTE del .env — CLIENT_ID/SECRET reaparecen solos a mitad de la
   operacion.
2. Un personal access token de scopes acotados (DATABRICKS_EVAL_TOKEN,
   creado en el paso 4 solo con model-serving + mlflow): alcanzaba para el
   juez nativo de evaluacion, pero no para Unity Catalog (create model
   version) ni para administrar secret scopes o serving endpoints — cada
   operacion nueva topaba con un scope faltante distinto.

El perfil de CLI evita ambos problemas: es una identidad separada (tu
usuario, no el service principal de datos) referenciada por NOMBRE en la URI
de MLflow (databricks://text2sql-admin, databricks-uc://text2sql-admin) y en
el WorkspaceClient (profile="text2sql-admin"), sin tocar os.environ en
absoluto — asi que no hay nada que otro modulo pueda pisar ni reintroducir a
mitad de camino, y no tiene el problema de scopes acotados de un PAT armado a
mano.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import mlflow
from databricks.sdk import WorkspaceClient

PERFIL_ADMIN = "text2sql-admin"


@contextmanager
def identidad_admin() -> Iterator[WorkspaceClient]:
    """
    Configura el tracking/registry de MLflow para usar el perfil admin
    (databricks://text2sql-admin, databricks-uc://text2sql-admin) y devuelve
    un WorkspaceClient autenticado con el mismo perfil. Restaura el
    tracking/registry uri previos al salir, incluso si algo falla adentro.
    """
    tracking_uri_previo = mlflow.get_tracking_uri()
    registry_uri_previo = mlflow.get_registry_uri()

    mlflow.set_tracking_uri(f"databricks://{PERFIL_ADMIN}")
    mlflow.set_registry_uri(f"databricks-uc://{PERFIL_ADMIN}")
    try:
        yield WorkspaceClient(profile=PERFIL_ADMIN)
    finally:
        mlflow.set_tracking_uri(tracking_uri_previo)
        mlflow.set_registry_uri(registry_uri_previo)
