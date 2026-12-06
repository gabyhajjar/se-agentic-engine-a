"""Tests for read operations (moved from sharepoint-gateway)."""

from __future__ import annotations

import re

import httpx
import pytest
import respx

from se_engine.sharepoint.reads import ReadOps


def _token(mock: respx.MockRouter) -> None:
    mock.post(re.compile(r"https://login\.test/.*")).mock(
        return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    )


def _root_resolve(mock: respx.MockRouter) -> None:
    mock.get(
        re.compile(r"https://graph\.test/v1\.0/sites/site-1/drive/root:.*")
    ).mock(return_value=httpx.Response(200, json={"id": "ROOT-ID", "name": "Data"}))


@pytest.mark.asyncio
async def test_list_files_filters_xlsx(reads: ReadOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _root_resolve(mock)
        mock.get(
            re.compile(r"https://graph\.test/v1\.0/sites/site-1/drive/items/ROOT-ID/children")
        ).mock(return_value=httpx.Response(200, json={
            "value": [
                {
                    "id": "F1", "name": "Projects.xlsx", "size": 100,
                    "eTag": "\"e1,1\"", "lastModifiedDateTime": "2026-01-01T00:00:00Z",
                    "parentReference": {"path": "/drives/abc/root:/Shared Documents/Data"},
                },
                {
                    "id": "F2", "name": "readme.txt",
                    "parentReference": {"path": "/drives/abc/root:/Shared Documents/Data"},
                },
                {"id": "F3", "name": "Sub", "folder": {"childCount": 1},
                 "parentReference": {"path": "/drives/abc/root:/Shared Documents/Data"}},
            ]
        }))
        mock.get(
            re.compile(r"https://graph\.test/v1\.0/sites/site-1/drive/items/F3/children")
        ).mock(return_value=httpx.Response(200, json={
            "value": [
                {
                    "id": "F4", "name": "Nested.xlsx", "size": 200,
                    "parentReference": {"path": "/drives/abc/root:/Shared Documents/Data/Sub"},
                },
            ]
        }))

        files = await reads.list_files()
    names = sorted(f.name for f in files)
    assert names == ["Nested.xlsx", "Projects.xlsx"]
    nested = next(f for f in files if f.name == "Nested.xlsx")
    assert nested.path.endswith("/Sub/Nested.xlsx")


@pytest.mark.asyncio
async def test_list_files_handles_pagination(reads: ReadOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _root_resolve(mock)
        mock.get(
            re.compile(r"https://graph\.test/v1\.0/sites/site-1/drive/items/ROOT-ID/children$")
        ).mock(return_value=httpx.Response(200, json={
            "value": [{"id": "A", "name": "A.xlsx",
                       "parentReference": {"path": "/drives/x/root:/Data"}}],
            "@odata.nextLink": "https://graph.test/v1.0/sites/site-1/drive/items/ROOT-ID/children?$skiptoken=2",
        }))
        mock.get(
            "https://graph.test/v1.0/sites/site-1/drive/items/ROOT-ID/children?$skiptoken=2"
        ).mock(return_value=httpx.Response(200, json={
            "value": [{"id": "B", "name": "B.xlsx",
                       "parentReference": {"path": "/drives/x/root:/Data"}}],
        }))

        files = await reads.list_files()
    assert sorted(f.id for f in files) == ["A", "B"]


@pytest.mark.asyncio
async def test_get_metadata(reads: ReadOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        mock.get(
            re.compile(r"https://graph\.test/v1\.0/sites/site-1/drive/items/F9$")
        ).mock(return_value=httpx.Response(200, json={
            "id": "F9", "name": "X.xlsx", "size": 1234,
            "eTag": "\"e9,3\"", "lastModifiedDateTime": "2026-02-01T00:00:00Z",
            "parentReference": {"path": "/drives/x/root:/Shared Documents/Data"},
        }))
        info = await reads.get_metadata("F9")
    assert info.id == "F9"
    assert info.size == 1234
    assert info.path.endswith("/X.xlsx")


@pytest.mark.asyncio
async def test_stream_content_follows_302_redirect(reads: ReadOps) -> None:
    """Graph answers GET /drive/items/{id}/content with a 302 whose Location is a
    short-lived pre-authed download URL. The GraphClient is built with
    follow_redirects=True (client.py), so stream_content must transparently follow
    the redirect and yield the exact bytes returned by the followed request."""
    workbook_bytes = b"PK\x03\x04 fake-xlsx-payload \x00\x01\x02\xff"
    download_url = "https://download.test/preauthed/blob?token=abc123"
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        content = mock.get(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F7/content$"
            )
        ).mock(return_value=httpx.Response(302, headers={"Location": download_url}))
        download = mock.get(download_url).mock(
            return_value=httpx.Response(200, content=workbook_bytes)
        )

        chunks = [chunk async for chunk in reads.stream_content("F7")]

    # Bytes only arrive if the 302 was followed to the pre-authed URL.
    assert b"".join(chunks) == workbook_bytes
    assert content.called  # Graph /content endpoint returned the 302
    assert download.called  # redirect was followed to the pre-authed download URL
