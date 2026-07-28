"""
Test de conexion a Databricks (sales_prod.gold) usando el service principal.
Correr con: python test_connection.py
Requiere: pip install databricks-sql-connector databricks-sdk python-dotenv
"""
import os
from dotenv import load_dotenv
from databricks import sql
from databricks.sdk.core import Config, oauth_service_principal

load_dotenv()  # lee el .env de la carpeta actual

HOST = os.environ["DATABRICKS_HOST"]
HTTP_PATH = os.environ["DATABRICKS_HTTP_PATH"]
CLIENT_ID = os.environ["DATABRICKS_CLIENT_ID"]
CLIENT_SECRET = os.environ["DATABRICKS_CLIENT_SECRET"]
CATALOG = os.environ.get("DATABRICKS_CATALOG", "sales_prod")
SCHEMA = os.environ.get("DATABRICKS_SCHEMA", "gold")


def credential_provider():
    config = Config(
        host=f"https://{HOST}",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
    )
    return oauth_service_principal(config)


def main():
    print(f"Conectando a {HOST} ...")
    with sql.connect(
        server_hostname=HOST,
        http_path=HTTP_PATH,
        credentials_provider=credential_provider,
        catalog=CATALOG,
        schema=SCHEMA,
    ) as conn:
        with conn.cursor() as cursor:
            print("Conexion OK. Probando SELECT sobre las 3 vistas gold...\n")

            for table in ["vw_internet_sales", "vw_reseller_sales", "vw_sales_quota"]:
                cursor.execute(
                    f"SELECT COUNT(*) AS n FROM {CATALOG}.{SCHEMA}.{table}")
                row = cursor.fetchone()
                print(f"  {table}: {row.n} filas")

            print("\nProbando que el permiso este correctamente ACOTADO a gold...")
            try:
                cursor.execute(
                    f"SELECT 1 FROM {CATALOG}.silver.dimcustomer LIMIT 1")
                print(
                    "  ATENCION: pudo leer silver. Revisar los grants, no deberia poder.")
            except Exception as e:
                print(
                    f"  OK, silver bloqueado como se espera. Detalle: {type(e).__name__}")

    print("\nTest completo.")


if __name__ == "__main__":
    main()
