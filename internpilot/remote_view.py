"""The "Open browser" window, shown inside the website.

On a server nobody can look at the screen the assist browser draws on. While an assist session runs, this streams
its tab to the signed-in website (Chromium's own screencast: JPEG frames sent only when the page changes) and plays
your clicks, scrolling and typing back into the same tab, so you can finish a human-verification check, sign in to
a portal, or type an emailed code yourself, from a laptop or a phone. The agent never solves those checks: it waits
while you do, as it does locally, and then carries on.

Threads: the assist session runs its own asyncio loop (ApplicationAgent.apply), the website another (uvicorn).
Frames go from the first to the second with call_soon_threadsafe; input goes the other way with
run_coroutine_threadsafe. Typed text is never logged.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# Keys the viewer may press (anything else arrives as typed text).
KEYS = {"Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
        "Home", "End", "PageUp", "PageDown", "Space"}
MAX_TEXT = 500


@dataclass
class Frame:
    jpeg: bytes
    width: float   # CSS pixels the frame covers (the page's viewport)
    height: float
    at: float = field(default_factory=time.time)


class Session:
    """One assist browser tab being shown on the website."""

    def __init__(self, job_id: str, loop: asyncio.AbstractEventLoop, ctx: Any) -> None:
        self.job_id = job_id
        self.loop = loop  # the assist session's loop: every Playwright call runs there
        self.ctx = ctx
        self.page: Any = None
        self.cdp: Any = None
        self.frame: Frame | None = None
        self.url = ""
        self.closed = False
        self._last_viewer = time.monotonic()
        self.touched = False  # the person sent at least one input through the viewer
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()

    # -------------------------------------------------------- inside the assist loop
    async def show(self, page: Any) -> None:
        """Stream this tab (called for the first tab and for any tab the portal opens later)."""
        if self.cdp is not None:
            with contextlib.suppress(Exception):
                await self.cdp.send("Page.stopScreencast")
                await self.cdp.detach()
        self.page = page
        self.url = page.url
        self.cdp = await self.ctx.new_cdp_session(page)
        self.cdp.on("Page.screencastFrame", self._on_frame)
        page.on("framenavigated", lambda f: self._navigated(f))
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 62, "maxWidth": 1400,
                                                     "maxHeight": 2000, "everyNthFrame": 1})

    def _navigated(self, frame: Any) -> None:
        with contextlib.suppress(Exception):
            if frame == self.page.main_frame:
                self.url = frame.url

    def _on_frame(self, params: dict[str, Any]) -> None:
        meta = params.get("metadata") or {}
        self.frame = Frame(base64.b64decode(params["data"]), float(meta.get("deviceWidth") or 0),
                           float(meta.get("deviceHeight") or 0))
        asyncio.ensure_future(self._ack(params["sessionId"]))
        self._publish()

    async def _ack(self, session_id: int) -> None:
        with contextlib.suppress(Exception):
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": session_id})

    async def stop(self) -> None:
        self.closed = True
        if self.cdp is not None:
            with contextlib.suppress(Exception):
                await self.cdp.send("Page.stopScreencast")
        self._publish()

    # -------------------------------------------------------- viewers (the website's loop)
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1)
        with self._lock:
            self._subs.add((asyncio.get_running_loop(), q))
        if self.frame is not None:
            q.put_nowait(self.frame)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs = {s for s in self._subs if s[1] is not q}
            self._last_viewer = time.monotonic()

    def abandoned(self) -> bool:
        with self._lock:
            return not self._subs and time.monotonic() - self._last_viewer > 45

    def _publish(self) -> None:
        item = None if self.closed else self.frame
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            with contextlib.suppress(RuntimeError):  # that viewer's loop has ended
                loop.call_soon_threadsafe(_offer, q, item)

    # -------------------------------------------------------- input from a viewer
    async def act(self, msg: dict[str, Any]) -> None:
        """Run one input event on the tab; returns when it was delivered."""
        if self.closed or self.page is None:
            return
        if msg.get("type") in ("click", "key", "text"):
            self.touched = True
        fut = asyncio.run_coroutine_threadsafe(self._act(msg), self.loop)
        await asyncio.wrap_future(fut)

    async def _act(self, msg: dict[str, Any]) -> None:
        page, f = self.page, self.frame
        kind = msg.get("type")
        if kind in ("click", "move") and f is not None:
            x = min(max(float(msg.get("x", 0)), 0.0), 1.0) * f.width
            y = min(max(float(msg.get("y", 0)), 0.0), 1.0) * f.height
            if kind == "click":
                await page.mouse.click(x, y)
            else:
                await page.mouse.move(x, y)
        elif kind == "scroll":
            await page.mouse.wheel(0, max(-4000.0, min(4000.0, float(msg.get("dy", 0)))))
        elif kind == "key" and msg.get("key") in KEYS:
            await page.keyboard.press(" " if msg["key"] == "Space" else msg["key"])
        elif kind == "text":
            await page.keyboard.insert_text(str(msg.get("text", ""))[:MAX_TEXT])
        elif kind == "back":
            with contextlib.suppress(Exception):
                await page.go_back()
        elif kind == "reload":
            with contextlib.suppress(Exception):
                await page.reload()
        elif kind == "close":
            # "Close window": the assist session ends as it does when the local window is closed; the
            # application keeps its place in Needs Attention.
            with contextlib.suppress(Exception):
                for p in list(self.ctx.pages):
                    await p.close()


def _offer(q: asyncio.Queue, item: Any) -> None:
    """Keep only the newest frame: a slow phone connection skips frames instead of falling behind."""
    with contextlib.suppress(asyncio.QueueEmpty):
        q.get_nowait()
    q.put_nowait(item)


class RemoteViews:
    """Registry of assist tabs that can be shown on the website, by job id."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._dashboards = 0
        self._prompt: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def dashboard(self, connected: bool) -> None:
        with self._lock:
            self._dashboards += 1 if connected else -1

    def available(self) -> bool:
        with self._lock:
            return self._dashboards > 0 and not self._sessions and self._prompt is None

    def prompt(self) -> dict[str, Any] | None:
        with self._lock:
            if self._prompt and self._prompt["job"] in self._sessions:
                return self._prompt
            return None

    def reserve(self, job_id: str, attempt: int, company: str) -> bool:
        """Hold the single prompt slot for this attempt without showing anything yet (nothing is attached, so the
        dashboard shows no dialog and the person cannot reach the form). `offer` later shows it; `detach` frees it."""
        with self._lock:
            if not self._dashboards or self._sessions or self._prompt:
                return False
            self._prompt = {"job": job_id, "attempt": attempt, "company": company}
            return True

    async def offer(self, job_id: str, attempt: int, company: str, page: Any) -> bool:
        """Offer only the current tab. Never enqueue work or open a second browser."""
        with self._lock:
            if self._prompt and self._prompt["job"] == job_id:
                if self._prompt["attempt"] != attempt:
                    return False
                active = self._sessions.get(job_id)
                if active is not None:
                    return active.page is page
                if not self._dashboards:  # reserved earlier, but the dashboard has since closed
                    return False
                # Reserved earlier for this attempt: show it now.
            elif not self._dashboards or self._sessions or self._prompt:
                return False
            else:
                self._prompt = {"job": job_id, "attempt": attempt, "company": company}
        session = await self.attach(job_id, page.context, page)
        if session.cdp is None:
            await self.detach(job_id)
            return False
        return True

    async def attach(self, job_id: str, ctx: Any, page: Any) -> Session:
        s = Session(job_id, asyncio.get_running_loop(), ctx)
        try:
            await s.show(page)
        except Exception as e:  # noqa: BLE001 - the assist session still works; only the view is missing
            s.cdp = None
            log.warning("remote view unavailable for %s: %s", job_id, e)
        def follow(p: Any) -> None:
            if not s.closed:
                asyncio.ensure_future(self._follow(s, p))

        ctx.on("page", follow)
        with self._lock:
            self._sessions[job_id] = s
        return s

    async def _follow(self, s: Session, page: Any) -> None:
        """A portal opened a new tab or pop-up (a sign-in window, a verification step): show that one."""
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("domcontentloaded", timeout=10_000)
            if s.closed:
                return
            await s.show(page)
            page.on("close", lambda _p: asyncio.ensure_future(self._back_to_first(s)))

    async def _back_to_first(self, s: Session) -> None:
        with contextlib.suppress(Exception):
            open_pages = [p for p in s.ctx.pages if not p.is_closed()]
            if open_pages and not s.closed:
                await s.show(open_pages[0])

    async def detach(self, job_id: str) -> None:
        with self._lock:
            if self._prompt and self._prompt["job"] == job_id:
                self._prompt = None
            s = self._sessions.pop(job_id, None)
        if s is not None:
            await s.stop()

    def get(self, job_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(job_id)

    def active(self) -> list[str]:
        with self._lock:
            return list(self._sessions)
