"""Route-specific metadata for the single-page app, rendered on the server so link previews and crawlers (which
do not run JavaScript) see the right title, description, canonical URL, Open Graph and Twitter Card tags.

Only the public pages are indexable. Every other path (the signed-in app, admin, unknown routes) gets
`noindex, nofollow` both in the page and as an `X-Robots-Tag` header.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

SITE = "InternPilot"
OG_IMAGE = "/og.jpg"  # 1200x630, web/public/og.jpg (source: docs/brand/og-image.html)
OG_ALT = "InternPilot — Your next move. Engineering internships that fit your projects. A vermilion arrow points up and right."
START, END = "<!-- meta:start -->", "<!-- meta:end -->"


@dataclass(frozen=True)
class Page:
    title: str
    description: str
    index: bool
    path: str = ""  # canonical path; aliases (/request-access, /invite) point at their main route


HOME = Page("InternPilot | Engineering internship search and application tracker",
            "Find engineering internships matched to your projects and skills. Prepare applications, review answers "
            "and track replies in one place. Invitation-only beta.", True, "/")
PAGES: dict[str, Page] = {
    "/": HOME,
    "/waitlist": Page("Request access | InternPilot",
                      "InternPilot is an invitation-only beta for engineering students. Join the waitlist and we will "
                      "email you when a place opens.", True, "/waitlist"),
    "/login": Page("Sign in | InternPilot", "Sign in to your InternPilot account.", False, "/login"),
    "/join": Page("Accept your invitation | InternPilot",
                  "Create your InternPilot account with the invitation you were sent.", False, "/join"),
    "/forgot": Page("Reset your password | InternPilot", "Reset the password for your InternPilot account.", False,
                    "/forgot"),
}
PAGES["/request-access"] = PAGES["/waitlist"]
PAGES["/invite"] = PAGES["/join"]
PRIVATE = Page("InternPilot", "InternPilot, the engineering internship search and application tracker.", False)


def page_for(path: str) -> Page:
    return PAGES.get("/" + path.strip("/"), PRIVATE)


def tags(path: str, base_url: str) -> str:
    """The <head> tags for a path. `base_url` is the public origin (no trailing slash), or "" when unknown."""
    p = page_for(path)
    e = html.escape
    out = [f"<title>{e(p.title)}</title>",
           f'<meta name="description" content="{e(p.description)}" />',
           f'<meta name="robots" content="{"index, follow" if p.index else "noindex, nofollow"}" />']
    if p is PRIVATE:
        return "\n    ".join(out)
    url, image = base_url + p.path, base_url + OG_IMAGE
    if base_url and p.index:
        out.append(f'<link rel="canonical" href="{e(url)}" />')
    if base_url:
        out.append(f'<meta property="og:url" content="{e(url)}" />')
    out += [f'<meta property="og:site_name" content="{SITE}" />',
            '<meta property="og:type" content="website" />',
            '<meta property="og:locale" content="en_US" />',
            f'<meta property="og:title" content="{e(p.title)}" />',
            f'<meta property="og:description" content="{e(p.description)}" />',
            f'<meta property="og:image" content="{e(image)}" />',
            '<meta property="og:image:type" content="image/jpeg" />',
            '<meta property="og:image:width" content="1200" />',
            '<meta property="og:image:height" content="630" />',
            f'<meta property="og:image:alt" content="{e(OG_ALT)}" />',
            '<meta name="twitter:card" content="summary_large_image" />',
            f'<meta name="twitter:title" content="{e(p.title)}" />',
            f'<meta name="twitter:description" content="{e(p.description)}" />',
            f'<meta name="twitter:image" content="{e(image)}" />',
            f'<meta name="twitter:image:alt" content="{e(OG_ALT)}" />']
    return "\n    ".join(out)


def render(index_html: str, path: str, base_url: str) -> str:
    """index.html with its default metadata block replaced by the tags for `path`."""
    block = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not block.search(index_html):
        return index_html
    return block.sub(lambda _: f"{START}\n    {tags(path, base_url)}\n    {END}", index_html, count=1)


def robots_txt(base_url: str) -> str:
    lines = ["User-agent: *", "Allow: /$", "Allow: /waitlist", "Allow: /og.jpg", "Allow: /favicon.svg",
             "Allow: /assets/", "Disallow: /api/", "Disallow: /gw/"]
    if base_url:
        lines.append(f"Sitemap: {base_url}/sitemap.xml")
    return "\n".join(lines) + "\n"


def sitemap_xml(base_url: str) -> str:
    urls = "".join(f"<url><loc>{html.escape(base_url + p)}</loc></url>" for p in ("/", "/waitlist"))
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n')
