"""VECTOR_BACKEND selects the built-in pgvector store or one an extension registered."""

from __future__ import annotations

import pytest

from app.adapters.vector.pgvector import PgVectorPort
from app.kernel.commons.errors import KernelError
from app.kernel.ports.vector.interface import VectorPort, VectorQueryResult
from app.settings.settings import Settings
from app.wiring.vector_backends import (
    create_vector_backend,
    register_vector_backend,
    registered_vector_backends,
    unregister_vector_backend,
)


class _StubVectorPort(VectorPort):
    async def ensure_collection(self, collection, dimension, metric_type, metadata_schema=None, **kwargs):
        return None

    async def query(self, collection, vector, top_k=10, filter=None, **kwargs):
        return VectorQueryResult(ids=[], scores=[])

    async def insert(self, collection, vectors, ids, metadata=None, **kwargs):
        return None

    async def delete(self, collection, ids, **kwargs):
        return None


@pytest.fixture
def stub_backend():
    register_vector_backend("Stub", _StubVectorPort)
    yield "stub"
    unregister_vector_backend("stub")


def test_pgvector_is_built_in_and_the_default() -> None:
    assert Settings(_env_file=None).vector_backend == "pgvector"
    assert isinstance(create_vector_backend("pgvector"), PgVectorPort)
    assert registered_vector_backends() == ("pgvector",)


def test_an_extension_backend_is_selected_by_name(stub_backend: str) -> None:
    assert isinstance(create_vector_backend(f" {stub_backend.upper()} "), _StubVectorPort)
    assert registered_vector_backends() == ("pgvector", stub_backend)


def test_a_backend_nothing_registered_is_refused_not_replaced() -> None:
    # Milvus is provided by SOIT Enterprise; Community alone has no such store,
    # and answering from pgvector would search a store that holds none of the
    # vectors.
    with pytest.raises(KernelError) as caught:
        create_vector_backend("milvus")

    assert caught.value.code == "VECTOR_BACKEND_UNAVAILABLE"
    assert caught.value.details["available"] == ["pgvector"]


def test_the_built_in_store_cannot_be_replaced() -> None:
    with pytest.raises(ValueError):
        register_vector_backend("pgvector", _StubVectorPort)


def test_settings_accept_an_extension_backend_name() -> None:
    assert Settings(_env_file=None, vector_backend=" Milvus ").vector_backend == "milvus"
    with pytest.raises(ValueError):
        Settings(_env_file=None, vector_backend=" ")
