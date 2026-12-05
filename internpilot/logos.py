"""Company logos and display names, taken only from sources the employer controls.

Order of preference for a company (all its jobs are considered):

1. The employer's own job board, the same one the posting came from. This is correct by construction:
   Lever posting pages carry the uploaded client logo and the full company name, Ashby pages carry the
   organisation's theme logo, name and public website, and Greenhouse boards sometimes carry a board logo.
2. The square app icon (apple-touch-icon / large PNG icon) from the company's website, but only when that
   website was named by the employer: Ashby's ``publicWebsite``, a Greenhouse board's logo link, or a link in the
   posting's own description whose domain matches the company name. Domains are never guessed from a name
   ("shield.com" is not Shield AI).
3. Otherwise nothing: the interface shows the company's initials. A wrong logo is worse than none.

Every image is fetched over HTTPS from a public address (no private or loopback hosts), capped in size, decoded
with Pillow and re-encoded as PNG, so what is served is always a plain raster image (never SVG or HTML).
Results, including failures, are cached under ``data/logos`` with an index; failures are retried after a week.
"""
from __future__ import annotations

import io
import ipaddress
import json
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
MAX_BYTES = 2_000_000
RETRY_FAILED_S = 7 * 86400
REFRESH_S = 30 * 86400
MIN_PX = 48  # smaller icons look blurred in a 40-48 px tile; initials read better
SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|co|company|gmbh|plc|technologies|technology|labs?|"
                    r"group|holdings|website)\b\.?", re.I)
# Hosts that are never a company's own website.
NOT_COMPANY = re.compile(
    r"(greenhouse\.io|greenhouse\.com|lever\.co|ashbyhq\.com|ashbyprd\.com|workday|myworkdayjobs|smartrecruiters|"
    r"linkedin\.com|twitter\.com|x\.com|facebook\.com|instagram\.com|youtube\.com|youtu\.be|glassdoor|indeed|"
    r"eeoc\.gov|dol\.gov|\.gov$|google\.com|goo\.gl|bit\.ly|github\.com|medium\.com|wikipedia\.org|"
    r"apple\.com/legal|cloudfront\.net|amazonaws\.com|e-verify|uscis)", re.I)


def company_key(name: str) -> str:
    """Stable cache key: 'Method, a GlobalLogic company' and 'method' share one entry."""
    n = (name or "").lower()
    n = re.sub(r",?\s+an?\s+[\w\s.&-]+\s+company$", "", n)
    n = re.sub(r"[^a-z0-9]+", "-", n).strip("-")
    return n[:80] or "unknown"


def _tokens(name: str) -> list[str]:
    n = re.sub(r",?\s+an?\s+[\w\s.&-]+\s+company$", "", (name or "").lower())
    n = SUFFIX.sub(" ", n)
    return [t for t in re.split(r"[^a-z0-9]+", n) if len(t) >= 2]


def domain_matches(domain: str, company: str) -> bool:
    """True when the domain's name part is the company's name (or its first words run together)."""
    host = domain.lower().removeprefix("www.")
    label = host.split(".")[-2] if host.count(".") >= 1 else host
    toks = _tokens(company)
    if not toks:
        return False
    joined = ["".join(toks[:i]) for i in range(1, len(toks) + 1)]
    return label in joined or (len(toks[0]) >= 4 and label.startswith(toks[0]) and len(label) <= len(toks[0]) + 4)


@dataclass
class LogoInfo:
    key: str
    ok: bool = False
    name: str | None = None           # the employer's own display name, when its board gives one
    file: str | None = None           # PNG under data/logos
    source: str | None = None         # lever | ashby | greenhouse | website
    domain: str | None = None
    width: int = 0
    height: int = 0
    tile: str = "none"                # none (full-bleed square icon) | light | dark (wordmark needs a tile)
    fetched: float = field(default_factory=time.time)
    error: str | None = None


class LogoStore:
    def __init__(self, root: Path, fetch: Callable[[str], tuple[int, bytes, str]] | None = None,
                 allow_private: bool = False) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"
        self._fetch = fetch or self._http_get
        self.allow_private = allow_private
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._sem = threading.BoundedSemaphore(4)
        try:
            raw = json.loads(self.index_path.read_text())
            self.index = {k: LogoInfo(**v) for k, v in raw.items()}
        except (OSError, ValueError, TypeError):
            self.index = {}

    # ------------------------------------------------------------------ public
    def cached(self, company: str) -> LogoInfo | None:
        return self.index.get(company_key(company))

    def names(self) -> dict[str, str]:
        return {k: v.name for k, v in self.index.items() if v.name}

    def get(self, company: str, jobs: list[dict[str, Any]]) -> LogoInfo:
        """The cached result, or resolve now (one resolution per company at a time)."""
        key = company_key(company)
        info = self.index.get(key)
        if info and not self._stale(info):
            return info
        with self._lock:
            lk = self._key_locks.setdefault(key, threading.Lock())
        with lk:
            info = self.index.get(key)
            if info and not self._stale(info):
                return info
            with self._sem:
                info = self._resolve(key, company, jobs)
            with self._lock:
                self.index[key] = info
                self._save()
            return info

    def pending(self, companies: dict[str, list[dict[str, Any]]]) -> list[str]:
        """Companies with no fresh cached result."""
        return [c for c in companies if (i := self.cached(c)) is None or self._stale(i)]

    def warm(self, companies: dict[str, list[dict[str, Any]]], workers: int = 4) -> int:
        """Resolve every company that has no fresh result (a few at a time). Returns how many were resolved."""
        from concurrent.futures import ThreadPoolExecutor

        todo = self.pending(companies)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="logos") as ex:
            list(ex.map(lambda c: self.get(c, companies[c]), todo))
        return len(todo)

    def path(self, info: LogoInfo) -> Path | None:
        if not info.ok or not info.file:
            return None
        p = self.root / info.file
        return p if p.exists() else None

    # ------------------------------------------------------------------ resolution
    def _stale(self, info: LogoInfo) -> bool:
        age = time.time() - info.fetched
        return age > (REFRESH_S if info.ok else RETRY_FAILED_S) or (info.ok and not self.path(info))

    def _resolve(self, key: str, company: str, jobs: list[dict[str, Any]]) -> LogoInfo:
        info = LogoInfo(key=key)
        if not any((j.get("apply_url") or j.get("url") or "").startswith("https://") for j in jobs):
            info.error = "no employer job-board link"  # local fixtures and simulated portals: nothing to fetch
            return self._finish(info)
        websites: list[str] = []
        candidates: list[tuple[str, str]] = []   # (image url, source)
        seen_pages: set[str] = set()
        for j in jobs[:3]:
            url = j.get("apply_url") or j.get("url") or ""
            host = urlparse(url).hostname or ""
            if url in seen_pages:
                continue
            seen_pages.add(url)
            try:
                if host.endswith("lever.co"):
                    self._from_lever(url, info, candidates)
                elif host.endswith("ashbyhq.com"):
                    self._from_ashby(url, info, candidates, websites)
                elif "greenhouse.io" in host:
                    self._from_greenhouse(url, info, candidates, websites)
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the others
                info.error = f"{type(e).__name__}: {e}"[:200]
            if candidates and info.name:
                break
        # Websites named in the posting itself, when the domain is the company's own name.
        for j in jobs[:5]:
            for link in re.findall(r"https?://[^\s\"'<>)]+", j.get("description") or ""):
                host = urlparse(link).hostname or ""
                if host and not NOT_COMPANY.search(host) and domain_matches(host, info.name or company):
                    websites.append(f"https://{host}/")
        # Board logos first, then the company's own square icon.
        for url, source in candidates:
            if self._store_image(info, url, source):
                return self._finish(info)
        for site in dict.fromkeys(websites):
            try:
                for url in self._site_icons(site):
                    if self._store_image(info, url, "website", domain=urlparse(site).hostname):
                        return self._finish(info)
            except Exception as e:  # noqa: BLE001
                info.error = f"{type(e).__name__}: {e}"[:200]
        info.ok = False
        info.error = info.error or "no logo published by the employer"
        return self._finish(info)

    def _finish(self, info: LogoInfo) -> LogoInfo:
        info.fetched = time.time()
        return info

    def _page(self, url: str) -> str:
        status, body, _ = self._fetch(url)
        if status != 200:
            raise ValueError(f"HTTP {status}")
        return body.decode("utf-8", "replace")

    def _from_lever(self, url: str, info: LogoInfo, out: list[tuple[str, str]]) -> None:
        h = self._page(url)
        m = re.search(r'"logo"\s*:\s*"(https://[^"]+)"', h) or re.search(
            r'<meta[^>]+property="og:image"[^>]+content="(https://[^"]+)"', h)
        if m:
            out.append((unescape(m.group(1)), "lever"))
        n = re.search(r'"hiringOrganization"\s*:\s*\{[^}]*?"name"\s*:\s*"([^"]{2,80})"', h, re.S) or re.search(
            r'<img alt="([^"]{2,80}?) logo"', h)
        if n:
            info.name = info.name or unescape(n.group(1)).strip()

    def _from_ashby(self, url: str, info: LogoInfo, out: list[tuple[str, str]], websites: list[str]) -> None:
        h = self._page(url)
        m = re.search(r'<meta[^>]+property="og:image"[^>]+content="(https://[^"]+org-theme-logo[^"]+)"', h)
        if m:
            out.append((unescape(m.group(1)), "ashby"))
        n = re.search(r'"organization"\s*:\s*\{[^{}]*?"name"\s*:\s*"([^"]{2,80})"', h) or re.search(
            r'<title>[^<@]*@\s*([^<]{2,80})</title>', h)
        if n:
            info.name = info.name or unescape(n.group(1)).strip()
        w = re.search(r'"publicWebsite"\s*:\s*"(https?://[^"]+)"', h)
        if w:
            websites.append(w.group(1))

    def _from_greenhouse(self, url: str, info: LogoInfo, out: list[tuple[str, str]], websites: list[str]) -> None:
        token = self._greenhouse_token(url)
        h = self._page(url)
        m = re.search(r'"logo"\s*:\s*\{\s*"href"\s*:\s*(null|"[^"]*")\s*,\s*"url"\s*:\s*(null|"[^"]*")', h)
        if m:
            href, img = (json.loads(x) for x in m.groups())
            if img and img.startswith("https://"):
                out.append((img, "greenhouse"))
            if href and href.startswith("http"):
                websites.append(href)
        if token:
            try:
                status, body, _ = self._fetch(f"https://boards-api.greenhouse.io/v1/boards/{token}")
                if status == 200:
                    data = json.loads(body)
                    name = (data.get("name") or "").strip()
                    if name and not re.search(r"website", name, re.I):
                        info.name = info.name or name
            except (ValueError, OSError):
                pass

    @staticmethod
    def _greenhouse_token(url: str) -> str | None:
        p = urlparse(url)
        parts = [x for x in p.path.split("/") if x]
        if parts and parts[0] not in {"embed", "jobs"}:
            return parts[0]
        q = re.search(r"for=([\w-]+)", p.query)
        return q.group(1) if q else None

    def _site_icons(self, site: str) -> list[str]:
        h = self._page(site)
        icons: list[tuple[int, str]] = []
        for tag in re.findall(r"<link\b[^>]*>", h, re.I):
            rm = re.search(r'rel=["\']([^"\']+)', tag, re.I)
            rel = rm.group(1).lower() if rm else ""
            href = re.search(r'href=["\']([^"\']+)', tag, re.I)
            if not href or "icon" not in rel or "mask" in rel:
                continue
            u = urljoin(site, unescape(href.group(1)))
            if u.lower().split("?")[0].endswith(".svg"):
                continue
            sizes = re.search(r'sizes=["\'](\d+)x\d+', tag, re.I)
            px = int(sizes.group(1)) if sizes else (180 if "apple-touch" in rel else 32)
            icons.append((px, u))
        icons.sort(reverse=True)
        out = [u for px, u in icons if px >= MIN_PX]
        out.append(urljoin(site, "/apple-touch-icon.png"))
        return list(dict.fromkeys(out))

    def _store_image(self, info: LogoInfo, url: str, source: str, domain: str | None = None) -> bool:
        try:
            status, body, ctype = self._fetch(url)
        except Exception:  # noqa: BLE001
            return False
        if status != 200 or not body or "svg" in ctype or "html" in ctype:
            return False
        try:
            from PIL import Image

            src = Image.open(io.BytesIO(body))
            src.load()
        except Exception:  # noqa: BLE001 - not an image we can decode
            return False
        if src.width < MIN_PX or src.height < MIN_PX:
            return False
        im = src.convert("RGBA")
        im.thumbnail((256, 256))
        ratio = im.width / im.height
        tile = "none"
        if not (0.8 <= ratio <= 1.25) or _transparent_edges(im):
            tile = "dark" if _light_content(im) else "light"
        name = f"{info.key}.png"
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        tmp = self.root / f".{name}.tmp"
        tmp.write_bytes(buf.getvalue())
        tmp.replace(self.root / name)
        info.ok, info.file, info.source, info.domain = True, name, source, domain or urlparse(url).hostname
        info.width, info.height, info.tile, info.error = im.width, im.height, tile, None
        return True

    def _save(self) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: asdict(v) for k, v in self.index.items()}, indent=1))
        tmp.replace(self.index_path)

    # ------------------------------------------------------------------ network
    def _http_get(self, url: str) -> tuple[int, bytes, str]:
        for _ in range(4):  # follow redirects ourselves so every hop is checked
            p = urlparse(url)
            if p.scheme != "https" and not self.allow_private:
                raise ValueError("https only")
            if not self.allow_private and not _public_host(p.hostname or ""):
                raise ValueError("not a public host")
            with httpx.stream("GET", url, headers={"User-Agent": UA, "Accept": "*/*"}, timeout=8.0,
                              follow_redirects=False) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                data = b""
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise ValueError("too large")
                return r.status_code, data, r.headers.get("content-type", "")
        raise ValueError("too many redirects")


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def _transparent_edges(im: Any) -> bool:
    a = im.getchannel("A")
    w, h = im.size
    edge = [a.getpixel((x, y)) for x in (0, w - 1) for y in (0, h // 2, h - 1)] + \
           [a.getpixel((w // 2, 0)), a.getpixel((w // 2, h - 1))]
    return sum(1 for v in edge if v < 32) >= 4


def _light_content(im: Any) -> bool:
    """True when the opaque pixels are mostly light (a white wordmark needs a dark tile)."""
    small = im.copy()
    small.thumbnail((48, 48))
    lum, n = 0.0, 0
    px = small.tobytes()
    for i in range(0, len(px), 4):
        r, g, b, a = px[i], px[i + 1], px[i + 2], px[i + 3]
        if a > 128:
            lum += (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
            n += 1
    return n > 0 and lum / n > 0.75


def display_name(company: str, info: LogoInfo | None) -> str:
    """The employer's own name for a company stored as a board slug ("palantir" -> "Palantir Technologies");
    a name that already reads as a name is kept."""
    if info and info.name and company == company.lower() and " " not in company:
        return info.name
    return company
