"""Change-detection role: poll SharePoint, diff eTags, emit ``queue:sync``.

Entry points for the ``worker`` role and the ``sync-detector`` shim: construct a
:class:`~se_engine.sync.detector.poller.Poller` with a redis client, an
``async_sessionmaker``, an :class:`~se_engine.sync.detector.sp_client.SPClient`
(in-process ``se_engine.sharepoint`` adapter), and an ``se_engine.audit``
``AuditWriter``."""

from __future__ import annotations

from se_engine.sync.detector.config import Settings
from se_engine.sync.detector.poller import Poller, PollReport, RegistryRow
from se_engine.sync.detector.sp_client import FileMetadata, SPClient

__all__ = ["Settings", "Poller", "PollReport", "RegistryRow", "SPClient", "FileMetadata"]
