"""
Conexion reutilizable a Databricks SQL Warehouse (sales_prod.gold) via OAuth
M2M con service principal. Misma logica de conexion que Tests/testconnection.py,
extraida a un modulo comun para que la puedan usar tanto los tests como las
tools del agente.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from typing import Iterator

from databricks import sql
from databricks.sdk.core import Config, oauth_service_principal
from dotenv import load_dotenv

from src.config import CATALOG, SCHEMA

load_dotenv()

HOST = os.environ["DATABRICKS_HOST"]
HTTP_PATH = os.environ["DATABRICKS_HTTP_PATH"]
CLIENT_ID = os.environ["DATABRICKS_CLIENT_ID"]
CLIENT_SECRET = os.environ["DATABRICKS_CLIENT_SECRET"]

# Timeout por defecto (segundos) para la ejecucion de una consulta. El
# connector de Databricks no expone un timeout de query nativo en
# cursor.execute, asi que se aplica a nivel de aplicacion: la ejecucion
# corre en un thread y se abandona (sin esperar) si supera el limite. La
# consulta puede seguir corriendo en el warehouse, pero el agente no queda
# colgado esperando una respuesta.
TIMEOUT_QUERY_SEG = int(os.environ.get("DATABRICKS_QUERY_TIMEOUT_SEG", "60"))


class ConsultaTimeoutError(TimeoutError):
    """La consulta supero el tiempo maximo permitido (TIMEOUT_QUERY_SEG)."""


def _credential_provider():
    # auth_type="oauth-m2m" explicito: el SDK de Databricks tambien detecta
    # credenciales de forma ambiental (ej. DATABRICKS_TOKEN en el entorno),
    # incluso cuando se pasan client_id/client_secret. Sin esto, si algo mas
    # en el proceso deja un DATABRICKS_TOKEN seteado (ver
    # Tests/run_evaluation.py:preparar_credenciales_juez, para el juez
    # nativo de Databricks), Config() ve dos metodos de auth a la vez y
    # falla con "more than one authorization method configured".
    config = Config(
        host=f"https://{HOST}",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        auth_type="oauth-m2m",
    )
    return oauth_service_principal(config)


@contextmanager
def obtener_conexion() -> Iterator["sql.client.Connection"]:
    """Abre una conexion OAuth M2M a Databricks SQL Warehouse y la cierra al salir."""
    with sql.connect(
        server_hostname=HOST,
        http_path=HTTP_PATH,
        credentials_provider=_credential_provider,
        catalog=CATALOG,
        schema=SCHEMA,
    ) as conn:
        yield conn


def _ejecutar_query_sincrono(query: str) -> tuple[list[str], list[tuple]]:
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(query)
            columnas = [desc[0] for desc in cursor.description]
            filas = cursor.fetchall()
            return columnas, filas


def ejecutar_query(
    query: str, timeout_seg: int = TIMEOUT_QUERY_SEG
) -> tuple[list[str], list[tuple]]:
    """
    Ejecuta `query` (ya validado) y devuelve (nombres_columnas, filas).
    Si la ejecucion supera `timeout_seg`, corta la espera y levanta
    ConsultaTimeoutError en vez de bloquear el agente indefinidamente.
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        futuro = executor.submit(_ejecutar_query_sincrono, query)
        try:
            return futuro.result(timeout=timeout_seg)
        except FutureTimeoutError as e:
            raise ConsultaTimeoutError(
                f"La consulta supero el tiempo maximo permitido ({timeout_seg}s)."
            ) from e


def obtener_esquema_gold() -> dict[str, list[tuple[str, str]]]:
    """
    Devuelve, para cada vista gold permitida, la lista real de columnas
    (nombre, tipo) tal como estan definidas ahora mismo en Unity Catalog
    (via information_schema). Se usa para armar el prompt de sistema del
    agente con los nombres de columna reales en vez de que el LLM los
    adivine (ver src/agent.py) — evita alucinar columnas al estilo
    SQL Server clasico (ej. "SalesPerson", "EmployeeName") que no existen
    en las vistas aplanadas.
    """
    from src.sql_guard import VISTAS_PERMITIDAS

    placeholders = ", ".join(f"'{vista}'" for vista in sorted(VISTAS_PERMITIDAS))
    query = (
        "SELECT table_name, column_name, data_type "
        f"FROM {CATALOG}.information_schema.columns "
        f"WHERE table_schema = '{SCHEMA}' AND table_name IN ({placeholders}) "
        "ORDER BY table_name, ordinal_position"
    )
    columnas, filas = ejecutar_query(query)
    idx_tabla, idx_columna, idx_tipo = (
        columnas.index("table_name"),
        columnas.index("column_name"),
        columnas.index("data_type"),
    )

    esquema: dict[str, list[tuple[str, str]]] = {vista: [] for vista in VISTAS_PERMITIDAS}
    for fila in filas:
        esquema[fila[idx_tabla]].append((fila[idx_columna], fila[idx_tipo]))
    return esquema
