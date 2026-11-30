"""Ingest role: consume ``queue:sync``, parse workbooks, upsert ``data.*``.

Entry points for the ``worker`` role and the ``sync-ingester`` shim. The runtime
``data.<internal_name>`` DDL used by :class:`~se_engine.sync.ingester.pipeline.Pipeline`
lives in :mod:`se_engine.sync.schema_writer` (``SchemaWriter``).

Importing this package pulls ``openpyxl`` (via the parser); roles that do not
ingest should import the detector/writeback subpackages instead."""

from __future__ import annotations

from se_engine.sync.ingester.config import Settings
from se_engine.sync.ingester.consumer import Consumer
from se_engine.sync.ingester.pipeline import Pipeline
from se_engine.sync.ingester.sp_client import SPClient

__all__ = ["Settings", "Consumer", "Pipeline", "SPClient"]
