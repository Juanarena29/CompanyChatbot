"""
Corre la evaluacion del agente Text-to-SQL con mlflow.genai.evaluate sobre
el dataset de Tests/eval_dataset.py.

Usa 3 scorers LLM-as-a-judge de mlflow.genai.scorers (equivalentes a los de
Databricks Agent Evaluation nombrados en el roadmap):
- Correctness: la respuesta del agente sostiene los hechos esperados,
  calculados en tiempo real contra Databricks (ver eval_dataset.py).
- ToolCallCorrectness: la tool se llamo con argumentos razonables para la
  pregunta. Se usa en modo "ground-truth free" (sin comparar contra un SQL
  de referencia exacto), porque la misma pregunta se puede resolver con mas
  de una consulta SQL valida.
- RetrievalGroundedness: la respuesta esta fundamentada en el resultado real
  de la consulta (span RETRIEVER agregado en src/tools.py), no inventada.

El juez por defecto es un modelo de OpenAI (configurable con
MLFLOW_GENAI_JUDGE_MODEL en .env) porque el service principal de Databricks
(sp-text2sql-agent) solo tiene acceso de SQL sobre gold, sin acceso al
workspace que hostea los jueces nativos de Databricks Agent Evaluation.

Si MLFLOW_GENAI_JUDGE_MODEL=databricks, se usa el juez nativo en su lugar,
pero con una identidad de EVALUACION separada (DATABRICKS_EVAL_TOKEN) del
service principal de datos — nunca se amplian los permisos de
sp-text2sql-agent para esto. Ver Files/04-evaluacion-agente.md, seccion
"Evaluar con el juez nativo de Databricks", para como configurarlo.

Si ademas se completa DATABRICKS_EVAL_EXPERIMENT_PATH, la corrida tambien
queda visible en la UI de Experiments del workspace de Databricks (no solo
en el mlflow.db local) — el script imprime la URL directa al terminar.

Requiere OPENAI_API_KEY (o DATABRICKS_EVAL_TOKEN si se usa el juez nativo)
y credenciales de Databricks reales en el .env.
Correr con: python Tests/run_evaluation.py
"""
from __future__ import annotations

import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

import mlflow
from eval_dataset import CASOS_EVALUACION
from mlflow.genai.scorers import Correctness, RetrievalGroundedness, ToolCallCorrectness

from src.agent import crear_agente, preguntar
from src.db import ejecutar_query

MODELO_JUEZ = os.environ.get("MLFLOW_GENAI_JUDGE_MODEL", "openai:/gpt-4o-mini")

# Ruta de experimento en el workspace de Databricks (ej.
# "/Users/vos@empresa.com/adventureworks-text2sql-eval"). Si se completa,
# ademas de usar el juez nativo, la corrida tambien queda visible en la UI
# de Experiments del workspace (no solo en el mlflow.db local). Solo tiene
# efecto si MLFLOW_GENAI_JUDGE_MODEL=databricks.
EXPERIMENTO_WORKSPACE = os.environ.get("DATABRICKS_EVAL_EXPERIMENT_PATH")


def preparar_entorno_evaluacion() -> dict | None:
    """
    Si MODELO_JUEZ == "databricks", prepara el entorno para que el juez
    nativo (y, si se completo DATABRICKS_EVAL_EXPERIMENT_PATH, tambien el
    tracking de MLflow) se autentiquen con una identidad de EVALUACION
    separada del service principal de datos (sp-text2sql-agent, que solo
    tiene acceso de SQL y no puede invocar model serving ni escribir
    experimentos en el workspace).

    Devuelve el estado previo (env vars + tracking uri/experimento) para
    restaurarlo con restaurar_entorno al terminar, o None si no aplica
    (juez de OpenAI, no se toca nada de Databricks).
    """
    if MODELO_JUEZ != "databricks":
        return None

    token_evaluacion = os.environ.get("DATABRICKS_EVAL_TOKEN")
    if not token_evaluacion:
        raise RuntimeError(
            "MLFLOW_GENAI_JUDGE_MODEL=databricks requiere DATABRICKS_EVAL_TOKEN "
            "en el .env: un personal access token tuyo (o de un service "
            "principal dedicado a evaluacion) con acceso al workspace, "
            "separado de sp-text2sql-agent. Ver Files/04-evaluacion-agente.md."
        )
    host_evaluacion = os.environ.get("DATABRICKS_EVAL_HOST") or os.environ.get(
        "DATABRICKS_HOST"
    )

    estado_previo = {
        "env": {
            "DATABRICKS_CLIENT_ID": os.environ.pop("DATABRICKS_CLIENT_ID", None),
            "DATABRICKS_CLIENT_SECRET": os.environ.pop("DATABRICKS_CLIENT_SECRET", None),
            "DATABRICKS_HOST": os.environ.get("DATABRICKS_HOST"),
            "DATABRICKS_TOKEN": os.environ.get("DATABRICKS_TOKEN"),
        },
        "tracking_uri": mlflow.get_tracking_uri(),
    }
    # Se sacan del entorno las credenciales del service principal de datos
    # (client_id/secret) para que el SDK de Databricks no pueda usarlas por
    # error al armar el cliente que invoca los jueces nativos: solo queda
    # disponible la identidad de evaluacion (token personal/dedicado).
    os.environ["DATABRICKS_HOST"] = host_evaluacion
    os.environ["DATABRICKS_TOKEN"] = token_evaluacion

    if EXPERIMENTO_WORKSPACE:
        mlflow.set_tracking_uri("databricks")
        mlflow.set_experiment(EXPERIMENTO_WORKSPACE)

    return estado_previo


def restaurar_entorno(estado_previo: dict | None) -> None:
    """Revierte los cambios de os.environ y tracking uri hechos por preparar_entorno_evaluacion."""
    if estado_previo is None:
        return
    for clave, valor in estado_previo["env"].items():
        if valor is None:
            os.environ.pop(clave, None)
        else:
            os.environ[clave] = valor
    mlflow.set_tracking_uri(estado_previo["tracking_uri"])


def _formatear_valor(valor) -> str:
    if isinstance(valor, Decimal):
        return f"{float(valor):.2f}"
    return str(valor)


def _fila_a_hecho(columnas: list[str], fila: tuple) -> str:
    partes = [f"{col} = {_formatear_valor(val)}" for col, val in zip(columnas, fila)]
    return "; ".join(partes)


def construir_expectativas(caso: dict) -> list[str]:
    """
    Ejecuta las consultas de referencia del caso contra Databricks y arma
    los hechos esperados a partir del dato real (no hardcodeado).
    """
    hechos = list(caso.get("expectativas_extra", []))
    for sql in caso.get("consultas_referencia", []):
        columnas, filas = ejecutar_query(sql)
        for fila in filas:
            hechos.append(_fila_a_hecho(columnas, fila))
    return hechos


def construir_dataset_evaluacion() -> list[dict]:
    dataset = []
    for caso in CASOS_EVALUACION:
        hechos = construir_expectativas(caso)
        dataset.append(
            {
                "inputs": {"pregunta": caso["pregunta"]},
                "expectations": {"expected_facts": hechos},
            }
        )
    return dataset


def main():
    # crear_agente() y construir_dataset_evaluacion() usan el service
    # principal de datos (sp-text2sql-agent) para el schema, las tools y las
    # consultas de referencia — se resuelven ANTES de tocar credenciales.
    agente = crear_agente()
    dataset = construir_dataset_evaluacion()

    def predict_fn(pregunta: str) -> str:
        # thread_id nuevo por caso: cada pregunta de evaluacion arranca una
        # conversacion aislada, sin arrastrar memoria de otros casos.
        return preguntar(agente, pregunta, thread_id=f"eval-{uuid.uuid4()}")

    estado_previo = preparar_entorno_evaluacion()
    try:
        scorers = [
            Correctness(model=MODELO_JUEZ),
            ToolCallCorrectness(model=MODELO_JUEZ),
            RetrievalGroundedness(model=MODELO_JUEZ),
        ]
        resultado = mlflow.genai.evaluate(data=dataset, predict_fn=predict_fn, scorers=scorers)

        if MODELO_JUEZ == "databricks" and EXPERIMENTO_WORKSPACE:
            host = os.environ["DATABRICKS_HOST"]
            experimento = mlflow.get_experiment_by_name(EXPERIMENTO_WORKSPACE)
            print(
                f"\nVer en Databricks: https://{host}/ml/experiments/"
                f"{experimento.experiment_id}/runs/{resultado.run_id}"
            )
    finally:
        restaurar_entorno(estado_previo)

    print(f"\n=== Metricas agregadas (juez: {MODELO_JUEZ}) ===")
    for nombre, valor in resultado.metrics.items():
        print(f"{nombre}: {valor}")

    tabla = resultado.tables.get("eval_results")
    if tabla is not None:
        ruta_csv = Path(__file__).resolve().parent / "eval_results.csv"
        tabla.to_csv(ruta_csv, index=False)
        print(f"\nDetalle por caso guardado en: {ruta_csv}")


if __name__ == "__main__":
    main()
