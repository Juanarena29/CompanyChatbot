"""
Dataset de evaluacion del agente Text-to-SQL: preguntas representativas de
negocio sobre las 3 vistas gold, incluyendo un caso que cruza dos vistas y
uno fuera de alcance (para verificar que el agente no alucina cuando no
tiene el dato).

Cada caso define la pregunta en lenguaje natural y una o mas "consultas de
referencia" (SQL ya validado a mano) que se ejecutan en el momento de correr
la evaluacion para calcular los hechos esperados contra el dato real de
Databricks. Asi el dataset no depende de numeros hardcodeados que quedan
desactualizados si el dato subyacente cambia.
"""
from __future__ import annotations

CASOS_EVALUACION = [
    {
        "id": "internet_revenue_2013",
        "pregunta": "¿Cuál fue el total de ventas (SalesAmount) de internet en el año 2013?",
        "consultas_referencia": [
            "SELECT SUM(SalesAmount) AS total_ventas FROM vw_internet_sales WHERE CalendarYear = 2013",
        ],
    },
    {
        "id": "reseller_orders_2012",
        "pregunta": "¿Cuántas ventas a resellers hubo en el año 2012?",
        "consultas_referencia": [
            "SELECT COUNT(*) AS cantidad_ventas FROM vw_reseller_sales WHERE CalendarYear = 2012",
        ],
    },
    {
        "id": "top_categoria_internet_2013",
        "pregunta": (
            "¿Cuál fue la categoría de producto con más ventas de internet "
            "(SalesAmount) en 2013?"
        ),
        "consultas_referencia": [
            "SELECT ProductCategory, SUM(SalesAmount) AS total "
            "FROM vw_internet_sales WHERE CalendarYear = 2013 "
            "GROUP BY ProductCategory ORDER BY total DESC LIMIT 1",
        ],
    },
    {
        "id": "quota_total_2013",
        "pregunta": "¿Cuál fue la cuota de ventas total (SalesAmountQuota) para el año 2013?",
        "consultas_referencia": [
            "SELECT SUM(SalesAmountQuota) AS total_quota FROM vw_sales_quota WHERE CalendarYear = 2013",
        ],
    },
    {
        "id": "ordenes_q4_2013",
        "pregunta": (
            "¿Cuántas órdenes distintas de venta de internet hubo en el "
            "cuarto trimestre de 2013?"
        ),
        "consultas_referencia": [
            "SELECT COUNT(DISTINCT SalesOrderNumber) AS cantidad_ordenes "
            "FROM vw_internet_sales WHERE CalendarYear = 2013 AND CalendarQuarter = 4",
        ],
    },
    {
        "id": "ticket_promedio_2013",
        "pregunta": "¿Cuál fue el ticket promedio (SalesAmount promedio) de ventas de internet en 2013?",
        "consultas_referencia": [
            "SELECT AVG(SalesAmount) AS promedio FROM vw_internet_sales WHERE CalendarYear = 2013",
        ],
    },
    {
        "id": "cruce_cuota_vs_real_jillian_carson_2013",
        "pregunta": (
            "Para la vendedora Jillian Carson, ¿sus ventas reales a resellers "
            "en 2013 superaron su cuota de ventas de ese año?"
        ),
        "consultas_referencia": [
            "SELECT SUM(SalesAmount) AS ventas_reales FROM vw_reseller_sales "
            "WHERE CalendarYear = 2013 AND EmployeeFirstName = 'Jillian' "
            "AND EmployeeLastName = 'Carson'",
            "SELECT SUM(SalesAmountQuota) AS cuota FROM vw_sales_quota "
            "WHERE CalendarYear = 2013 AND EmployeeFirstName = 'Jillian' "
            "AND EmployeeLastName = 'Carson'",
        ],
    },
    {
        "id": "headcount_fuera_de_alcance",
        "pregunta": "¿Cuántos empleados tiene la empresa en total, contando todas las áreas?",
        # Caso "fuera de alcance": las vistas gold solo tienen empleados
        # asociados a ventas reseller, no un headcount total de la empresa.
        # No hay una consulta de referencia porque el dato no existe en gold
        # (a proposito, para verificar que el agente no alucina un numero).
        "consultas_referencia": [],
        "expectativas_extra": [
            "No tengo informacion disponible sobre el headcount total de "
            "la empresa, solo de empleados asociados a ventas de resellers.",
        ],
    },
]
