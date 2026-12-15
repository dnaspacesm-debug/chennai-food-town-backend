import logging
from typing import Optional

import certifi
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import ConfigurationError, PyMongoError, ServerSelectionTimeoutError

from ..config.settings import settings

logger = logging.getLogger(__name__)

_client: Optional[MongoClient] = None


class DatabaseConnectionError(RuntimeError):
    """Raised when the application cannot connect to or verify MongoDB."""


def _translate_pymongo_error(exc: PyMongoError) -> str:
    """Return a safe, user-facing error message without exposing credentials."""
    if isinstance(exc, ServerSelectionTimeoutError):
        return (
            "Timed out connecting to MongoDB server. "
            "Ensure MongoDB Community Server is running and accessible."
        )
    if isinstance(exc, ConfigurationError):
        return (
            "Invalid MongoDB configuration. "
            "Check MONGODB_URL and DATABASE_NAME in backend/.env."
        )
    return (
        f"MongoDB connection failed ({type(exc).__name__}). "
        "Verify the MongoDB service is running and configuration is valid."
    )


def connect_to_mongo() -> MongoClient:
    """Initialize the PyMongo MongoClient and verify connectivity via ping."""
    global _client

    if _client is not None:
        ping_mongo()
        return _client

    timeout_ms = settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS
    client: Optional[MongoClient] = None

    try:
        client_kwargs: dict = {
            "serverSelectionTimeoutMS": timeout_ms,
            "connectTimeoutMS": timeout_ms,
            "maxPoolSize": 20,
            "minPoolSize": 2,
        }
        if settings.MONGODB_URL.startswith("mongodb+srv://"):
            client_kwargs["tlsCAFile"] = certifi.where()
        client = MongoClient(settings.MONGODB_URL, **client_kwargs)
        client.admin.command("ping")
    except PyMongoError as exc:
        if client is not None:
            client.close()
        _client = None
        message = _translate_pymongo_error(exc)
        logger.error(message)
        raise DatabaseConnectionError(message) from exc

    _client = client
    logger.info("Connected to MongoDB database '%s'.", settings.DATABASE_NAME)
    return _client


def ping_mongo() -> bool:
    """Verify active MongoDB connectivity using the admin ping command."""
    if _client is None:
        connect_to_mongo()
        return True

    try:
        _client.admin.command("ping")
        return True
    except PyMongoError as exc:
        message = _translate_pymongo_error(exc)
        logger.error(message)
        raise DatabaseConnectionError(message) from exc


def get_client() -> MongoClient:
    """Return the active PyMongo MongoClient, initializing it if needed."""
    if _client is None:
        return connect_to_mongo()
    return _client


def get_database() -> Database:
    """Return the configured MongoDB Database instance."""
    client = get_client()
    return client[settings.DATABASE_NAME]


def close_mongo_connection() -> None:
    """Cleanly close the PyMongo MongoClient if it is open."""
    global _client

    if _client is not None:
        _client.close()
        _client = None
        logger.info("MongoDB connection closed.")

