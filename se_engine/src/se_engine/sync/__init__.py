"""se_engine.sync — change-detection, ingest, and writeback logic.

Folded in P2 from the former ``sync-detector`` / ``sync-ingester`` /
``sync-writeback`` HTTP services so the single ``worker`` process can run them
in-process (the ``se_engine.worker`` entrypoint that wires them behind the
detector cron + ``queue:sync`` / ``queue:writeback`` consumers is a later P2
step). Each role's logic lives in a subpackage:

- ``se_engine.sync.detector``  — poll SharePoint (via ``se_engine.sharepoint``),
  diff eTag against ``table_registry.last_seen_etag``, XADD ``queue:sync``.
- ``se_engine.sync.ingester``  — consume ``queue:sync``, pull the workbook
  (``se_engine.sharepoint``), validate against ``table_registry``, upsert
  ``data.<internal_name>`` keyed on ``pk_column`` (``_row_hash`` change key
  computed byte-identically to ``se_engine.secure_query`` — see below).
- ``se_engine.sync.writeback`` — consume ``queue:writeback``, re-check actor
  permission (``se_engine.authz``), push through ``se_engine.sharepoint``.

Runtime ``data.<internal_name>`` DDL lives in ``se_engine.sync.schema_writer``.

``_row_hash`` parity: ``se_engine.sync.ingester.differ.row_hash`` and
``se_engine.secure_query.writers.compute_row_hash`` must stay byte-identical so
an ``ai-engine`` insert produces the same hash the next ingest would compute
(no spurious "changed" classification). The two are independent implementations
kept in lock-step on purpose.

Submodules are imported explicitly (``import se_engine.sync.ingester`` etc.), not
eagerly re-exported here, so a role that only needs one of them does not pull the
others' third-party dependencies (e.g. ``openpyxl``, used only by the ingester
parser)."""

from __future__ import annotations
