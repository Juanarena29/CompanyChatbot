"""
Identificadores de Unity Catalog y del serving endpoint, compartidos por
varios modulos (db.py, sql_guard.py, ops/deploy_endpoint.py, consumer/, etc).
Modulo separado (en vez de que unos importen de otros) para que sql_guard.py
pueda validar SQL sin requerir las credenciales de Databricks
(DATABRICKS_HOST/CLIENT_ID/CLIENT_SECRET) que db.py exige a nivel de modulo
— los tests offline de sql_guard (Tests/test_sql_guard.py) no deben
necesitar un .env con conexion real para correr.
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

CATALOG = os.environ.get("DATABRICKS_CATALOG", "sales_prod")
SCHEMA = os.environ.get("DATABRICKS_SCHEMA", "gold")

# Nombre del Model Serving endpoint (paso 5). Fuente unica para
# ops/deploy_endpoint.py, ops/aprovisionar_service_principal_cliente.py y
# consumer/invoke.py — evita duplicar el literal en cada modulo que necesita
# saber a que endpoint invocar/administrar.
NOMBRE_ENDPOINT = "adventureworks-text2sql-agent"
