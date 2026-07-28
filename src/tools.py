"""
Tool de LangChain que expone las vistas gold de ventas de AdventureWorks a
un agente, validando el SQL con sqlglot (ver sql_guard.py) antes de
ejecutarlo contra el Databricks SQL Warehouse.
"""
from __future__ import annotations

import logging

import mlflow
from databricks.sql import exc as databricks_exc
from langchain_core.tools import tool
from mlflow.entities import SpanType

from src.db import ConsultaTimeoutError, ejecutar_query
from src.sql_guard import SQLNoPermitidoError, aplicar_limite_filas, validar_select_readonly

logger = logging.getLogger(__name__)


def _formatear_tabla(columnas: list[str], filas: list[tuple]) -> str:
    """Formatea (columnas, filas) como texto tabular, o un aviso si esta vacio."""
    if not filas:
        return "La consulta no devolvio filas."
    encabezado = " | ".join(columnas)
    separador = "-" * len(encabezado)
    lineas_datos = [" | ".join(str(valor) for valor in fila) for fila in filas]
    return "\n".join([encabezado, separador, *lineas_datos])


@tool
def query_gold_view(query: str) -> str:
    """
    Ejecuta una consulta SQL de solo lectura (SELECT) sobre las vistas gold
    de ventas de AdventureWorks en Databricks Unity Catalog (catalog
    sales_prod, schema gold).

    Vistas disponibles:
    - vw_internet_sales: ventas B2C (fact + cliente + geografia + producto
      + fecha + territorio).
    - vw_reseller_sales: ventas B2B (fact + reseller + geografia +
      empleado/vendedor + producto + fecha + territorio).
    - vw_sales_quota: cuotas de venta por empleado y periodo (NO contiene
      ventas reales; se cruza con vw_reseller_sales para medir cumplimiento).

    Reglas de negocio:
    - Usar OrderDate (no DueDate/ShipDate) para agrupar por periodo, salvo
      que se pida explicitamente otra fecha.
    - SalesAmount es la metrica de ingresos recomendada (neto de descuento,
      antes de impuesto/flete).
    - UnitPrice es el precio historico de la transaccion; ListPrice es el
      precio actual del producto. No confundir.

    Restricciones tecnicas:
    - Una unica sentencia SELECT, sin DDL/DML, sin acceso a silver/bronze.
    - El resultado se recorta automaticamente a un maximo de filas y la
      ejecucion tiene un timeout; si se corta, achica el rango de fechas o
      agrega mas filtros y reintenta.
    - No se pueden hacer joins directos entre vistas por SQL: cada vista ya
      viene aplanada; si la pregunta cruza internet sales con reseller sales
      o con cuotas, hacer dos consultas separadas y combinar el resultado en
      la respuesta.

    Args:
        query: sentencia SQL SELECT a ejecutar sobre una de las vistas gold.

    Returns:
        Resultado en formato tabular como texto, o un mensaje describiendo
        por que la consulta fue rechazada o fallo.
    """
    try:
        statement = validar_select_readonly(query)
    except SQLNoPermitidoError as e:
        return f"Consulta rechazada: {e}"

    query_con_limite = aplicar_limite_filas(statement)

    try:
        # Span de tipo RETRIEVER: MLflow (scorer RetrievalGroundedness, paso
        # 4 del roadmap) usa este span para extraer el "contexto" real contra
        # el que se verifica que la respuesta del agente no invente cifras
        # que no vinieron de la consulta.
        with mlflow.start_span(name="fetch_gold_data", span_type=SpanType.RETRIEVER) as span:
            span.set_inputs({"query": query_con_limite})
            columnas, filas = ejecutar_query(query_con_limite)
            resultado_texto = _formatear_tabla(columnas, filas)
            # El "contexto recuperado" del span incluye la consulta SQL, no
            # solo el resultado: algunos jueces de RetrievalGroundedness solo
            # miran el page_content (no el metadata) al verificar que la
            # respuesta este fundamentada, y sin la consulta a la vista no
            # pueden confirmar que un filtro (ej. "año 2012") este reflejado
            # en el contexto, aunque el numero sea correcto.
            contexto_recuperado = (
                f"Consulta SQL ejecutada:\n{query_con_limite}\n\nResultado:\n{resultado_texto}"
            )
            span.set_outputs(
                [{"page_content": contexto_recuperado, "metadata": {"query": query_con_limite}}]
            )
    except ConsultaTimeoutError:
        return (
            "La consulta tardo demasiado y fue abandonada. Proba acotar el "
            "rango de fechas o agregar mas filtros."
        )
    except databricks_exc.Error as e:
        # Error controlado del SQL Warehouse (sintaxis, permisos, etc.): se
        # loguea el detalle completo para diagnostico, pero al agente solo
        # le llega un mensaje generico, nunca el traceback ni detalles de
        # infraestructura (host, warehouse id, stack interno del conector).
        logger.warning("Error del SQL Warehouse al ejecutar la consulta: %s", e)
        return (
            "No se pudo ejecutar la consulta en Databricks (error del SQL "
            "Warehouse). Revisa que la sintaxis y los nombres de columna "
            "sean correctos e intenta de nuevo."
        )
    except Exception as e:
        # Cualquier otro error inesperado (red, conexion, etc.): mismo
        # tratamiento, no se expone el detalle interno al agente.
        logger.exception("Error inesperado al ejecutar la consulta")
        return "Ocurrio un error inesperado al consultar Databricks. Intenta de nuevo."

    return resultado_texto
