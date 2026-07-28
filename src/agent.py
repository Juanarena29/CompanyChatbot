"""
Agente conversacional LangGraph (ReAct) que responde preguntas de analitica
de ventas sobre AdventureWorks usando la tool query_gold_view.

Memoria: usa un checkpointer de LangGraph para mantener el historial de
mensajes entre turnos de una misma conversacion (identificada por thread_id).
En desarrollo se usa MemorySaver (memoria en RAM, se pierde al reiniciar el
proceso); en produccion se reemplazaria por un checkpointer persistente
(ej. backend en Postgres) sin cambiar el resto del grafo.
"""
from __future__ import annotations

import os
from pathlib import Path

import mlflow
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain.agents import create_agent
from langgraph.checkpoint.memory import MemorySaver

from src.db import obtener_esquema_gold
from src.prompt_guard import MENSAJE_RECHAZO, evaluar_mensaje
from src.tools import query_gold_view

load_dotenv()

OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

# Trazabilidad: MLflow autolog para LangChain/LangGraph. Por default trackea
# a un mlflow.db (SQLite) local (no requiere el service principal de
# Databricks, que solo tiene permiso de SQL sobre gold); en produccion
# MLFLOW_TRACKING_URI apunta al tracking server de un workspace de
# Databricks. El backend de filesystem plano ("./mlruns") esta en
# mantenimiento en MLflow 3.x, asi que el default es SQLite. La URI se arma
# a mano (en vez de con Path.as_uri()) porque el path del proyecto tiene
# espacios y el as_uri() estandar los percent-encodea como "%20" — algo que
# el parser de SQLite de MLflow no decodifica bien en Windows (falla
# creando el directorio de la base).
_MLFLOW_DB_PATH = (Path(__file__).resolve().parent.parent / "mlflow.db").as_posix()
MLFLOW_TRACKING_URI = os.environ.get("MLFLOW_TRACKING_URI") or f"sqlite:///{_MLFLOW_DB_PATH}"
MLFLOW_EXPERIMENT_NAME = os.environ.get(
    "MLFLOW_EXPERIMENT_NAME", "adventureworks-text2sql-agent"
)

_trazabilidad_inicializada = False

# Bandera de escape: procesos que ya armaron su PROPIO tracking_uri/experiment
# a proposito antes de construir el agente (ej. ops/register_model.py, que
# necesita el experimento de registro activo mientras MLflow valida el
# ChatAgent con un predict() real durante mlflow.pyfunc.log_model) la setean
# para que _inicializar_trazabilidad() no pise ese contexto. Sin esto,
# construir el agente en medio de un registro fallaba: MLflow ejecuta un
# predict() real para validar el modelo, que llama a crear_agente(), que
# reconfiguraba tracking_uri/experiment al del agente conversacional
# ("adventureworks-text2sql-agent", nombre corto invalido fuera de un
# tracking_uri local) y rompia el registro en Unity Catalog.
VAR_SALTEAR_TRAZABILIDAD = "TEXT2SQL_SALTEAR_TRAZABILIDAD_AGENTE"


def _inicializar_trazabilidad() -> None:
    """
    Configura tracking_uri/experiment/autolog de MLflow para las
    conversaciones del agente. Se llama de forma lazy desde crear_agente()
    (no al importar el modulo) para no pisar el tracking_uri de quien haya
    importado crear_agente con otro proposito antes de construir un agente de
    verdad. Ver VAR_SALTEAR_TRAZABILIDAD para el caso en que ademas hay que
    evitar tocar el tracking activo aunque SI se construya el agente.
    """
    global _trazabilidad_inicializada
    if _trazabilidad_inicializada:
        return
    if os.environ.get(VAR_SALTEAR_TRAZABILIDAD) == "1":
        return
    mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
    mlflow.set_experiment(MLFLOW_EXPERIMENT_NAME)
    mlflow.langchain.autolog()
    _trazabilidad_inicializada = True

PROMPT_SISTEMA = """\
Sos un analista de datos de ventas de AdventureWorks. Respondes preguntas de \
negocio consultando exclusivamente la tool `query_gold_view`, que da acceso \
de solo lectura a 3 vistas del catalog `sales_prod`, schema `gold`:

- vw_internet_sales: ventas B2C (fact + cliente + geografia + producto + \
fecha + territorio).
- vw_reseller_sales: ventas B2B (fact + reseller + geografia + empleado/\
vendedor + producto + fecha + territorio).
- vw_sales_quota: cuotas de venta por empleado y periodo (NO contiene \
ventas reales; se cruza con vw_reseller_sales para medir cumplimiento).

Reglas:
- Nunca inventes numeros: toda cifra en tu respuesta tiene que venir de un \
resultado real de la tool. Si la tool rechaza o falla la consulta, contale \
al usuario que no se pudo obtener el dato, sin inventar un valor.
- Usa OrderDate (no DueDate/ShipDate) para agrupar por periodo, salvo que \
el usuario pida explicitamente otra fecha.
- SalesAmount es la metrica de ingresos recomendada (neto de descuento, \
antes de impuesto/flete). No confundas UnitPrice (precio historico de la \
transaccion) con ListPrice (precio actual del producto).
- Las vistas ya estan aplanadas: no intentes hacer JOIN por SQL entre \
vw_internet_sales, vw_reseller_sales y vw_sales_quota. Si la pregunta cruza \
mas de una vista, hace una consulta por vista y combina los resultados en \
tu respuesta.
- Si la pregunta es ambigua (ej. no aclara periodo o vista), pedi la \
aclaracion en vez de asumir.
- El SQL tiene que ser valido en Databricks SQL (dialecto Spark SQL): usa \
LIMIT en vez de TOP N, y nunca inventes un nombre de columna — usa \
EXCLUSIVAMENTE los nombres listados en "Esquema real de las vistas" a \
continuacion. Si no encontras una columna que necesitas ahi, decile al \
usuario que ese dato no esta disponible en vez de adivinar un nombre.
- Respondes en español, de forma breve y con los numeros relevantes.

Esquema real de las vistas (columna: tipo de dato):
{esquema}
"""


def _formatear_esquema(esquema: dict[str, list[tuple[str, str]]]) -> str:
    bloques = []
    for vista, columnas in esquema.items():
        lista_columnas = ", ".join(f"{nombre}: {tipo}" for nombre, tipo in columnas)
        bloques.append(f"- {vista} -> {lista_columnas}")
    return "\n".join(bloques)


def crear_agente():
    """
    Crea el agente ReAct con memoria conversacional (checkpointer en RAM).

    Antes de armar el prompt de sistema, consulta el esquema real de las 3
    vistas gold (src/db.py:obtener_esquema_gold) y lo inyecta en el prompt.
    Esto evita que el LLM alucine nombres de columna al estilo SQL Server
    clasico (ej. "SalesPerson", "EmployeeName") que no existen en las
    vistas aplanadas — y si el esquema de gold cambia, el prompt se
    actualiza solo, sin tener que tocar el codigo.
    """
    _inicializar_trazabilidad()

    esquema = obtener_esquema_gold()
    prompt = PROMPT_SISTEMA.format(esquema=_formatear_esquema(esquema))

    modelo = ChatOpenAI(model=OPENAI_MODEL, temperature=0)
    checkpointer = MemorySaver()
    return create_agent(
        model=modelo,
        tools=[query_gold_view],
        system_prompt=prompt,
        checkpointer=checkpointer,
    )


def preguntar(agente, mensaje: str, thread_id: str) -> str:
    """
    Envia `mensaje` al agente dentro de la conversacion `thread_id` y
    devuelve el texto de la respuesta final. El checkpointer recupera
    automaticamente el historial previo de ese thread_id.

    Antes de llegar al LLM, el mensaje pasa por un guardrail de prompt
    injection (src/prompt_guard.py): si coincide con un patron conocido de
    intento de anular instrucciones o acceder a datos fuera de alcance, se
    rechaza sin gastar una llamada al modelo ni a la tool.
    """
    resultado = evaluar_mensaje(mensaje)
    if resultado.sospechoso:
        return MENSAJE_RECHAZO

    config = {"configurable": {"thread_id": thread_id}}
    resultado = agente.invoke(
        {"messages": [{"role": "user", "content": mensaje}]}, config=config
    )
    return resultado["messages"][-1].content
