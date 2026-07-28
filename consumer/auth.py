"""
Autenticacion OAuth M2M para quien CONSUME el Model Serving endpoint desde
afuera (frontend, backend-for-frontend). Paso 6 del roadmap.

Usa la service principal sp-text2sql-client (ver
ops/aprovisionar_service_principal_cliente.py), deliberadamente separada de
sp-text2sql-agent (src/db.py): esa otra SP solo puede leer sales_prod.gold y
no tiene ningun permiso sobre el serving endpoint; esta solo tiene CAN_QUERY
sobre el endpoint y ningun grant de Unity Catalog ni de SQL Warehouse. Por
eso este modulo, a diferencia de src/db.py, no expone nada de conexion SQL.

Mismo patron de auth que src/db.py y que Tests/test_endpoint_serving.py usaba
hasta ahora con identidad_admin() (databricks-sdk, Config con
auth_type="oauth-m2m" + oauth_service_principal), apuntando a una identidad
distinta con un scope de permisos distinto.
"""
from __future__ import annotations

import os

from databricks.sdk.core import Config, oauth_service_principal
from dotenv import load_dotenv

load_dotenv()

HOST = os.environ["DATABRICKS_HOST"]
CLIENT_ID = os.environ["DATABRICKS_CONSUMER_CLIENT_ID"]
CLIENT_SECRET = os.environ["DATABRICKS_CONSUMER_CLIENT_SECRET"]


def obtener_headers_autenticacion() -> dict[str, str]:
    """Headers HTTP (Authorization: Bearer ...) para invocar el serving endpoint."""
    config = Config(
        host=f"https://{HOST}",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        auth_type="oauth-m2m",
    )
    return oauth_service_principal(config)()
