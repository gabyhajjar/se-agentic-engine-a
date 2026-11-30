"""secure_query: validated JSON → safe parameterized SQL.

The LLM produces JSON conforming to the schemas in `schemas`. This package
translates that JSON to SQLAlchemy Core statements with bound parameters, after
checking every identifier against the live `app.table_registry`.

See architecture/05-secure-query.md for the design contract.
"""

from .builders import build_aggregate, build_select
from .errors import CoercionError, IdentifierError, InputError, PermissionDenied
from .registry import RegistryEntry, TableColumnSpec, TableRegistry
from .schemas import (
    AggregateInput,
    Filter,
    Metric,
    QueryTableInput,
    SortSpec,
)
from .writers import (
    build_delete,
    build_insert,
    build_update,
    next_surrogate_pk,
    validate_row,
)

__all__ = [
    "AggregateInput",
    "CoercionError",
    "Filter",
    "IdentifierError",
    "InputError",
    "Metric",
    "PermissionDenied",
    "QueryTableInput",
    "RegistryEntry",
    "SortSpec",
    "TableColumnSpec",
    "TableRegistry",
    "build_aggregate",
    "build_delete",
    "build_insert",
    "build_select",
    "build_update",
    "next_surrogate_pk",
    "validate_row",
]
