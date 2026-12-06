import os
import uuid

import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError

# Le module app.py crée une application réelle à l'import (pour gunicorn) :
# on désactive son test de connectivité pour que les tests restent rapides.
os.environ["STARTUP_CHECK"] = "0"


@pytest.fixture(scope="session")
def mongo_client():
    """Client MongoDB partagé. Si MongoDB est injoignable, les tests qui en ont besoin sont ignorés."""
    uri = os.getenv("MONGO_URI", "mongodb://mongodb:27017/logops")
    client = MongoClient(uri, serverSelectionTimeoutMS=1500)
    try:
        client.admin.command("ping")
    except PyMongoError:
        client.close()
        pytest.skip("MongoDB injoignable : test ignoré")
    yield client
    client.close()


@pytest.fixture
def db(mongo_client):
    """Base temporaire (jamais la base `logops`), supprimée après chaque test."""
    import uploads_store

    database = mongo_client[f"logops_test_{uuid.uuid4().hex[:8]}"]
    uploads_store.ensure_indexes(database)
    yield database
    mongo_client.drop_database(database.name)
