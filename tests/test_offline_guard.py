"""Tests for the offline guards in conftest."""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.offline
async def test_offline_guard_async_httpx_blocked(request: pytest.FixtureRequest):
    calls = request.getfixturevalue("_block_http_for_offline")

    async with httpx.AsyncClient() as client:
        with pytest.raises(RuntimeError):
            await client.get("https://api.bcb.gov.br/")

    assert calls == ["https://api.bcb.gov.br/"]
    calls.clear()
