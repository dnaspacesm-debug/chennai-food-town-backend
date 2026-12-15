from copy import deepcopy
from typing import Any, Optional
from unittest.mock import patch

from bson import ObjectId
from fastapi.testclient import TestClient
import pytest

from app.database.connection import get_database
from app.main import app


class FakeInsertOneResult:
    def __init__(self, inserted_id: ObjectId) -> None:
        self.inserted_id = inserted_id


class FakeDeleteResult:
    def __init__(self, deleted_count: int) -> None:
        self.deleted_count = deleted_count


class FakeUpdateResult:
    def __init__(self, matched_count: int, modified_count: int) -> None:
        self.matched_count = matched_count
        self.modified_count = modified_count


class FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key_or_list: Any, direction: int = 1) -> "FakeCursor":
        if isinstance(key_or_list, str):
            specs = [(key_or_list, direction)]
        else:
            specs = list(key_or_list)

        docs = list(self._docs)
        for field, order in reversed(specs):
            reverse = order < 0
            docs.sort(
                key=lambda d: (d.get(field) is None, d.get(field) or ""),
                reverse=reverse,
            )
        self._docs = docs
        return self

    def __iter__(self):
        return iter(self._docs)


import re


def _matches_query(doc: dict[str, Any], query: Optional[dict[str, Any]]) -> bool:
    if not query:
        return True
    for key, expected in query.items():
        actual = doc.get(key)
        if isinstance(expected, dict):
            for op, val in expected.items():
                if op == "$lt":
                    if actual is None or not (actual < val):
                        return False
                elif op == "$gte":
                    if actual is None or not (actual >= val):
                        return False
                elif op == "$lte":
                    if actual is None or not (actual <= val):
                        return False
                elif op == "$regex":
                    if actual is None or re.search(val, str(actual)) is None:
                        return False
                elif op == "$in":
                    if actual not in val:
                        return False
                elif op == "$nin":
                    if actual in val:
                        return False
                else:
                    return False
        else:
            if actual != expected:
                return False
    return True


class FakeCollection:
    def __init__(self) -> None:
        self._docs: list[dict[str, Any]] = []
        self.indexes: list[Any] = []
        self._index_info: dict[str, dict[str, Any]] = {
            "_id_": {"v": 2, "key": [("_id", 1)]}
        }

    def index_information(self) -> dict[str, dict[str, Any]]:
        return dict(self._index_info)

    def create_index(self, keys: Any, unique: bool = False) -> str:
        self.indexes.append((keys, unique))
        name = "_".join(f"{k}_{d}" for k, d in keys)
        self._index_info[name] = {"v": 2, "key": list(keys), "unique": unique}
        return name

    def find(self, query: Optional[dict[str, Any]] = None) -> FakeCursor:
        matched = [deepcopy(d) for d in self._docs if _matches_query(d, query)]
        return FakeCursor(matched)

    def find_one(self, query: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        for doc in self._docs:
            if _matches_query(doc, query):
                return deepcopy(doc)
        return None

    def count_documents(self, query: Optional[dict[str, Any]] = None) -> int:
        return sum(1 for doc in self._docs if _matches_query(doc, query))

    def insert_one(self, doc: dict[str, Any]) -> FakeInsertOneResult:
        stored = deepcopy(doc)
        if "_id" not in stored or stored["_id"] is None:
            stored["_id"] = ObjectId()
        self._docs.append(stored)
        return FakeInsertOneResult(stored["_id"])

    def update_one(self, query: dict[str, Any], update: dict[str, Any]) -> FakeUpdateResult:
        for idx, doc in enumerate(self._docs):
            if _matches_query(doc, query):
                if "$set" in update:
                    for key, val in update["$set"].items():
                        self._docs[idx][key] = deepcopy(val)
                return FakeUpdateResult(1, 1)
        return FakeUpdateResult(0, 0)

    def delete_one(self, query: dict[str, Any]) -> FakeDeleteResult:
        for idx, doc in enumerate(self._docs):
            if _matches_query(doc, query):
                self._docs.pop(idx)
                return FakeDeleteResult(1)
        return FakeDeleteResult(0)

    def delete_many(self, query: Optional[dict[str, Any]] = None) -> FakeDeleteResult:
        before = len(self._docs)
        self._docs = [doc for doc in self._docs if not _matches_query(doc, query)]
        return FakeDeleteResult(before - len(self._docs))


class FakeDatabase:
    def __init__(self) -> None:
        self._collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self._collections:
            self._collections[name] = FakeCollection()
        return self._collections[name]


@pytest.fixture()
def fake_db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture()
def api_client(fake_db: FakeDatabase):
    app.dependency_overrides[get_database] = lambda: fake_db
    with patch("app.main.connect_to_mongo"), patch("app.main.close_mongo_connection"):
        with TestClient(app) as client:
            login_resp = client.post(
                "/api/auth/login",
                json={"email": "owner@chennaifoodtown.com", "password": "Owner@123"},
            )
            if login_resp.status_code == 200:
                token = login_resp.json()["token"]
                client.headers.update({"Authorization": f"Bearer {token}"})
            yield client
    app.dependency_overrides.clear()

