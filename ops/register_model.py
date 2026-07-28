"""
Registra el agente Text-to-SQL (src/chat_agent.py, patron mlflow.pyfunc.ChatAgent)
como una nueva version de modelo en Unity Catalog Model Registry
(sales_prod.models.adventureworks_text2sql_agent). Paso 5 del roadmap.

El schema sales_prod.models se crea una unica vez a mano, con tu usuario admin
(CREATE SCHEMA IF NOT EXISTS sales_prod.models) — este script no lo crea, solo
registra versiones de modelo adentro. Ver Files/05-registro-y-deploy-endpoint.md.

El registro de modelo en Unity Catalog necesita que el run que lo genera viva
en un experimento real del workspace de Databricks (no alcanza con el
mlflow.db local de sqlite que usa src/agent.py para trazar conversaciones):
por eso este script usa la identidad ADMIN (ops/admin_auth.py, perfil de
Databricks CLI "text2sql-admin"), nunca el service principal de datos.

Requiere:
- Perfil de Databricks CLI "text2sql-admin" (databricks auth login --profile
  text2sql-admin), con permisos de Unity Catalog sobre tu usuario. Ver
  ops/admin_auth.py y Files/05-registro-y-deploy-endpoint.md.
- DATABRICKS_REGISTER_EXPERIMENT_PATH en el .env: ruta de experimento en el
  workspace, ej. /Users/vos@empresa.com/adventureworks-text2sql-register
  (tiene que apuntar a un NOMBRE de experimento dentro de tu carpeta
  personal, no a la carpeta en si).

Corre con: python -m ops.register_model
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

import mlflow
from mlflow.models.resources import DatabricksSQLWarehouse

from ops.admin_auth import identidad_admin
from src.agent import VAR_SALTEAR_TRAZABILIDAD
from src.chat_agent import crear_chat_agente
from src.db import CATALOG, HOST, HTTP_PATH

RAIZ_PROYECTO = Path(__file__).resolve().parent.parent
NOMBRE_MODELO_UC = f"{CATALOG}.models.adventureworks_text2sql_agent"

PREGUNTA_EJEMPLO = {
    "messages": [{"role": "user", "content": "Cuantas ventas de internet hubo en 2013?"}]
}


def _warehouse_id() -> str:
    # HTTP_PATH tiene forma "/sql/1.0/warehouses/<id>"
    return HTTP_PATH.rstrip("/").rsplit("/", 1)[-1]


def main():
    experimento = os.environ.get("DATABRICKS_REGISTER_EXPERIMENT_PATH")
    if not experimento:
        raise RuntimeError(
            "Falta DATABRICKS_REGISTER_EXPERIMENT_PATH en el .env: la ruta "
            "de un experimento dentro de tu carpeta personal del workspace "
            "(ej. /Users/vos@empresa.com/adventureworks-text2sql-register). "
            "Ver Files/05-registro-y-deploy-endpoint.md."
        )

    # MLflow valida el ChatAgent con un predict() real durante log_model, que
    # termina llamando a crear_agente() (src/agent.py) — esta bandera evita
    # que esa construccion reconfigure el tracking_uri/experiment que se
    # arma aca abajo para el registro. Ver src/agent.py:VAR_SALTEAR_TRAZABILIDAD.
    os.environ[VAR_SALTEAR_TRAZABILIDAD] = "1"

    with identidad_admin():
        mlflow.set_experiment(experimento)

        with mlflow.start_run(run_name="registro-chat-agent") as run:
            # IMPORTANTE: python_model es una INSTANCIA (no una ruta a
            # archivo / "models from code"). Se probo "models from code"
            # primero, pero mlflow guarda la ruta del archivo tal cual en los
            # metadatos del modelo (campo model_code_path) y el loader hace
            # os.path.basename(esa_ruta) para encontrar el archivo dentro del
            # artifact — en Windows esa ruta queda con backslashes, y
            # os.path.basename() corriendo en el contenedor de serving
            # (Linux) no reconoce "\" como separador, asi que devuelve la
            # ruta completa sin recortar y el contenedor busca un archivo
            # inexistente ("/model/C:\Users\...\chat_agent.py"). Es un bug de
            # compatibilidad Windows-al-loguear / Linux-al-servir de MLflow,
            # no algo evitable eligiendo el string de entrada. Con una
            # instancia, mlflow serializa el objeto con cloudpickle en vez de
            # guardar una ruta de archivo — sin ese problema. Para que esto
            # no vuelva a romper con el bug ORIGINAL (cloudpickle fallando
            # por locks de threads no picklables), AdventureWorksChatAgent.
            # predict() no cachea el agente LangGraph en self (ver
            # src/chat_agent.py).
            info_modelo = mlflow.pyfunc.log_model(
                name="chat_agent",
                python_model=crear_chat_agente(),
                registered_model_name=NOMBRE_MODELO_UC,
                code_paths=[str(RAIZ_PROYECTO / "src")],
                resources=[DatabricksSQLWarehouse(warehouse_id=_warehouse_id())],
                input_example=PREGUNTA_EJEMPLO,
                pip_requirements=str(RAIZ_PROYECTO / "requirements.txt"),
            )

        print(f"Modelo registrado: {NOMBRE_MODELO_UC}, version {info_modelo.registered_model_version}")
        print(f"Run: https://{HOST}/ml/experiments/{run.info.experiment_id}/runs/{run.info.run_id}")


if __name__ == "__main__":
    main()
