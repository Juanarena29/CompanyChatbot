"""
Tests unitarios de consumer/auth.py. No requieren conexion a Databricks: se
mockea oauth_service_principal para no necesitar credenciales reales, mismo
criterio que Tests/test_sql_guard.py evita tocar Databricks real.
Correr con: pytest Tests/test_consumer_auth.py
"""
from __future__ import annotations

import importlib
from unittest.mock import patch

import pytest


def _recargar_consumer_auth():
    import consumer.auth
    importlib.reload(consumer.auth)
    return consumer.auth


def test_obtiene_headers_via_oauth_m2m(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "dummy-host.cloud.databricks.com")
    monkeypatch.setenv("DATABRICKS_CONSUMER_CLIENT_ID", "dummy-client-id")
    monkeypatch.setenv("DATABRICKS_CONSUMER_CLIENT_SECRET", "dummy-client-secret")
    auth = _recargar_consumer_auth()

    # Se mockea tambien Config: construir un Config real con auth_type
    # "oauth-m2m" dispara validacion de credenciales contra el host (aunque
    # sea un host ficticio), lo que cuelga el test esperando una respuesta de
    # red que nunca llega. El test no necesita un Config real, solo verificar
    # con que argumentos se construyo.
    with patch("consumer.auth.Config") as mock_config_cls, \
         patch("consumer.auth.oauth_service_principal") as mock_oauth:
        mock_oauth.return_value = lambda: {"Authorization": "Bearer dummy-token"}

        headers = auth.obtener_headers_autenticacion()

        assert headers == {"Authorization": "Bearer dummy-token"}
        mock_config_cls.assert_called_once_with(
            host="https://dummy-host.cloud.databricks.com",
            client_id="dummy-client-id",
            client_secret="dummy-client-secret",
            auth_type="oauth-m2m",
        )
        mock_oauth.assert_called_once_with(mock_config_cls.return_value)


def test_falla_rapido_si_faltan_env_vars(monkeypatch):
    monkeypatch.delenv("DATABRICKS_CONSUMER_CLIENT_ID", raising=False)
    monkeypatch.delenv("DATABRICKS_CONSUMER_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("DATABRICKS_HOST", "dummy-host.cloud.databricks.com")

    with pytest.raises(KeyError, match="DATABRICKS_CONSUMER_CLIENT_ID"):
        _recargar_consumer_auth()
