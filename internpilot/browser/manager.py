"""Async browser lifecycle: one Chromium process, one isolated context per application.

Launching Chromium costs ~0.5 s and ~150 MB, so workers share a single browser and each application gets
a fresh `BrowserContext` (separate cookies, storage and pages). Signed-in sessions persist through a
storage-state file that is loaded into every context and written back atomically, so concurrent workers
never interleave writes.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any


class AsyncBrowserManager:
    def __init__(self, storage_state: Path, headless: bool = True, timeout_ms: int = 30_000,
                 block_media: bool = False):
        self.storage_state = Path(storage_state)
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.block_media = block_media
        self._pw: Any = None  # playwright.async_api.Playwright, started lazily
        self._browser: Any = None
        self._start_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self.contexts_opened = 0
        self.active = 0

    async def start(self) -> None:
        async with self._start_lock:
            if self._browser and self._browser.is_connected():
                return
            from playwright.async_api import async_playwright

            from . import chromium_env

            if self._pw is None:
                self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=self.headless, env=chromium_env())

    async def stop(self) -> None:
        with contextlib.suppress(Exception):
            if self._browser:
                await self._browser.close()
        with contextlib.suppress(Exception):
            if self._pw:
                await self._pw.stop()
        self._browser = self._pw = None

    async def _new_context(self):
        await self.start()  # relaunches if Chromium crashed
        kw: dict = {"viewport": {"width": 1280, "height": 900}, "locale": "en-US"}
        if self.storage_state.exists():
            kw["storage_state"] = str(self.storage_state)
        ctx = await self._browser.new_context(**kw)
        ctx.set_default_timeout(self.timeout_ms)
        if self.block_media:
            # Video and audio are never needed to fill a form; skipping them saves bandwidth and memory.
            await ctx.route("**/*", _block_media)
        self.contexts_opened += 1
        return ctx

    async def save_state(self, ctx) -> None:
        async with self._state_lock:
            state = await ctx.storage_state()
            self.storage_state.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.storage_state.parent, prefix=".state-")
            with os.fdopen(fd, "w") as fh:
                json.dump(state, fh)
            os.chmod(tmp, 0o600)  # cookies: owner-only
            os.replace(tmp, self.storage_state)

    @contextlib.asynccontextmanager
    async def context(self) -> AsyncIterator:
        ctx = await self._new_context()
        self.active += 1
        try:
            yield ctx
        finally:
            self.active -= 1
            with contextlib.suppress(Exception):
                await self.save_state(ctx)
            with contextlib.suppress(Exception):
                await ctx.close()


async def _block_media(route) -> None:
    if route.request.resource_type == "media":
        await route.abort()
    else:
        await route.continue_()
