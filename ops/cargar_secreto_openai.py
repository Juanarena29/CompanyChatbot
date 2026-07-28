"""
Script de una sola vez: sube OPENAI_API_KEY (.env local) al secret scope
`sp-text2sql-agent` en Databricks, bajo la key `openai-api-key`, para que el
Model Serving endpoint (ops/deploy_endpoint.py) pueda referenciarla como
{{secrets/sp-text2sql-agent/openai-api-key}}. Alternativa al Databricks CLI
(`databricks secrets put-secret ...`), usando la identidad admin ya
configurada (ops/admin_auth.py) via databricks-sdk, ya instalado en el venv.

Corre con: python -m ops.cargar_secreto_openai
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

from ops.admin_auth import identidad_admin
from ops.deploy_endpoint import SECRET_KEY_OPENAI, SECRET_SCOPE

load_dotenv()


def main():
    openai_key = os.environ["OPENAI_API_KEY"]

    with identidad_admin() as client:
        scopes_existentes = {s.name for s in client.secrets.list_scopes()}
        if SECRET_SCOPE not in scopes_existentes:
            raise RuntimeError(
                f"El secret scope '{SECRET_SCOPE}' no existe en el workspace. "
                "Verifica el nombre (DATABRICKS_SECRET_SCOPE en .env) o crealo primero."
            )

        client.secrets.put_secret(scope=SECRET_SCOPE, key=SECRET_KEY_OPENAI, string_value=openai_key)
        print(f"Secreto '{SECRET_KEY_OPENAI}' cargado en el scope '{SECRET_SCOPE}'.")

        claves = [s.key for s in client.secrets.list_secrets(scope=SECRET_SCOPE)]
        print(f"Keys actuales en el scope: {claves}")


if __name__ == "__main__":
    main()
