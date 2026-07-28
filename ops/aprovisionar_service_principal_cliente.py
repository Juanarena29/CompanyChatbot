"""
Aprovisiona la service principal `sp-text2sql-client` — la identidad
DEDICADA para quien consume el Model Serving endpoint desde afuera (frontend,
backend-for-frontend, etc). Paso 6 del roadmap.

Separacion deliberada de sp-text2sql-agent: esa SP existe solo para que el
agente lea sales_prod.gold (entitlement "Databricks SQL access" + SELECT en
gold, cero acceso al serving endpoint). sp-text2sql-client es lo opuesto: no
tiene ningun grant de Unity Catalog ni de SQL Warehouse — no necesita ni
siquiera el entitlement "Databricks SQL access" — su unico privilegio es
CAN_QUERY sobre el endpoint `adventureworks-text2sql-agent`. Ninguna de las
dos identidades puede hacer lo que le corresponde a la otra.

Idempotente pero no destructivo:
- Si la SP ya existe (buscada por display_name), no se recrea.
- El secreto OAuth solo se genera si la SP se acaba de crear, o si se pasa
  --rotar-secreto explicitamente. Regenerarlo invalida el secreto anterior y
  rompe a cualquier consumidor que ya lo tenga cargado, asi que nunca es
  automatico sobre una SP preexistente.
- El permiso CAN_QUERY se otorga con update_permissions (aditivo), nunca con
  set_permissions (que sobreescribe el ACL completo y arriesgaria pisar el
  CAN_MANAGE del admin). Se imprime el ACL resultante completo via
  get_permissions() para verificacion visual — el script no asume que el
  endpoint parte de un estado de permisos limpio.

El client_secret generado se imprime UNA sola vez por consola (Databricks no
permite recuperarlo despues) y nunca se escribe a un archivo del repo ni del
disco: hay que guardarlo a mano en el .env local como
DATABRICKS_CONSUMER_CLIENT_SECRET (junto con DATABRICKS_CONSUMER_CLIENT_ID).

Si la creacion de la SP falla por falta de permisos (crear service principals
puede requerir account-admin, no solo workspace-admin), el script indica
crearla a mano una vez en el Account Console y volver a correr pasando
--application-id con el id ya creado, para completar solo secreto + permisos.

Corre con: python -m ops.aprovisionar_service_principal_cliente
Para rotar el secreto de una SP ya existente:
    python -m ops.aprovisionar_service_principal_cliente --rotar-secreto
Si la SP ya fue creada a mano en el Account Console:
    python -m ops.aprovisionar_service_principal_cliente --application-id <id>
"""
from __future__ import annotations

import argparse

from databricks.sdk.errors import PermissionDenied
from databricks.sdk.service.iam import ServicePrincipal
from databricks.sdk.service.serving import (
    ServingEndpointAccessControlRequest,
    ServingEndpointPermissionLevel,
)

from ops.admin_auth import identidad_admin
from src.config import NOMBRE_ENDPOINT

NOMBRE_SP_CLIENTE = "sp-text2sql-client"


def _buscar_sp_existente(client) -> ServicePrincipal | None:
    for sp in client.service_principals.list(filter=f"displayName eq '{NOMBRE_SP_CLIENTE}'"):
        if sp.display_name == NOMBRE_SP_CLIENTE:
            return sp
    return None


def _crear_sp(client) -> ServicePrincipal:
    # Sin entitlements: a diferencia de sp-text2sql-agent, esta SP no
    # necesita ni "Databricks SQL access" — su unico rol es ser un principal
    # valido para el ACL del serving endpoint.
    try:
        return client.service_principals.create(display_name=NOMBRE_SP_CLIENTE)
    except PermissionDenied as e:
        raise RuntimeError(
            f"No se pudo crear la service principal '{NOMBRE_SP_CLIENTE}' "
            "(la creacion de service principals puede requerir permisos de "
            "account-admin, no solo workspace-admin). Creala a mano una vez "
            "en el Account Console (User management > Service principals) y "
            "volve a correr este script con --application-id <application_id "
            "de la SP recien creada> para continuar solo con secreto y permisos."
        ) from e


def _generar_secreto(client, sp: ServicePrincipal) -> str:
    # El atributo tipado en WorkspaceClient es "service_principal_secrets_proxy"
    # (no "service_principal_secrets") en la version de databricks-sdk instalada.
    respuesta = client.service_principal_secrets_proxy.create(service_principal_id=sp.id)
    return respuesta.secret


def _otorgar_permiso_endpoint(client, sp: ServicePrincipal) -> None:
    endpoint = client.serving_endpoints.get(NOMBRE_ENDPOINT)
    client.serving_endpoints.update_permissions(
        serving_endpoint_id=endpoint.id,
        access_control_list=[
            ServingEndpointAccessControlRequest(
                service_principal_name=sp.application_id,
                permission_level=ServingEndpointPermissionLevel.CAN_QUERY,
            )
        ],
    )

    permisos = client.serving_endpoints.get_permissions(serving_endpoint_id=endpoint.id)
    print(f"\nACL resultante del endpoint '{NOMBRE_ENDPOINT}':")
    for entrada in permisos.access_control_list or []:
        principal = (
            entrada.service_principal_name
            or entrada.user_name
            or entrada.group_name
            or "(desconocido)"
        )
        niveles = [p.permission_level.value for p in (entrada.all_permissions or [])]
        print(f"  - {principal}: {niveles}")
    print(
        "Revisa que no aparezcan grants amplios inesperados (ej. el grupo "
        "'users' con CAN_QUERY) antes de dar este paso por cerrado."
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--rotar-secreto",
        action="store_true",
        help="Genera un secreto OAuth nuevo aunque la SP ya exista (invalida el anterior).",
    )
    parser.add_argument(
        "--application-id",
        default=None,
        help=(
            "application_id de una SP ya creada a mano en el Account Console. "
            "Combinar con --rotar-secreto para generarle su primer secreto."
        ),
    )
    args = parser.parse_args()

    with identidad_admin() as client:
        if args.application_id:
            sp = next(
                (
                    s
                    for s in client.service_principals.list(
                        filter=f"applicationId eq '{args.application_id}'"
                    )
                ),
                None,
            )
            if sp is None:
                raise RuntimeError(
                    f"No se encontro ninguna service principal con application_id "
                    f"'{args.application_id}' en el workspace."
                )
            recien_creada = False
        else:
            sp = _buscar_sp_existente(client)
            recien_creada = sp is None
            if recien_creada:
                sp = _crear_sp(client)
                print(f"Service principal '{NOMBRE_SP_CLIENTE}' creada (application_id={sp.application_id}).")
            else:
                print(f"Service principal '{NOMBRE_SP_CLIENTE}' ya existe (application_id={sp.application_id}).")

        print(f"DATABRICKS_CONSUMER_CLIENT_ID={sp.application_id}")

        if recien_creada or args.rotar_secreto:
            secreto = _generar_secreto(client, sp)
            print(
                "DATABRICKS_CONSUMER_CLIENT_SECRET="
                f"{secreto}\n"
                "^ Guarda este secreto AHORA en tu .env local — Databricks no lo "
                "vuelve a mostrar despues de esta ejecucion."
            )
        else:
            print(
                "La SP ya existia y no se pidio --rotar-secreto: no se genero "
                "un secreto nuevo (evita invalidar el que ya este en uso)."
            )

        _otorgar_permiso_endpoint(client, sp)


if __name__ == "__main__":
    main()
