"""
Invoca el Model Serving endpoint ya desplegado (ops/deploy_endpoint.py) con la
identidad de consumo (consumer/auth.py). Este es el modulo que un futuro
frontend/backend-for-frontend en Python importaria o replicaria en otro stack.
"""
from __future__ import annotations

import requests

from consumer.auth import HOST, obtener_headers_autenticacion
from src.config import NOMBRE_ENDPOINT


def invocar_endpoint(mensajes: list[dict], timeout: int = 120) -> dict:
    """
    Envia `mensajes` (formato ChatAgent: [{"role": ..., "content": ...}, ...])
    al endpoint y devuelve el JSON de respuesta. Levanta si el status code no
    es 200 (incluye el body de error, util para diagnosticar un 403 por
    permisos insuficientes).
    """
    r = requests.post(
        f"https://{HOST}/serving-endpoints/{NOMBRE_ENDPOINT}/invocations",
        headers=obtener_headers_autenticacion(),
        json={"messages": mensajes},
        timeout=timeout,
    )
    if r.status_code != 200:
        raise RuntimeError(f"El endpoint devolvio {r.status_code}: {r.text}")
    return r.json()
