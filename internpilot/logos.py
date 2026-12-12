"""Company logos and display names, taken only from sources tied to the employer's verified official domain.

Order of preference for a company (all its jobs are considered):

1. The employer's own job board, the same one the posting came from. This is correct by construction:
   Lever posting pages carry the uploaded client logo and the full company name, Ashby pages carry the
   organisation's theme logo, name and public website, and Greenhouse boards sometimes carry a board logo.
2. The company's official website, but only a domain that is verified:
   * named by the employer: Ashby's ``publicWebsite``, a Greenhouse board's logo link, a link in the posting's own
     description, or the host of the employer's own application page (``apply.careers.microsoft.com`` names
     microsoft.com) when that domain is the company's name;
   * or Wikidata's "official website" for the entity whose name or alias is exactly the company's, that is a
     business, and whose domain agrees with the employer's own links (or, with no such links, is the company's name).
   From that site: the square app icons (apple-touch-icon, web-manifest icons, large PNG icons), then the logo file
   Wikidata records for the same entity (Wikimedia Commons renders it as PNG with its real colours and proportions),
   then the site's own favicon when it is large enough.
3. Otherwise nothing: the interface shows the company's initials. A wrong logo is worse than none.

Domains are never guessed from a name alone ("shield.com" is not Shield AI).

Every image is fetched over HTTPS from a public address (no private or loopback hosts), capped in size, decoded
with Pillow (blank or one-colour images are refused as broken) and re-encoded as PNG, so what is served is always a
plain raster image (never SVG or HTML). Results are cached under ``data/logos`` with an index. Successes are
refreshed after 30 days (a working logo is kept if the refresh fails); lookups that failed for a temporary reason
(timeouts, refusals, rate limits) are retried after 6 hours, and companies with no logo anywhere after 7 days.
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
from dataclasses import asdict, dataclass, field, fields
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

import httpx

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
# Wikimedia asks automated clients to say what they are (https://meta.wikimedia.org/wiki/User-Agent_policy).
BOT_UA = "InternPilot/0.3 (self-hosted internship tracker; company logo lookup)"
MAX_BYTES = 2_000_000
RETRY_FAILED_S = 7 * 86400
RETRY_TRANSIENT_S = 6 * 3600
REFRESH_S = 30 * 86400
RESOLVER = 3  # failures recorded by an older resolver are looked up again with the current sources
MIN_PX = 48  # smaller icons look blurred in a 40-48 px tile; initials read better
WIKIDATA = "https://www.wikidata.org/w/api.php"
SUFFIX = re.compile(r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|gmbh|plc|ag|sa|technologies|"
                    r"technology|labs?|group|holdings|website)\b\.?", re.I)
LEGAL = re.compile(r"\b(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|gmbh|plc|ag|"
                   r"technologies|technology|holdings)\b\.?", re.I)
# Hosts that are never a company's own website (job systems, aggregators, social networks, link shorteners).
NOT_COMPANY = re.compile(
    r"(greenhouse\.io|greenhouse\.com|lever\.co|ashbyhq\.com|ashbyprd\.com|workday|myworkdayjobs|myworkdaysite|"
    r"smartrecruiters|icims\.com|eightfold\.ai|oraclecloud\.com|successfactors|taleo\.net|ultipro\.com|ukg\.net|"
    r"paylocity\.com|bamboohr\.com|workable\.com|jobvite\.com|adp\.com|rippling\.com|breezy\.hr|applytojob\.com|"
    r"dayforcehcm\.com|recruitee\.com|teamtailor\.com|jazzhr\.com|phenompeople\.com|avature\.net|"
    r"linkedin\.com|twitter\.com|x\.com|facebook\.com|instagram\.com|youtube\.com|youtu\.be|glassdoor|indeed|"
    r"simplify\.jobs|handshake|wellfound|eeoc\.gov|dol\.gov|\.gov$|goo\.gl|bit\.ly|tinyurl|github\.com|"
    r"medium\.com|wikipedia\.org|cloudfront\.net|amazonaws\.com|azureedge\.net|e-verify|uscis|"
    r"googleusercontent\.com|gstatic\.com)", re.I)
# Wikidata classes that mean "a business": business, enterprise, company, public company, corporation, software,
# technology, semiconductor, electronics, automotive, aerospace, financial, investment, video game and
# biotechnology companies, startup, conglomerate, subsidiary, organization.
BUSINESS = {"Q4830453", "Q6881511", "Q783794", "Q891723", "Q167037", "Q1058914", "Q18388277", "Q2979960",
            "Q1331793", "Q786820", "Q936518", "Q650241", "Q837038", "Q210167", "Q2088357", "Q658255",
            "Q4182287", "Q219577", "Q1589009", "Q43229", "Q15911314", "Q2385804", "Q1616075", "Q11032",
            "Q507619", "Q1631111", "Q17377208", "Q5225895", "Q126793"}
BUSINESS_WORDS = re.compile(r"\b(company|companies|corporation|business|enterprise|manufacturer|maker|firm|startup|"
                            r"conglomerate|developer|provider|bank|fund|retailer|brand|subsidiary|laborator(y|ies)|"
                            r"studio|operator|platform|publisher)\b", re.I)


class Transient(Exception):
    """A lookup that may work later (timeout, refusal, rate limit)."""


def company_key(name: str) -> str:
    """Stable cache key shared by a company's name variations: 'Method, a GlobalLogic company' and 'method', or
    'NVIDIA Corporation' and 'NVIDIA', share one entry."""
    n = (name or "").lower()
    n = re.sub(r",?\s+an?\s+[\w\s.&-]+\s+company$", "", n)
    n = re.sub(r"\([^)]*\)", " ", n)
    # Only trailing legal words: "Capital Technology Group" must not become "Capital Group", another company.
    stripped = n
    while True:
        shorter = re.sub(rf"[\s,.]*(?:{LEGAL.pattern})[\s,.]*$", "", stripped, flags=re.I)
        if shorter == stripped:
            break
        stripped = shorter
    if re.search(r"[a-z0-9]", stripped):
        n = stripped
    n = re.sub(r"[^a-z0-9]+", "-", n).strip("-")
    return n[:80] or "unknown"


def _tokens(name: str) -> list[str]:
    n = re.sub(r",?\s+an?\s+[\w\s.&-]+\s+company$", "", (name or "").lower())
    n = SUFFIX.sub(" ", n)
    return [t for t in re.split(r"[^a-z0-9]+", n) if len(t) >= 2]


def _norm_name(name: str) -> str:
    return "".join(_tokens(name)) or re.sub(r"[^a-z0-9]", "", (name or "").lower())


def registrable(host: str) -> str:
    """example.com for www.jobs.example.com (and example.co.uk for careers.example.co.uk)."""
    parts = (host or "").lower().strip(".").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"co", "com", "ac", "org", "net", "gov", "edu"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _label(host: str) -> str:
    return registrable(host.lower().removeprefix("www.")).split(".")[0]


def domain_matches(domain: str, company: str) -> bool:
    """True when the domain's name part is the company's name (or its first words run together)."""
    label = _label(domain)
    toks = _tokens(company)
    if not toks:
        return False
    joined = ["".join(toks[:i]) for i in range(1, len(toks) + 1)]
    return label in joined or (len(toks[0]) >= 4 and label.startswith(toks[0]) and len(label) <= len(toks[0]) + 4)


def name_shaped(label: str, company: str) -> bool:
    """A domain label built from the company's own name: the name run together, its initials (gm for General
    Motors, sig for Susquehanna International Group) or one of its longer words (deere for John Deere)."""
    toks = _tokens(company)
    if domain_matches(label + ".com", company):
        return True
    words = [t for t in re.split(r"[^a-z0-9]+", (company or "").lower()) if t]  # initials keep "Group", "Inc"
    initials = {"".join(t[0] for t in toks), "".join(t[0] for t in words)}
    return len(toks) >= 2 and (label in initials or (len(label) >= 4 and label in toks))


_CAREERS_AFFIX = re.compile(r"^(?:careers?|jobs|join|work(?:at)?|apply|life(?:at)?)|(?:careers?|jobs|talent|recruiting|"
                            r"hiring|university|students?)$")


def employer_label(host: str, company: str) -> str | None:
    """The company's name part of an employer-run host: microsoft for apply.careers.microsoft.com, meta for
    metacareers.com, amazon for amazon.jobs; None when the host is not the company's own."""
    if not host or NOT_COMPANY.search(host):
        return None
    lab = _label(host)
    for cand in (lab, _CAREERS_AFFIX.sub("", lab)):
        if len(cand) >= 2 and domain_matches(f"{cand}.com", company):
            return cand
    return None


@dataclass
class LogoInfo:
    key: str
    ok: bool = False
    name: str | None = None           # the employer's own display name, when its board gives one
    file: str | None = None           # PNG under data/logos
    source: str | None = None         # lever | ashby | greenhouse | website | wikimedia
    domain: str | None = None         # the verified official domain the logo was taken from (or for)
    width: int = 0
    height: int = 0
    tile: str = "none"                # none (full-bleed square icon) | light | dark (wordmark needs a tile)
    fetched: float = field(default_factory=time.time)
    error: str | None = None
    transient: bool = False           # the last failure may go away (retried sooner)
    evidence: str | None = None       # why the domain is trusted: board | posting link | description | wikidata
    resolver: int = 1                 # RESOLVER version that produced this result

    @classmethod
    def load(cls, d: dict[str, Any]) -> LogoInfo:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


class LogoStore:
    def __init__(self, root: Path, fetch: Callable[[str], tuple[int, bytes, str]] | None = None,
                 allow_private: bool = False, wikidata: bool = True) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"
        self._fetch = fetch or self._http_get
        self.allow_private = allow_private
        self.use_wikidata = wikidata
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._sem = threading.BoundedSemaphore(4)
        try:
            raw = json.loads(self.index_path.read_text())
            self.index = {k: LogoInfo.load(v) for k, v in raw.items()}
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
                new = self._resolve(key, company, jobs)
            if not new.ok and info is not None and info.ok and self.path(info):
                # A refresh that failed keeps the working logo; it is tried again in a day.
                info.fetched = time.time() - REFRESH_S + 86400
                new = info
            with self._lock:
                self.index[key] = new
                self._save()
            return new

    def pending(self, companies: dict[str, list[dict[str, Any]]]) -> list[str]:
        """Companies with no fresh cached result (one name per cache key)."""
        out, keys = [], set()
        for c in companies:
            k = company_key(c)
            if k in keys:
                continue
            keys.add(k)
            if (i := self.index.get(k)) is None or self._stale(i):
                out.append(c)
        return out

    def warm(self, companies: dict[str, list[dict[str, Any]]], workers: int = 4) -> int:
        """Resolve every company that has no fresh result (a few at a time). Returns how many were resolved."""
        from concurrent.futures import ThreadPoolExecutor

        todo = self.pending(companies)
        merged: dict[str, list[dict[str, Any]]] = {}
        for c, js in companies.items():  # name variations share their postings' evidence
            merged.setdefault(company_key(c), []).extend(js)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="logos") as ex:
            list(ex.map(lambda c: self.get(c, merged.get(company_key(c), companies[c])), todo))
        return len(todo)

    def path(self, info: LogoInfo) -> Path | None:
        if not info.ok or not info.file:
            return None
        p = self.root / info.file
        return p if p.exists() else None

    def coverage(self, companies: list[str]) -> dict[str, Any]:
        """How many of these companies have a logo, by source (for Settings and the docs)."""
        keys = {company_key(c) for c in companies}
        ok = [self.index[k] for k in keys if k in self.index and self.path(self.index[k])]
        by: dict[str, int] = {}
        for i in ok:
            by[i.source or "?"] = by.get(i.source or "?", 0) + 1
        looked = sum(1 for k in keys if k in self.index)
        return {"companies": len(keys), "with_logo": len(ok), "looked_up": looked, "by_source": by}

    # ------------------------------------------------------------------ resolution
    def _stale(self, info: LogoInfo) -> bool:
        age = time.time() - info.fetched
        if info.ok:
            return age > REFRESH_S or not self.path(info)
        if info.resolver < RESOLVER:
            return True
        return age > (RETRY_TRANSIENT_S if info.transient else RETRY_FAILED_S)

    def _resolve(self, key: str, company: str, jobs: list[dict[str, Any]]) -> LogoInfo:
        info = LogoInfo(key=key)
        links = [j.get("apply_url") or j.get("url") or "" for j in jobs] + [j.get("url") or "" for j in jobs]
        if not any(u.startswith("https://") for u in links):
            info.error = "no employer job-board link"  # local fixtures and simulated portals: nothing to fetch
            return self._finish(info)
        websites: list[tuple[str, str]] = []     # (site url, evidence)
        candidates: list[tuple[str, str]] = []   # (image url, source)
        errors: list[tuple[str, bool]] = []      # (message, transient)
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
                errors.append((f"{type(e).__name__}: {e}"[:200], _is_transient(e)))
            if candidates and info.name:
                break
        name = info.name or company
        # The employer's own application site names its domain (apply.careers.microsoft.com -> microsoft.com).
        hints: set[str] = set()
        for u in dict.fromkeys(links):
            host = urlparse(u).hostname or ""
            lab = employer_label(host, name) or employer_label(host, company) if u.startswith("https://") else None
            if lab:
                hints.add(lab)
                websites.append((f"https://{registrable(host)}/", "posting link"))
        # Websites named in the posting itself, when the domain is the company's own name.
        for j in jobs[:5]:
            for link in re.findall(r"https?://[^\s\"'<>)]+", j.get("description") or ""):
                host = urlparse(link).hostname or ""
                if host and not NOT_COMPANY.search(host) and domain_matches(host, name):
                    websites.append((f"https://{host}/", "description"))
        # The verified employer directory (sources/employers.yaml) records each employer's own domain.
        dom = _directory_domain(name) or _directory_domain(company)
        if dom:
            websites.insert(0, (f"https://{dom}/", "employer directory"))
        hints |= {_label(urlparse(w).hostname or "") for w, _ in websites}
        strong = bool(hints)  # real domains the employer uses, not just job-system tenant names
        # Hints from job-system tenants (nvidia.wd5.myworkdayjobs.com) corroborate but never name a domain.
        for u in links:
            host = urlparse(u).hostname or ""
            m = re.match(r"([a-z0-9-]+)\.(?:wd\d+\.myworkdayjobs|eightfold\.ai|icims)", host)
            if m and domain_matches(f"{m.group(1)}.com", name):
                hints.add(m.group(1))
        # Board logos first, then the company's own square icon, then its recorded logo, then a large favicon.
        for url, source in candidates:
            if self._store_image(info, url, source):
                return self._finish(info)
        small: list[tuple[str, str, str]] = []
        tried: set[str] = set()

        def site_icons(sites: list[tuple[str, str]]) -> bool:
            for site, why in dict.fromkeys(sites):
                dom = registrable(urlparse(site).hostname or "")
                if dom in tried:
                    continue  # microsoft.com and www.microsoft.com are one site
                tried.add(dom)
                try:
                    big, little = self._site_icons(site)
                except Exception as e:  # noqa: BLE001
                    errors.append((f"{type(e).__name__}: {e}"[:200], _is_transient(e)))
                    if isinstance(e, (httpx.TimeoutException, httpx.NetworkError)):
                        continue  # the site is unreachable now: its other addresses would only time out too
                    big, little = [urljoin(site, "/apple-touch-icon.png")], [urljoin(site, "/favicon.ico")]
                for url in big:
                    if self._store_image(info, url, "website", domain=urlparse(site).hostname, evidence=why,
                                         square=True):
                        return True
                small.extend((u, site, why) for u in big + little)
            return False

        if site_icons(websites):
            return self._finish(info)
        # Only now Wikidata: the official website and the logo it records for the verified entity.
        if self.use_wikidata:
            try:
                wd = self._wikidata(name, hints, strong)
            except Exception as e:  # noqa: BLE001
                wd = None
                errors.append((f"wikidata: {type(e).__name__}: {e}"[:200], _is_transient(e)))
            if wd:
                site, icon_file, logo_file, label = wd
                if not info.name and label and company == company.lower() and " " not in company:
                    info.name = label
                if site_icons([(site, "wikidata")]):
                    return self._finish(info)
                for url in (_commons_url(icon_file), _commons_url(logo_file)):  # square icon, then the full logo
                    if url and self._store_image(info, url, "wikimedia", domain=urlparse(site).hostname,
                                                 evidence="wikidata"):
                        return self._finish(info)
        for url, site, why in small:
            if self._store_image(info, url, "website", domain=urlparse(site).hostname, evidence=why):
                return self._finish(info)
        info.ok = False
        transient = [m for m, t in errors if t] or (["a logo source asked to wait (rate limit)"] if info.transient else [])
        info.transient = bool(transient)
        info.error = (transient or [m for m, _ in errors] or ["no logo published by the employer"])[0]
        return self._finish(info)

    def _finish(self, info: LogoInfo) -> LogoInfo:
        info.fetched = time.time()
        info.resolver = RESOLVER
        return info

    def _page(self, url: str) -> str:
        status, body, _ = self._fetch(url)
        if status != 200:
            raise (Transient if status in (403, 408, 429) or status >= 500 else ValueError)(f"HTTP {status}")
        return body.decode("utf-8", "replace")

    _wiki_lock = threading.Lock()
    _wiki_last = 0.0
    _wiki_blocked_until = 0.0
    _last_retry_after = 0.0
    WIKI_GAP_S = 2.0

    def _wiki_fetch(self, url: str) -> tuple[int, bytes, str]:
        """Wikimedia requests one at a time, at most one every 2 s. A rate limit is respected: a short Retry-After is
        waited out once; a long one pauses every Wikimedia lookup until it has passed (the company is retried
        later, as a temporary failure)."""
        real = self._fetch == self._http_get  # injected test fetchers are not slowed down
        if real and time.time() < LogoStore._wiki_blocked_until:
            raise Transient("Wikimedia asked to wait (rate limit)")
        status, body, ctype = 0, b"", ""
        for attempt in range(2):
            if real:
                with LogoStore._wiki_lock:
                    wait = LogoStore._wiki_last + self.WIKI_GAP_S - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    LogoStore._wiki_last = time.monotonic()
            status, body, ctype = self._fetch(url)
            if status != 429 or not real:
                return status, body, ctype
            retry = self._last_retry_after or 30.0
            if attempt == 1 or retry > 120:
                LogoStore._wiki_blocked_until = time.time() + max(retry, 60)
                break
            time.sleep(retry)  # a short wait is waited out: lookups run in the background
        return status, body, ctype

    def _json(self, url: str) -> Any:
        status, body, _ = self._wiki_fetch(url) if "wiki" in (urlparse(url).hostname or "") else self._fetch(url)
        if status != 200:
            raise (Transient if status in (403, 408, 429) or status >= 500 else ValueError)(f"HTTP {status}")
        try:
            return json.loads(body)
        except ValueError as e:
            raise Transient("not JSON (rate limited?)") from e

    # ------------------------------------------------------------------ job boards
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

    def _from_ashby(self, url: str, info: LogoInfo, out: list[tuple[str, str]],
                    websites: list[tuple[str, str]]) -> None:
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
            websites.append((w.group(1), "board"))

    def _from_greenhouse(self, url: str, info: LogoInfo, out: list[tuple[str, str]],
                         websites: list[tuple[str, str]]) -> None:
        token = self._greenhouse_token(url)
        h = self._page(url)
        m = re.search(r'"logo"\s*:\s*\{\s*"href"\s*:\s*(null|"[^"]*")\s*,\s*"url"\s*:\s*(null|"[^"]*")', h)
        if m:
            href, img = (json.loads(x) for x in m.groups())
            if img and img.startswith("https://"):
                out.append((img, "greenhouse"))
            if href and href.startswith("http"):
                websites.append((href, "board"))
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

    # ------------------------------------------------------------------ Wikidata
    def _wikidata(self, company: str, hints: set[str],
                  strong: bool = True) -> tuple[str, str | None, str | None, str] | None:
        """(official website, Commons icon file, Commons logo file, label) for the business whose name or alias is
        exactly the company's, when its domain agrees with the employer's own links (or, with none, is the
        company's name). Small requests only: a name search, the candidates' names, then four of the best
        candidate's current statements (instance of, official website, small logo or icon, logo image)."""
        want = _norm_name(company)
        if len(want) < 2:
            return None
        found = self._json(WIKIDATA + "?" + urlencode({"action": "wbsearchentities", "search": company[:80],
                                                       "language": "en", "type": "item", "limit": 7,
                                                       "format": "json"}))
        results = [x for x in found.get("search", []) if re.fullmatch(r"Q\d+", str(x.get("id")))]
        if not results:
            return None
        named: dict[str, tuple[bool, str, str, int]] = {}  # qid -> (exact, label, description, rank)
        for i, x in enumerate(results):  # the search already gives each hit's label, description and matched name
            if any(_norm_name(n) == want for n in (x.get("label"), (x.get("match") or {}).get("text")) if n):
                named[x["id"]] = (True, x.get("label") or "", x.get("description") or "", -i)
        if not named:
            # Aliases and longer names ("Meta Platforms") need the candidates' full name lists.
            ids = [x["id"] for x in results]
            ents = self._json(WIKIDATA + "?" + urlencode({"action": "wbgetentities", "ids": "|".join(ids[:7]),
                                                          "props": "labels|aliases|descriptions|sitelinks/urls",
                                                          "languages": "en", "format": "json"})).get("entities", {})
            for qid in ids:
                e = ents.get(qid) or {}
                label = ((e.get("labels") or {}).get("en") or {}).get("value", "")
                names = [label] + [a.get("value", "") for a in (e.get("aliases") or {}).get("en", [])]
                exact = any(_norm_name(n) == want for n in names if n)
                # "Meta" may be "Meta Platforms" only when the employer's own links already point at its domain.
                prefix = bool(hints) and any(_norm_name(n).startswith(want) for n in names if n)
                if exact or prefix:
                    desc = ((e.get("descriptions") or {}).get("en") or {}).get("value", "")
                    named[qid] = (exact, label, desc, len(e.get("sitelinks") or {}))
        if not named:
            return None
        facts: dict[str, dict[str, set[str]]] = {}
        for qid in sorted(named, key=lambda q: -named[q][3])[:2]:
            f = facts.setdefault(qid, {})
            for prop, key in (("P31", "p31"), ("P856", "site"), ("P8972", "icon"), ("P154", "logo")):
                if key == "p31" and BUSINESS_WORDS.search(named[qid][2]):
                    f[key] = set()  # its description already says it is a business
                    continue
                got = self._json(WIKIDATA + "?" + urlencode({"action": "wbgetclaims", "entity": qid,
                                                             "property": prop, "format": "json"}))
                f[key] = _current_values((got.get("claims") or {}).get(prop, []))
                if key == "p31" and not (f[key] & BUSINESS or BUSINESS_WORDS.search(named[qid][2])):
                    break  # not a business: its other statements are not needed
                if key == "site" and not f[key]:
                    break
        best: tuple[int, str, str | None, str | None, str] | None = None
        for qid, (exact, label, desc, links) in named.items():
            fq = facts.get(qid)
            if not fq or not (fq.get("p31", set()) & BUSINESS or BUSINESS_WORDS.search(desc)):
                continue
            for site in sorted(fq.get("site", set()), key=len):
                host = urlparse(site).hostname or ""
                lab = _label(host)
                if not site.startswith("http") or not host:
                    continue
                tld = host.rsplit(".", 1)[-1]
                if len(tld) > 3 and (tld in hints or tld == want):
                    lab = tld  # a brand's own top-level domain: about.google is Google's
                if lab in hints:
                    pass  # the employer's own links (or its job-system tenant) point at this domain
                elif strong:
                    continue  # the employer's own links point at another domain: not this entity
                elif not exact or not (name_shaped(lab, company) or lab == want):
                    continue  # only the exact name, and a domain made from that name
                if best is None or links > best[0]:
                    best = (links, f"https://{host}/", min(fq.get("icon", set()), default=None),
                            min(fq.get("logo", set()), default=None), label)
                break
        return best[1:] if best else None

    # ------------------------------------------------------------------ the official website
    def _site_icons(self, site: str) -> tuple[list[str], list[str]]:
        """(square app icons of 96 px or more, smaller icons and the favicon) the site publishes."""
        h = self._page(site)
        icons: list[tuple[int, str]] = []
        for tag in re.findall(r"<link\b[^>]*>", h, re.I):
            rm = re.search(r'rel=["\']([^"\']+)', tag, re.I)
            rel = rm.group(1).lower() if rm else ""
            href = re.search(r'href=["\']([^"\']+)', tag, re.I)
            if not href:
                continue
            u = urljoin(site, unescape(href.group(1)))
            if "manifest" in rel:
                icons += self._manifest_icons(u)
                continue
            if "icon" not in rel or "mask" in rel:
                continue
            if u.lower().split("?")[0].endswith(".svg"):
                continue
            sizes = re.search(r'sizes=["\'](\d+)x\d+', tag, re.I)
            px = int(sizes.group(1)) if sizes else (180 if "apple-touch" in rel else 32)
            icons.append((px, u))
        icons.sort(reverse=True)
        big = [u for px, u in icons if px >= 96] + [urljoin(site, "/apple-touch-icon.png")]
        little = [u for px, u in icons if MIN_PX <= px < 96] + [urljoin(site, "/favicon.ico")]
        return list(dict.fromkeys(big)), list(dict.fromkeys(little))

    def _manifest_icons(self, url: str) -> list[tuple[int, str]]:
        try:
            data = self._json(url)
        except Exception:  # noqa: BLE001 - a missing manifest is normal
            return []
        out = []
        for ic in (data.get("icons") or [])[:12] if isinstance(data, dict) else []:
            src, sizes = ic.get("src") or "", str(ic.get("sizes") or "")
            m = re.match(r"(\d+)x\d+", sizes)
            if src and not src.lower().split("?")[0].endswith(".svg") and m:
                out.append((int(m.group(1)), urljoin(url, src)))
        return out

    def _store_image(self, info: LogoInfo, url: str, source: str, domain: str | None = None,
                     evidence: str | None = None, square: bool = False) -> bool:
        try:
            status, body, ctype = (self._wiki_fetch(url) if "wiki" in (urlparse(url).hostname or "")
                                   else self._fetch(url))
        except Exception as e:  # noqa: BLE001
            info.transient = info.transient or _is_transient(e)
            return False
        if status in (429, 503) or (source == "wikimedia" and status >= 500):
            info.transient = True  # rate-limited or down for now: try this company again in hours, not a week
        if status != 200 or not body or "svg" in ctype or "html" in ctype:
            return False
        try:
            from PIL import Image

            src = Image.open(io.BytesIO(body))
            if getattr(src, "format", "") == "ICO":  # the largest image in a favicon file
                sizes = sorted(src.ico.sizes(), reverse=True)  # type: ignore[attr-defined]
                if sizes:
                    src.size = sizes[0]  # type: ignore[misc]
            src.load()
        except Exception:  # noqa: BLE001 - not an image we can decode
            return False
        if min(src.width, src.height) < (96 if square else MIN_PX):
            return False  # a small "app icon" waits until the recorded logo has been tried
        im = src.convert("RGBA")
        if _blank(im):
            return False  # a placeholder or broken image: one colour or fully transparent
        im.thumbnail((256, 256))
        ratio = im.width / im.height
        if square and not (0.8 <= ratio <= 1.25):
            return False  # an "app icon" that is really a banner; the recorded logo fits better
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
        info.width, info.height, info.tile, info.error, info.transient = im.width, im.height, tile, None, False
        info.evidence = evidence or "board"
        return True

    def _save(self) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: asdict(v) for k, v in self.index.items()}, indent=1))
        tmp.replace(self.index_path)

    # ------------------------------------------------------------------ network
    def _http_get(self, url: str) -> tuple[int, bytes, str]:
        for _ in range(5):  # follow redirects ourselves so every hop is checked
            p = urlparse(url)
            if p.scheme != "https" and not self.allow_private:
                raise ValueError("https only")
            if not self.allow_private and not _public_host(p.hostname or ""):
                raise ValueError("not a public host")
            ua = BOT_UA if re.search(r"(^|\.)(wikidata|wikimedia|wikipedia)\.org$", p.hostname or "") else UA
            with httpx.stream("GET", url, headers={"User-Agent": ua, "Accept": "*/*"},
                              timeout=httpx.Timeout(6.0, connect=4.0),
                              follow_redirects=False) as r:
                if r.status_code == 429:
                    try:
                        self._last_retry_after = float(r.headers.get("retry-after") or 0)
                    except ValueError:
                        self._last_retry_after = 0.0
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


def _directory_domain(company: str) -> str:
    """The employer's own domain from the verified directory, or ""."""
    try:
        from .models import norm_company
        from .sources import directory

        canon = norm_company(directory.canonical(company))
        for e in directory.load():
            if e.domain and norm_company(e.name) == canon:
                return e.domain.lower().removeprefix("www.")
    except Exception:  # noqa: BLE001 - the directory is a hint; logos work without it
        return ""
    return ""


def _commons_url(file: str | None) -> str | None:
    """A PNG rendering of a Commons file (500 px is one of Wikimedia's standard thumbnail widths)."""
    if not file:
        return None
    return "https://commons.wikimedia.org/w/index.php?" + urlencode({"title": f"Special:FilePath/{file}", "width": 500})


def _current_values(claims: list[dict]) -> set[str]:
    """A Wikidata statement's current values: preferred ones, else those without an end date (P582); never
    deprecated ones. Item values become their id (Q...), files and URLs stay strings."""
    live = [c for c in claims if c.get("rank") != "deprecated"]
    pick = [c for c in live if c.get("rank") == "preferred"] or \
        [c for c in live if "P582" not in (c.get("qualifiers") or {})]
    out: set[str] = set()
    for c in pick:
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            out.add(v["id"])
        elif isinstance(v, str):
            out.add(v)
    return out


def _is_transient(e: BaseException) -> bool:
    return isinstance(e, (Transient, httpx.TimeoutException, httpx.NetworkError, OSError))


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def _blank(im: Any) -> bool:
    """True for an image with nothing to show: (almost) fully transparent, or a single flat colour."""
    small = im.copy()
    small.thumbnail((32, 32))
    raw = small.tobytes()
    px = [raw[i:i + 4] for i in range(0, len(raw), 4) if raw[i + 3] > 32]
    if len(px) < 0.02 * small.width * small.height:
        return True
    lo = [min(p[i] for p in px) for i in range(3)]
    hi = [max(p[i] for p in px) for i in range(3)]
    opaque_all = len(px) == small.width * small.height
    return opaque_all and max(h - lo_ for h, lo_ in zip(hi, lo, strict=True)) < 6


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
