"""
Test de humo del Databricks Model Serving endpoint desplegado en el paso 5
(ops/deploy_endpoint.py). A diferencia de Tests/test_agent_memoria.py (que
invoca el agente in-process, con el checkpointer en RAM), este test pega por
HTTP al endpoint real ya servido — confirma que el modelo registrado en
Unity Catalog responde con datos reales una vez desplegado.

Autentica con la identidad de CONSUMO (consumer/auth.py, service principal
sp-text2sql-client — ver ops/aprovisionar_service_principal_cliente.py), no
con el perfil admin: este test prueba, contra Databricks real, que una
identidad separada del admin y sin ningun grant de datos puede invocar el
endpoint exclusivamente por tener CAN_QUERY sobre el (paso 6 del roadmap).

Requiere que el endpoint ya este desplegado (python -m ops.deploy_endpoint),
que sp-text2sql-client ya este aprovisionada (python -m
ops.aprovisionar_service_principal_cliente) y que DATABRICKS_CONSUMER_CLIENT_ID/
SECRET esten en el .env local.

Correr manualmente con: python Tests/test_endpoint_serving.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from consumer.invoke import invocar_endpoint


@pytest.mark.manual
def test_endpoint_responde_con_datos_reales():
    pregunta = "Cuantas ventas de internet hubo en 2013?"
    respuesta = invocar_endpoint([{"role": "user", "content": pregunta}])

    mensajes = respuesta.get("messages", [])
    assert mensajes, f"El endpoint no devolvio mensajes: {respuesta}"

    texto = mensajes[-1]["content"]
    print(f"Pregunta: {pregunta}\nRespuesta: {texto}")

    assert texto.strip(), "El endpoint devolvio una respuesta vacia."
    assert "52" in texto or "52.801" in texto or "52801" in texto, (
        "La respuesta no menciona el numero esperado de ventas de internet "
        f"en 2013 (52.801). Respuesta completa: {texto}"
    )


if __name__ == "__main__":
    test_endpoint_responde_con_datos_reales()
    print("\nOK: el endpoint respondio con datos reales.")
