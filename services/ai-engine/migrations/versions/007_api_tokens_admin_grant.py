"""Grant app_admin mint/list/revoke on app.api_tokens (P6 → admin token mgmt).

Migration 006 created ``app.api_tokens`` and gave the read-only ``app_mcp``
gateway role SELECT (bearer resolution). Token ISSUANCE, listing and revocation
are the ``admin`` portal's job (``app_admin`` — identity is app_admin's remit).
This migration makes that capability explicit and self-contained: ``app_admin``
gets SELECT (list screen), INSERT (mint) and DELETE (revoke) on the table plus
USAGE/SELECT on its id sequence (so the INSERT's ``BIGSERIAL`` default resolves).

Deliberately does NOT touch ``app_mcp`` or ``app_ro``: the gateway still only
SELECTs to resolve a bearer, and ``app_ro`` stays a pure read role — this migration
only widens ``app_admin``, never the exposed read roles. ``app_admin`` is NOT
granted UPDATE: the admin surface mints/revokes but never edits a token in place.

Idempotent: ``GRANT`` is re-appliable, so this is a safe no-op on a stack where
006 already granted app_admin (006 grants SELECT/INSERT/UPDATE/DELETE) and a real
grant otherwise. ``app_admin`` is created by 002 (a prior revision), so it always
exists by the time this runs. Runs on the alembic connection (``app_owner``, owner
of the ``app`` schema).

Revision ID: 007_api_tokens_admin_grant
Revises: 006_api_tokens
Create Date: 2026-07-01
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "007_api_tokens_admin_grant"
down_revision: Union[str, None] = "006_api_tokens"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Mint (INSERT) + list (SELECT) + revoke (DELETE); no UPDATE (never edited).
    op.execute("GRANT SELECT, INSERT, DELETE ON app.api_tokens TO app_admin")
    # The BIGSERIAL id default needs USAGE+SELECT on the backing sequence.
    op.execute("GRANT USAGE, SELECT ON SEQUENCE app.api_tokens_id_seq TO app_admin")


def downgrade() -> None:
    # No-op on purpose. Migration 006 also grants app_admin these privileges
    # (SELECT/INSERT/UPDATE/DELETE + the sequence), so the correct pre-007 state
    # STILL has them. Revoking here would clobber 006's grant and leave app_admin
    # unable to manage tokens at the 006 baseline. 007 only re-affirms 006's grant.
    pass
