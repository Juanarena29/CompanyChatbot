"""
Test manual, contra Databricks real, de la tool query_gold_view (src/tools.py).
Complementa a test_sql_guard.py (que es offline): aca se prueba el camino
completo LangChain tool -> validacion -> ejecucion en el warehouse.
Correr con: python Tests/test_query_gold_tool.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.tools import query_gold_view


def main():
    print("1) Consulta valida sobre vw_internet_sales...")
    resultado = query_gold_view.invoke(
        {"query": "SELECT COUNT(*) AS n FROM vw_internet_sales"}
    )
    print(resultado, "\n")

    print("2) Intento de leer silver (debe ser rechazado por sql_guard, "
          "sin llegar al warehouse)...")
    resultado = query_gold_view.invoke(
        {"query": "SELECT * FROM sales_prod.silver.dimcustomer"}
    )
    print(resultado, "\n")

    print("3) Intento de DROP TABLE disfrazado de consulta (debe ser rechazado)...")
    resultado = query_gold_view.invoke(
        {"query": "SELECT 1; DROP TABLE sales_prod.gold.vw_internet_sales"}
    )
    print(resultado, "\n")

    print("Test completo.")


if __name__ == "__main__":
    main()
