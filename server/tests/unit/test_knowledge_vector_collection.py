"""Tests for Knowledge vector collection creation."""

import pytest

from app.kernel.contracts.context import RequestContext
from app.kernel.ports.llm.interface import LLMPort
from app.kernel.ports.vector.interface import VectorPort, VectorQueryResult
from app.modules.knowledge.domain.models import KnowledgeIndex
from app.modules.knowledge.runtime.embedding import EmbeddingService
from app.modules.knowledge.runtime.index_builder import IndexBuilder


class FakeVectorPort(VectorPort):
    def __init__(self) -> None:
        self.collections: dict[str, dict[str, object]] = {}
        self.created_collections: list[str] = []
        self.ensure_attempts: list[str] = []

    async def ensure_collection(
        self,
        collection: str,
        dimension: int,
        metric_type: str,
        metadata_schema: dict[str, object] | None = None,
        *,
        index_ref: str | None = None,
        run_id: str | None = None,
    ) -> None:
        self.ensure_attempts.append(collection)
        if collection in self.collections:
            return
        self.collections[collection] = {
            "dimension": dimension,
            "metric_type": metric_type,
            "metadata_schema": metadata_schema or {},
            "index_ref": index_ref,
            "run_id": run_id,
        }
        self.created_collections.append(collection)

    async def query(self, collection, vector, top_k=10, filter=None, **kwargs):
        return VectorQueryResult(ids=[], scores=[])

    async def insert(self, collection, vectors, ids, metadata=None, **kwargs):
        return None

    async def delete(self, collection, ids, **kwargs):
        return None


class FakeLLMPort(LLMPort):
    async def chat(self, messages, model, temperature=None, max_tokens=None, **kwargs):
        raise NotImplementedError

    async def embed(self, texts, model, **kwargs):
        raise NotImplementedError

    async def rerank(self, query, documents, model, top_n=None, **kwargs):
        raise NotImplementedError


@pytest.mark.asyncio
async def test_index_builder_creates_vector_collection_idempotently(async_db):
    from app.modules.knowledge.domain import models as _knowledge_models  # noqa: F401

    ctx = RequestContext(
        tenant_id="test_tenant",
        workspace_id="test_workspace",
        user_id="test_user",
        tenant_role="Owner",
        workspace_role="Owner",
    )
    fake_vector = FakeVectorPort()
    builder = IndexBuilder(
        db=async_db,
        ctx=ctx,
        vector_port=fake_vector,
        embedding_service=EmbeddingService(FakeLLMPort()),
    )
    index = KnowledgeIndex(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        knowledge_id="knowledge-1",
        name="primary",
        is_primary=True,
        provider="memory",
        collection_name=None,
        embedding_model_ref="model:test:embedding",
        dimension=3,
        metric_type="cosine",
    )
    async_db.add(index)
    await async_db.commit()
    await async_db.refresh(index)

    await builder.create_collection(index)
    await builder.create_collection(index)

    expected_collection = index.collection_name or f"idx_{index.id}"
    assert index.status == "building"
    assert fake_vector.created_collections == [expected_collection]
    assert fake_vector.ensure_attempts == [expected_collection, expected_collection]
    assert fake_vector.collections[expected_collection]["metadata_schema"] == {
        "knowledge_id": "string",
        "document_id": "string",
        "chunk_id": "string",
    }

