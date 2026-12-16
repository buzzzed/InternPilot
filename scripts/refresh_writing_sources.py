"""Refresh public writing context from reviewed official URLs. Run from the repo root with python -m scripts.refresh_writing_sources."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from internpilot.security import sanitize_untrusted
from internpilot.sources import directory

TARGET = Path(__file__).resolve().parents[1] / "internpilot/knowledge/engineering_sources.json"
# Fixed public pages only. No profile, job URLs, form text, identity or model calls in this process.
PAGES = {
    "NVIDIA": ["https://developer.nvidia.com/blog/", "https://docs.nvidia.com/deeplearning/tensorrt/latest/"],
    "Google": ["https://research.google/blog/", "https://docs.cloud.google.com/architecture/framework"],
    "Microsoft": ["https://www.microsoft.com/en-us/research/blog/", "https://learn.microsoft.com/en-us/agent-framework/overview/"],
    "SpaceX": ["https://www.spacex.com/vehicles/falcon-9/", "https://www.spacex.com/mission/"],
    "Jane Street": ["https://www.janestreet.com/tech-talks/"],
    "Amazon": ["https://aws.amazon.com/blogs/architecture/"],
    "Cloudflare": ["https://blog.cloudflare.com/"],
    "Apple": ["https://developer.apple.com/machine-learning/"],
    "Stripe": ["https://stripe.dev/blog/topic/engineering"],
    "AMD": ["https://rocm.docs.amd.com/en/latest/about/what-is-rocm.html"],
    "Boeing": ["https://www.boeing.com/innovation"],
}


class Headings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headings: list[str] = []
        self.capture = False

    def handle_starttag(self, tag, attrs):
        if tag in {"title", "h1", "h2", "h3"}:
            self.capture = True
        if tag == "meta" and dict(attrs).get("name") == "description":
            self.headings.append(dict(attrs).get("content") or "")

    def handle_data(self, data):
        if self.capture:
            self.headings.append(data)

    def handle_endtag(self, tag):
        if tag in {"title", "h1", "h2", "h3"}:
            self.capture = False


def extract(html: str) -> list[str]:
    parser = Headings()
    parser.feed(html)
    terms: set[str] = set()
    for line in parser.headings:
        clean, flags = sanitize_untrusted(line, 500)
        if flags:
            continue
        words = re.findall(r"[a-z][a-z+-]{2,}", clean.lower())
        terms.update(w for w in words if len(w) < 28)
    return sorted(terms)


def fetch(url: str) -> list[str]:
    with httpx.stream("GET", url, timeout=8, follow_redirects=False, trust_env=False) as response:
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", ""):
            return []
        buf = bytearray()
        for chunk in response.iter_bytes():
            buf.extend(chunk)
            if len(buf) >= 2_000_000:
                break
        return extract(buf.decode("utf-8", errors="ignore"))


def main() -> None:
    domains = {e.name: e.domain for e in directory.load()}
    data = json.loads(TARGET.read_text()) if TARGET.exists() else {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {}
        for name, urls in PAGES.items():
            for url in urls:
                host = urlsplit(url).hostname or ""
                if urlsplit(url).scheme != "https" or not (
                        ("." + host).endswith("." + domains[name]) or (name, host) in {("Google", "research.google"), ("Stripe", "stripe.dev")}):
                    raise ValueError(url)
                tasks[name, url] = pool.submit(fetch, url)
        for (name, url), task in tasks.items():
            try:
                terms = task.result()
            except httpx.HTTPError as exc:
                print(name, url, type(exc).__name__)
                continue
            print(name, len(terms))
            if terms:
                data.setdefault(name, {})[url] = terms
    if data:
        compact = {name: {url: " ".join(values) if isinstance(values, list) else values
                          for url, values in pages.items() if url in PAGES.get(name, [])}
                   for name, pages in data.items() if name in PAGES}
        TARGET.write_text(json.dumps(compact, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
