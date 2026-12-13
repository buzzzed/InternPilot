"""Link previews and indexing: crawlers get route-specific metadata without JavaScript or a session."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from internpilot.gateway import meta, server

INDEX = (Path(__file__).parents[1] / "web" / "index.html").read_text()
BASE = "https://beta.example.org"


@pytest.fixture()
def crawler(tmp_path, monkeypatch) -> TestClient:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(INDEX)
    (dist / "og.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 64)
    monkeypatch.setattr(server, "DIST", dist)
    app = server.create_app(tmp_path / "root", "k" * 48, BASE, start_background=False)
    return TestClient(app, base_url=BASE)  # no cookie: a crawler or a link unfurler


def head(html: str, prop: str) -> str | None:
    m = re.search(rf'<meta (?:property|name)="{re.escape(prop)}" content="([^"]*)"', html)
    return m[1] if m else None


def test_homepage_has_complete_open_graph_and_twitter_tags(crawler):
    r = crawler.get("/")
    assert r.status_code == 200 and "X-Robots-Tag" not in r.headers
    h = r.text
    assert h.count("<title>") == 1 and "Engineering internship search" in h
    assert f'<link rel="canonical" href="{BASE}/" />' in h
    assert head(h, "robots") == "index, follow"
    assert head(h, "og:url") == f"{BASE}/" and head(h, "og:type") == "website"
    assert head(h, "og:image") == f"{BASE}/og.jpg"
    assert head(h, "og:image:width") == "1200" and head(h, "og:image:height") == "630"
    assert head(h, "twitter:card") == "summary_large_image" and head(h, "twitter:image") == f"{BASE}/og.jpg"
    for tag in ("og:title", "og:description", "og:image:alt", "twitter:title", "twitter:description"):
        assert head(h, tag), tag


def test_each_public_route_gets_its_own_metadata_and_aliases_share_a_canonical(crawler):
    waitlist, alias = crawler.get("/waitlist").text, crawler.get("/request-access").text
    assert "<title>Request access | InternPilot</title>" in waitlist
    assert f'<link rel="canonical" href="{BASE}/waitlist" />' in alias
    login = crawler.get("/login")
    assert "<title>Sign in | InternPilot</title>" in login.text
    assert head(login.text, "robots") == "noindex, nofollow" and "canonical" not in login.text
    assert head(login.text, "og:image") == f"{BASE}/og.jpg"  # a shared sign-in link still previews well


@pytest.mark.parametrize("path", ["/explore", "/applications", "/admin", "/settings/email", "/no-such-page"])
def test_private_and_unknown_pages_are_never_indexed(crawler, path):
    r = crawler.get(path)
    assert r.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert head(r.text, "robots") == "noindex, nofollow"
    assert "og:" not in r.text and "canonical" not in r.text


def test_preview_image_robots_and_sitemap_are_public(crawler):
    img = crawler.get("/og.jpg")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    for path in ("/og.jpg", "/", "/robots.txt"):  # unfurlers and link checkers often send HEAD first
        assert crawler.head(path).status_code == 200, path
    assert crawler.head("/explore").headers["X-Robots-Tag"] == "noindex, nofollow"
    robots = crawler.get("/robots.txt").text
    assert "Disallow: /api/" in robots and "Disallow: /gw/" in robots and f"Sitemap: {BASE}/sitemap.xml" in robots
    sitemap = crawler.get("/sitemap.xml")
    assert sitemap.headers["content-type"].startswith("application/xml")
    assert f"<loc>{BASE}/</loc>" in sitemap.text and "/login" not in sitemap.text


def test_metadata_is_escaped_and_the_default_block_is_replaced_once():
    out = meta.render(INDEX, "/", 'https://x.test/"><script>')
    assert "<script>" not in out.split("<body>")[0].replace('<script type="module"', "")
    assert out.count(meta.START) == 1 and out.count("<title>") == 1
