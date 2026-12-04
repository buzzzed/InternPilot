"""Structured events for live monitoring: schemas, redaction and the dispatcher behind the SSE endpoint.

Flow: agents write `events` / `state_transitions` rows (the database stays authoritative) -> the Database
notifies in-process listeners -> EventDispatcher tails both tables from its cursor -> bounded per-client
queues -> /api/stream (Server-Sent Events) -> the React dashboard.

* Event ids are a composite cursor "<last events.id>.<last state_transitions.id>", so a client that
  reconnects with Last-Event-ID gets exactly what it missed, read back from the database.
* When the dashboard runs in the same process as the agent, a write wakes the dispatcher immediately. In a
  dashboard-only process it tails the tables once per second, and only while at least one client is connected.
* Everything sent is redacted: e-mail addresses, phone numbers, long tokens, credential-like URL parameters and
  the candidate's own personal details never leave the process in an event.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic import BaseModel, Field

_log = logging.getLogger(__name__)

# ------------------------------------------------------------------ schemas (exported to TypeScript)


class LogEvent(BaseModel):
    type: Literal["log"] = "log"
    id: int
    ts: str
    level: str
    agent: str
    job_id: str | None = None
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


class TransitionEvent(BaseModel):
    type: Literal["transition"] = "transition"
    id: int
    ts: str
    job_id: str
    application_id: int | None = None
    kind: str
    from_status: str | None = None
    to_status: str | None = None
    from_state: str | None = None
    to_state: str
    actor: str | None = None
    reason: str | None = None


class WorkerSlot(BaseModel):
    worker: int
    job_id: str | None = None
    company: str | None = None
    title: str | None = None
    host: str | None = None
    started_at: float | None = None
    state: str | None = None


class WorkersSnapshot(BaseModel):
    pid: int | None = None
    workers: int = 0
    busy: int = 0
    queue_depth: int = 0
    completed: int = 0
    crashed: int = 0
    utilization: float = 0.0
    domains: dict[str, int] = Field(default_factory=dict)
    slots: list[WorkerSlot] = Field(default_factory=list)
    running: bool = False
    updated_at: float | None = None


class Resources(BaseModel):
    pid: int | None = None
    cpu_percent: float | None = None
    rss_mb: float | None = None
    browser_processes: int = 0
    browser_rss_mb: float = 0.0
    browser_cpu_percent: float = 0.0
    dashboard_rss_mb: float | None = None
    dashboard_cpu_percent: float | None = None
    # True when the dashboard is served from inside the agent process (main.py --autonomous): the agent figures
    # then already include the dashboard's own share.
    same_process: bool = False


class MetricsEvent(BaseModel):
    type: Literal["metrics"] = "metrics"
    ts: float
    mode: str
    activity: str
    agent_alive: bool
    heartbeat_age_s: float | None = None
    queue_depth: int = 0
    workers: WorkersSnapshot | None = None
    resources: Resources = Field(default_factory=Resources)
    subscribers: int = 0


class HelloEvent(BaseModel):
    type: Literal["hello"] = "hello"
    cursor: str
    server_time: float
    resumed: bool       # the client sent Last-Event-ID and missed events were replayed
    gap: bool           # too much was missed to replay: the client must resynchronise from the REST API


StreamEvent = LogEvent | TransitionEvent | MetricsEvent | HelloEvent
SCHEMAS: tuple[type[BaseModel], ...] = (LogEvent, TransitionEvent, WorkerSlot, WorkersSnapshot, Resources,
                                        MetricsEvent, HelloEvent)

# ------------------------------------------------------------------ redaction

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w.])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\w]|\.\d)")
_BEARER = re.compile(r"(?i)\b(bearer|token|cookie|set-cookie|authorization|password|passwd|secret|api[_-]?key)"
                     r"(\s*[:=]\s*|\s+)([^\s,;&'\"]+)")
_QUERY_SECRET = re.compile(r"(?i)([?&](?:token|key|code|session|sid|auth|sig|signature|access_token|"
                           r"refresh_token|password|otp)=)[^&\s#'\"]+")
_LONG_TOKEN = re.compile(r"\b(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}\b")


class Redactor:
    """Masks secrets and the candidate's personal details in text that leaves the process."""

    def __init__(self, extra: Iterable[str] = ()):
        vals = sorted({v.strip() for v in extra if v and len(v.strip()) >= 4}, key=len, reverse=True)
        self._extra = re.compile("|".join(re.escape(v) for v in vals), re.I) if vals else None

    def text(self, s: str | None) -> str | None:
        if not s:
            return s
        if self._extra is not None:
            s = self._extra.sub("[redacted]", s)
        s = _QUERY_SECRET.sub(r"\1[redacted]", s)
        s = _BEARER.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", s)
        s = _EMAIL.sub("[email]", s)
        s = _PHONE.sub("[phone]", s)
        return _LONG_TOKEN.sub("[token]", s)

    def value(self, v: Any) -> Any:
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, dict):
            return {k: ("[redacted]" if _SENSITIVE_KEY.search(str(k)) else self.value(x)) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x) for x in v]
        return v


_SENSITIVE_KEY = re.compile(r"(?i)password|passwd|secret|token|cookie|api[_-]?key|authorization|credential")


def profile_secrets(profile: Any) -> list[str]:  # CandidateProfile, kept loose to avoid an import cycle
    """The candidate's contact details and street address: never shown in logs or events."""
    if profile is None:
        return []
    p = profile.personal
    a = p.address
    return [p.email, p.phone, a.street, f"{a.street}, {a.city}" if a.street else "", a.zip if len(a.zip) >= 5 else ""]


# ------------------------------------------------------------------ dispatcher


def parse_cursor(s: str | None) -> tuple[int, int] | None:
    if not s:
        return None
    m = re.fullmatch(r"(\d+)\.(\d+)", s.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def fmt_cursor(e: int, t: int) -> str:
    return f"{e}.{t}"


def sse(event: BaseModel, cursor: str | None = None) -> str:
    """One Server-Sent Events frame."""
    head = f"id: {cursor}\n" if cursor else ""
    return f"{head}event: {event.type}\ndata: {event.model_dump_json()}\n\n"  # type: ignore[attr-defined]


class Subscriber:
    def __init__(self, maxsize: int):
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=maxsize)
        self.lagging = False

    def offer(self, frame: str) -> None:
        if self.lagging:
            return
        try:
            self.queue.put_nowait(frame)
        except asyncio.QueueFull:
            # A slow client is cut off rather than buffering without bound; it reconnects with its
            # Last-Event-ID and catches up from the database.
            self.lagging = True
            self.queue._queue.clear()  # type: ignore[attr-defined]
            self.queue.put_nowait(None)


class EventDispatcher:
    REPLAY_LIMIT = 1000

    def __init__(self, db: Any, redactor: Redactor, metrics: Callable[[int], MetricsEvent] | None = None,  # noqa: ANN001
                 poll_s: float = 1.0, metrics_s: float = 2.0, buffer: int = 2000, client_queue: int = 500):
        self.db = db
        self.redactor = redactor
        self.metrics = metrics
        self.poll_s = poll_s
        self.metrics_s = metrics_s
        self.client_queue = client_queue
        self.buffer: deque[tuple[str, str]] = deque(maxlen=buffer)  # (cursor, frame): recent events for replay
        self.subs: set[Subscriber] = set()
        self.cursor = (0, 0)
        # Ids already emitted. The tail re-reads a small window behind the cursor because, with several writer
        # processes on PostgreSQL, a lower id can commit after a higher one; this set keeps that from
        # producing duplicates.
        self._seen: tuple[deque[int], deque[int]] = (deque(maxlen=4000), deque(maxlen=4000))
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self.stats = {"polls": 0, "events_sent": 0, "frames": 0, "dropped_clients": 0, "errors": 0}

    # -------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._reset(await asyncio.to_thread(self.db.event_cursor))
        self.db.add_listener(self.notify)
        self._task = asyncio.create_task(self._run(), name="event-dispatcher")

    async def stop(self) -> None:
        self.db.remove_listener(self.notify)
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for s in list(self.subs):
            s.queue.put_nowait(None) if not s.queue.full() else None

    def _reset(self, cursor: tuple[int, int]) -> None:
        """Start tailing from `cursor`; everything at or below it counts as already delivered."""
        self.cursor = cursor
        for seen, top in zip(self._seen, cursor, strict=True):
            seen.clear()
            seen.extend(range(max(1, top - self.OVERLAP + 1), top + 1))

    def notify(self) -> None:
        """Called from any thread after the database records an event or transition."""
        if self._loop is not None and self._wake is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    # -------------------------------------------------- reading
    def _to_events(self, logs: list[dict], trans: list[dict]) -> list[tuple[int, int, BaseModel]]:
        r = self.redactor
        out: list[tuple[int, int, BaseModel]] = []
        for x in logs:
            try:
                data = json.loads(x.get("data") or "{}")
            except ValueError:
                data = {}
            out.append((x["id"], 0, LogEvent(id=x["id"], ts=x["ts"] or "", level=x["level"] or "info",
                                             agent=x["agent"] or "", job_id=x["job_id"],
                                             message=r.text(x["message"]) or "", data=r.value(data))))
        for x in trans:
            out.append((0, x["id"], TransitionEvent(**{**x, "reason": r.text(x.get("reason"))})))
        out.sort(key=lambda e: e[2].ts)  # type: ignore[attr-defined]
        return out

    def _frames(self, start: tuple[int, int], items: list[tuple[int, int, BaseModel]]) -> list[tuple[str, str]]:
        e, t = start
        frames = []
        for ei, ti, ev in items:
            e, t = max(e, ei), max(t, ti)
            cur = fmt_cursor(e, t)
            frames.append((cur, sse(ev, cur)))
        return frames

    OVERLAP = 50

    def _fetch(self, after: tuple[int, int], limit: int) -> tuple[list[dict], list[dict]]:
        return self.db.events_after(after[0], limit), self.db.transitions_after(after[1], limit)

    async def _poll(self) -> None:
        back = (max(0, self.cursor[0] - self.OVERLAP), max(0, self.cursor[1] - self.OVERLAP))
        logs, trans = await asyncio.to_thread(self._fetch, back, 500 + self.OVERLAP)
        self.stats["polls"] += 1
        se, st = set(self._seen[0]), set(self._seen[1])
        logs = [x for x in logs if x["id"] not in se]
        trans = [x for x in trans if x["id"] not in st]
        self._seen[0].extend(x["id"] for x in logs)
        self._seen[1].extend(x["id"] for x in trans)
        if not logs and not trans:
            return
        frames = self._frames(self.cursor, self._to_events(logs, trans))
        self.cursor = (max([self.cursor[0]] + [x["id"] for x in logs]), max([self.cursor[1]] + [x["id"] for x in trans]))
        for cur, frame in frames:
            self.buffer.append((cur, frame))
            for s in list(self.subs):
                s.offer(frame)
        self.stats["events_sent"] += len(frames) * max(1, len(self.subs))

    async def _run(self) -> None:
        assert self._wake is not None
        last_metrics = 0.0
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_s)
            except TimeoutError:
                pass
            self._wake.clear()
            if not self.subs:
                continue  # nobody is watching: no database reads at all (subscribe() catches up)
            try:
                await self._poll()
                if self.metrics is not None and time.monotonic() - last_metrics >= self.metrics_s:
                    last_metrics = time.monotonic()
                    frame = sse(await asyncio.to_thread(self.metrics, len(self.subs)))
                    for s in list(self.subs):
                        s.offer(frame)
            except Exception:  # noqa: BLE001 - the dispatcher must outlive a transient DB error
                self.stats["errors"] += 1
                _log.exception("event dispatcher poll failed")
                await asyncio.sleep(self.poll_s)

    # -------------------------------------------------- subscribing
    async def subscribe(self, last_event_id: str | None) -> tuple[Subscriber, list[str], HelloEvent]:
        """Register a client. Returns its queue, the frames it missed, and the hello event to send first."""
        sub = Subscriber(self.client_queue)
        if not self.subs:
            # The first client after an idle spell: move the cursor to "now". Events written meanwhile were never
            # buffered, so the buffer no longer runs continuously up to the cursor; drop it so a reconnecting
            # client's older id is replayed from the database instead.
            now = await asyncio.to_thread(self.db.event_cursor)
            if now != self.cursor:
                self.buffer.clear()
                self._reset(now)
        start = parse_cursor(last_event_id)
        replay: list[str] = []
        gap = False
        if start is not None:
            # Prefer the in-memory buffer when it reaches back far enough; otherwise read the database.
            if self._covers(start):
                replay = [f for c, f in self.buffer if self._after(parse_cursor(c), start)]
            else:
                logs, trans = await asyncio.to_thread(self._fetch, start, self.REPLAY_LIMIT + 1)
                gap = len(logs) > self.REPLAY_LIMIT or len(trans) > self.REPLAY_LIMIT
                if not gap:
                    replay = [f for c, f in self._frames(start, self._to_events(logs, trans))
                              if self._after(parse_cursor(c), start) and not self._after(parse_cursor(c), self.cursor)]
        self.subs.add(sub)
        hello = HelloEvent(cursor=fmt_cursor(*self.cursor), server_time=time.time(), resumed=start is not None and not gap,
                           gap=gap)
        if self._wake is not None:
            self._wake.set()
        return sub, replay, hello

    def unsubscribe(self, sub: Subscriber) -> None:
        if sub.lagging:
            self.stats["dropped_clients"] += 1
        self.subs.discard(sub)

    def _covers(self, start: tuple[int, int]) -> bool:
        if not self.buffer:
            return False
        first = parse_cursor(self.buffer[0][0])
        # The buffer holds every event from its first frame onward, so it covers `start` if that frame is not newer.
        return first is not None and first[0] <= start[0] and first[1] <= start[1]

    @staticmethod
    def _after(c: tuple[int, int] | None, start: tuple[int, int]) -> bool:
        return c is not None and (c[0] > start[0] or c[1] > start[1])
