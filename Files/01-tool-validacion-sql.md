# Paso 1 — Tool de LangChain con validación SQL (sqlglot)

## Qué se hizo

Se construyó la primera tool que el agente va a usar para consultar datos: una función expuesta con el decorador `@tool` de LangChain (`query_gold_view`, en [`src/tools.py`](../src/tools.py)) que recibe una sentencia SQL en texto, la valida, y si pasa la validación la ejecuta contra Databricks y devuelve el resultado en formato tabular.

Se dividió en tres módulos:

- **`src/db.py`** — la conexión OAuth M2M a Databricks (misma lógica que `Tests/testconnection.py`, pero reutilizable como función/context manager en vez de estar solo en un script de test).
- **`src/sql_guard.py`** — el validador. Usa [`sqlglot`](https://github.com/tobymao/sqlglot) para parsear el SQL a un AST (árbol de sintaxis) y verificar, antes de ejecutar nada:
  - que sea **una única sentencia**, tipo `SELECT` (nada de `INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `MERGE`, ni sentencias encadenadas con `;`);
  - que **todas las tablas referenciadas** sean `vw_internet_sales`, `vw_reseller_sales` o `vw_sales_quota` (con o sin calificar `sales_prod.gold.`);
  - que si se califica catalog/schema explícito, sea `sales_prod` / `gold` — nunca `silver` ni `bronze`.
- **`src/tools.py`** — la tool en sí: llama al validador, y solo si pasa ejecuta la query vía `src/db.py`. Si la validación falla o la query da error en el warehouse, devuelve un mensaje de texto controlado (nunca un traceback crudo).

## Para qué

Es el primer paso operativo del agente Text-to-SQL: hasta ahora solo existía el test de conexión (`testconnection.py`); esta tool es lo que el agente LangGraph va a invocar cuando decida que necesita datos para responder una pregunta de negocio. Sin esto no hay agente — es la pieza que conecta "lenguaje natural → SQL generado por el LLM → dato real".

## Por qué importa (seguridad en profundidad)

El proyecto ya tiene permisos reales en Unity Catalog: el service principal `sp-text2sql-agent` solo puede hacer `SELECT` sobre `sales_prod.gold`, sin ningún grant sobre `silver`/`bronze`. Eso ya bloquearía, a nivel de datos, cualquier intento de leer fuera de gold.

Pero confiar únicamente en eso tiene un problema: si algún día el service principal cambia de permisos, o el agente se reutiliza con otras credenciales, el único control que queda es lo que el LLM "decidió" escribir — y un LLM puede alucinar una query, o ser inducido por prompt injection a intentar un `DROP TABLE` o una lectura fuera de alcance. La capa de validación con `sqlglot` es **defensa en profundidad**: un control independiente, determinístico y verificable por código (no por prompt), que rechaza SQL peligroso o fuera de alcance *antes* de que llegue al warehouse. Los permisos de Unity Catalog y el `sql_guard` se complementan — ninguno reemplaza al otro.

## Cómo se probó

- **`Tests/test_sql_guard.py`** — 14 tests unitarios con `pytest`, sin conexión a Databricks (parseo puro con sqlglot): sentencias válidas, DML/DDL rechazadas, acceso a `silver` rechazado, tablas desconocidas rechazadas, catalog incorrecto rechazado, múltiples sentencias rechazadas, consulta vacía rechazada. Los 14 pasan.
- **`Tests/test_query_gold_tool.py`** — test manual contra Databricks real, llamando a la tool tal como la llamaría el agente: una consulta válida trae datos reales (60.398 filas en `vw_internet_sales`), un intento de leer `silver.dimcustomer` se rechaza sin llegar al warehouse, y un `DROP TABLE` inyectado con `;` también se rechaza.

## Qué sigue

Paso 2 del roadmap: bindear esta tool a un agente LangGraph con memoria conversacional (`checkpointer`), para que mantenga contexto entre turnos.
