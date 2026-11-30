"""Audit writers for audit.events.

Public API:
- ``AuditWriter`` / ``PgAuditWriter`` / ``NullAuditWriter`` — the async breadcrumb
  family (reads / denials / errors; fire-and-forget on a separate engine).
- ``write_audit_event`` — the **same-transaction** writer for DB mutations (R3):
  INSERTs on the caller's live session, commits with the mutation.
"""

from se_engine.audit.writers import (
    AuditWriter,
    NullAuditWriter,
    PgAuditWriter,
    write_audit_event,
)

__all__ = ["AuditWriter", "PgAuditWriter", "NullAuditWriter", "write_audit_event"]
