"""Vector store backends an extension can provide.

Community builds in one vector store, ``pgvector``, which keeps collections
as tables in PostgreSQL. An extension package adds another by registering a
factory under a backend name when it mounts; ``VECTOR_BACKEND`` then selects
it. SOIT Enterprise registers ``milvus`` this way.
"""

from __future__ import annotations

from collections.abc import Callable

from app.kernel.commons.errors import KernelError
from app.kernel.ports.vector.interface import VectorPort

BUILTIN_VECTOR_BACKEND = "pgvector"

VectorBackendFactory = Callable[[], VectorPort]

_factories: dict[str, VectorBackendFactory] = {}


def register_vector_backend(name: str, factory: VectorBackendFactory) -> None:
    """Make ``factory`` the vector store for ``VECTOR_BACKEND=name``."""
    key = name.strip().lower()
    if not key:
        raise ValueError("A vector backend needs a name")
    if key == BUILTIN_VECTOR_BACKEND:
        raise ValueError(f"'{BUILTIN_VECTOR_BACKEND}' is built in and cannot be replaced")
    _factories[key] = factory


def unregister_vector_backend(name: str) -> None:
    _factories.pop(name.strip().lower(), None)


def registered_vector_backends() -> tuple[str, ...]:
    return (BUILTIN_VECTOR_BACKEND, *sorted(_factories))


def create_vector_backend(name: str) -> VectorPort:
    """The vector store ``VECTOR_BACKEND`` names.

    A name no installed extension registered is refused rather than replaced
    by the built-in store: knowledge indexed in one store cannot be searched
    in another, so falling back would answer every query with nothing.
    """
    key = (name or "").strip().lower()
    if key == BUILTIN_VECTOR_BACKEND:
        from app.adapters.vector.pgvector import PgVectorPort

        return PgVectorPort()
    factory = _factories.get(key)
    if factory is None:
        raise KernelError(
            "VECTOR_BACKEND_UNAVAILABLE",
            f"VECTOR_BACKEND '{key}' is not provided by any installed extension; "
            f"available: {', '.join(registered_vector_backends())}",
            {"vector_backend": key, "available": list(registered_vector_backends())},
        )
    return factory()
