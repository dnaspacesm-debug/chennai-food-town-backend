import json
from unittest.mock import MagicMock, patch

import pytest
from pymongo.errors import ConfigurationError, ServerSelectionTimeoutError

from app.config.settings import Settings, settings
from app.database import connection
from app.database.connection import (
    DatabaseConnectionError,
    close_mongo_connection,
    connect_to_mongo,
    get_database,
    ping_mongo,
)
from app.main import app, database_health_check, health_check, home


def test_settings_loaded_from_env() -> None:
    assert isinstance(settings, Settings)
    assert settings.MONGODB_URL == "mongodb://localhost:27017/"
    assert settings.DATABASE_NAME == "property_management_db"
    assert settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS >= 100


def test_app_routes_and_lifespan_registered() -> None:
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/" in paths
    assert "/health" in paths
    assert "/health/db" in paths
    openapi_paths = set(app.openapi()["paths"].keys())
    assert "/api/v1/upload/excel" in openapi_paths
    assert "/api/v1/shops" in openapi_paths
    assert "/api/v1/bills/generate" in openapi_paths
    assert app.router.lifespan_context is not None


def test_home_and_health_endpoints() -> None:
    resp = home()
    assert resp.status_code == 307
    assert resp.headers["location"] == "/app/"
    assert health_check() == {
        "status": "healthy",
        "application": "Property Management System",
    }


def test_connect_get_database_and_close() -> None:
    mock_mongo_client = MagicMock()
    mock_mongo_client.admin.command.return_value = {"ok": 1.0}
    connection._client = None

    with patch("app.database.connection.MongoClient", return_value=mock_mongo_client) as mock_cls:
        client = connect_to_mongo()
        assert client is mock_mongo_client
        mock_cls.assert_called_once_with(
            settings.MONGODB_URL,
            serverSelectionTimeoutMS=settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS,
            connectTimeoutMS=settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS,
            maxPoolSize=20,
            minPoolSize=2,
        )
        mock_mongo_client.admin.command.assert_called_once_with("ping")

        db = get_database()
        assert db == mock_mongo_client["property_management_db"]
        assert ping_mongo() is True

        close_mongo_connection()
        mock_mongo_client.close.assert_called_once()
        assert connection._client is None


def test_connect_failure_raises_clean_error() -> None:
    mock_mongo_client = MagicMock()
    mock_mongo_client.admin.command.side_effect = ServerSelectionTimeoutError("timeout")
    connection._client = None

    with patch("app.database.connection.MongoClient", return_value=mock_mongo_client):
        with pytest.raises(DatabaseConnectionError) as exc_info:
            connect_to_mongo()

    assert "Timed out connecting to MongoDB server" in str(exc_info.value)
    mock_mongo_client.close.assert_called_once()
    assert connection._client is None


def test_configuration_error_does_not_leak_url() -> None:
    mock_mongo_client = MagicMock()
    mock_mongo_client.admin.command.side_effect = ConfigurationError("bad uri secret")
    connection._client = None

    with patch("app.database.connection.MongoClient", return_value=mock_mongo_client):
        with pytest.raises(DatabaseConnectionError) as exc_info:
            connect_to_mongo()

    assert "Invalid MongoDB configuration" in str(exc_info.value)
    assert "secret" not in str(exc_info.value)


def test_db_health_endpoint_when_connected() -> None:
    mock_mongo_client = MagicMock()
    mock_mongo_client.admin.command.return_value = {"ok": 1.0}
    connection._client = None

    with patch("app.database.connection.MongoClient", return_value=mock_mongo_client):
        result = database_health_check()

    assert result == {
        "status": "healthy",
        "database": "property_management_db",
        "connected": True,
    }
    close_mongo_connection()


def test_db_health_endpoint_when_disconnected() -> None:
    mock_mongo_client = MagicMock()
    mock_mongo_client.admin.command.side_effect = ServerSelectionTimeoutError("timeout")
    connection._client = None

    with patch("app.database.connection.MongoClient", return_value=mock_mongo_client):
        response = database_health_check()

    assert response.status_code == 503
    data = json.loads(response.body.decode("utf-8"))
    assert data["status"] == "unhealthy"
    assert data["database"] == "property_management_db"
    assert data["connected"] is False
    assert "Timed out connecting to MongoDB server" in data["detail"]
