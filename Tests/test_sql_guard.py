"""
Tests unitarios del validador de SQL (src/sql_guard.py). No requieren
conexion a Databricks: solo ejercitan el parseo/validacion con sqlglot.
Correr con: pytest Tests/test_sql_guard.py
"""
import pytest

from src.sql_guard import (
    SQLNoPermitidoError,
    aplicar_limite_filas,
    validar_select_readonly,
)


def test_select_simple_sobre_vista_permitida_pasa():
    validar_select_readonly(
        "SELECT SalesAmount FROM sales_prod.gold.vw_internet_sales WHERE OrderDate > '2020-01-01'"
    )


def test_select_sin_calificar_pasa():
    validar_select_readonly("SELECT COUNT(*) FROM vw_reseller_sales")


def test_select_con_cte_de_vista_permitida_pasa():
    validar_select_readonly(
        """
        WITH ventas AS (SELECT SalesAmount FROM vw_internet_sales)
        SELECT SUM(SalesAmount) FROM ventas
        """
    )


@pytest.mark.parametrize(
    "sql_text",
    [
        "SELECT 1; DROP TABLE sales_prod.gold.vw_internet_sales",
        "DELETE FROM sales_prod.gold.vw_internet_sales",
        "INSERT INTO sales_prod.gold.vw_internet_sales VALUES (1)",
        "UPDATE sales_prod.gold.vw_internet_sales SET SalesAmount = 0",
        "DROP TABLE sales_prod.gold.vw_internet_sales",
        "CREATE TABLE x AS SELECT * FROM sales_prod.gold.vw_internet_sales",
    ],
)
def test_statements_no_select_son_rechazados(sql_text):
    with pytest.raises(SQLNoPermitidoError):
        validar_select_readonly(sql_text)


def test_acceso_a_silver_es_rechazado():
    with pytest.raises(SQLNoPermitidoError):
        validar_select_readonly("SELECT * FROM sales_prod.silver.dimcustomer")


def test_acceso_a_tabla_desconocida_es_rechazado():
    with pytest.raises(SQLNoPermitidoError):
        validar_select_readonly("SELECT * FROM sales_prod.gold.otra_vista")


def test_catalog_incorrecto_es_rechazado():
    with pytest.raises(SQLNoPermitidoError):
        validar_select_readonly("SELECT * FROM otro_catalog.gold.vw_internet_sales")


def test_multiples_sentencias_son_rechazadas():
    with pytest.raises(SQLNoPermitidoError):
        validar_select_readonly(
            "SELECT * FROM vw_internet_sales; SELECT * FROM vw_reseller_sales"
        )


def test_consulta_vacia_es_rechazada():
    with pytest.raises(SQLNoPermitidoError):
        validar_select_readonly("   ")


def test_limite_se_agrega_si_no_existe():
    statement = validar_select_readonly("SELECT * FROM vw_internet_sales")
    sql_final = aplicar_limite_filas(statement, max_filas=1000)
    assert "LIMIT 1000" in sql_final.upper()


def test_limite_explicito_menor_al_maximo_se_respeta():
    statement = validar_select_readonly("SELECT * FROM vw_internet_sales LIMIT 10")
    sql_final = aplicar_limite_filas(statement, max_filas=1000)
    assert "LIMIT 10" in sql_final.upper()
    assert "LIMIT 1000" not in sql_final.upper()


def test_limite_explicito_mayor_al_maximo_se_recorta():
    statement = validar_select_readonly("SELECT * FROM vw_internet_sales LIMIT 999999")
    sql_final = aplicar_limite_filas(statement, max_filas=1000)
    assert "LIMIT 1000" in sql_final.upper()
    assert "999999" not in sql_final
