"""
Validador de SQL de solo lectura para las vistas gold del agente Text-to-SQL.

Defensa en profundidad: el service principal ya tiene permisos acotados a
`sales_prod.gold` en Unity Catalog (SELECT unicamente, sin acceso a silver/
bronze). Esta capa rechaza el SQL generado por el LLM *antes* de que llegue
al warehouse, para no depender solo de los grants ni de las instrucciones
del prompt.
"""
from __future__ import annotations

import sqlglot
from sqlglot import exp

from src.config import CATALOG, SCHEMA

VISTAS_PERMITIDAS = {"vw_internet_sales", "vw_reseller_sales", "vw_sales_quota"}

# Tope de filas por consulta: guardrail contra respuestas gigantes (costo de
# tokens al volver al LLM, tiempo de espera) que ademas actua como limite de
# recursos independiente de lo que el LLM haya escrito en el SQL.
MAX_FILAS_DEFAULT = 1000

_TIPOS_NO_LECTURA = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Merge,
    exp.TruncateTable,
)


class SQLNoPermitidoError(ValueError):
    """El SQL propuesto no cumple las reglas de solo lectura sobre gold."""


def validar_select_readonly(sql_text: str) -> exp.Select:
    """
    Valida que `sql_text` sea una unica sentencia SELECT que solo
    referencia las vistas gold permitidas (`sales_prod.gold.*`).

    Devuelve el AST parseado si la consulta es valida. Lanza
    SQLNoPermitidoError con el motivo si no lo es.
    """
    sql_text = (sql_text or "").strip().rstrip(";")
    if not sql_text:
        raise SQLNoPermitidoError("La consulta esta vacia.")

    try:
        statements = [s for s in sqlglot.parse(sql_text, read="databricks") if s is not None]
    except Exception as e:
        raise SQLNoPermitidoError(f"No se pudo parsear el SQL: {e}") from e

    if len(statements) != 1:
        raise SQLNoPermitidoError(
            "Solo se permite una unica sentencia SELECT por consulta.")

    statement = statements[0]
    if not isinstance(statement, exp.Select):
        raise SQLNoPermitidoError(
            f"Solo se permiten sentencias SELECT, se recibio: {statement.key}")

    for nodo in statement.walk():
        if isinstance(nodo, _TIPOS_NO_LECTURA):
            raise SQLNoPermitidoError(
                f"Operacion no permitida dentro de la consulta: {nodo.key}")

    nombres_cte = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}

    for tabla in statement.find_all(exp.Table):
        nombre = tabla.name.lower()
        if nombre in nombres_cte:
            continue  # referencia a una CTE local, no a una tabla real

        if nombre not in VISTAS_PERMITIDAS:
            raise SQLNoPermitidoError(
                f"Tabla/vista no permitida: '{tabla.sql()}'. "
                f"Solo se puede leer de: {', '.join(sorted(VISTAS_PERMITIDAS))}."
            )

        catalog = (tabla.catalog or "").lower()
        if catalog and catalog != CATALOG:
            raise SQLNoPermitidoError(
                f"Catalog no permitido: '{catalog}'. Solo se permite '{CATALOG}'.")

        db = (tabla.db or "").lower()
        if db and db != SCHEMA:
            raise SQLNoPermitidoError(
                f"Schema no permitido: '{db}'. Solo se permite '{SCHEMA}'.")

    return statement


def aplicar_limite_filas(statement: exp.Select, max_filas: int = MAX_FILAS_DEFAULT) -> str:
    """
    Devuelve el SQL de `statement` (ya validado por validar_select_readonly)
    con un LIMIT aplicado: si la consulta no tiene LIMIT, se agrega
    `max_filas`; si ya tiene uno mayor a `max_filas`, se lo recorta. Un
    LIMIT explicito menor o igual a `max_filas` se respeta tal cual.
    """
    limite_actual = statement.args.get("limit")
    if limite_actual is not None:
        try:
            valor_actual = int(limite_actual.expression.this)
        except (AttributeError, TypeError, ValueError):
            valor_actual = None
        if valor_actual is not None and valor_actual <= max_filas:
            return statement.sql(dialect="databricks")

    return statement.limit(max_filas, dialect="databricks").sql(dialect="databricks")
