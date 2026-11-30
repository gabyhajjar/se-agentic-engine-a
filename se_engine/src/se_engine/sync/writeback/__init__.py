"""Writeback role: consume ``queue:writeback``, re-check authz, push to SharePoint.

Entry points for the ``worker`` role and the ``sync-writeback`` shim: a
:class:`~se_engine.sync.writeback.processor.Processor` (re-checks actor
permission via ``se_engine.authz`` before dispatching through
``se_engine.sharepoint``), a :class:`~se_engine.sync.writeback.consumer.Consumer`,
and the ZSET-backed :class:`~se_engine.sync.writeback.delayed.DelayedQueue`."""

from __future__ import annotations

from se_engine.sync.writeback.config import Settings
from se_engine.sync.writeback.consumer import Consumer
from se_engine.sync.writeback.delayed import DelayedQueue
from se_engine.sync.writeback.processor import Processor, TableInfo, WritebackEvent

__all__ = ["Settings", "Consumer", "DelayedQueue", "Processor", "TableInfo", "WritebackEvent"]
