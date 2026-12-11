"""Company logos: taken only from employer-controlled sources, re-encoded as PNG, cached (failures too), served to
the dashboard and the extension, and never guessed."""
import io
import json

import pytest
from conftest import dashboard_client
from PIL import Image

from internpilot.logos import LogoStore, company_key, display_name, domain_matches, employer_label, name_shaped
from internpilot.models import Job

pytestmark = pytest.mark.timeout(60)


def png(w=128, h=128, color=(20, 120, 200, 255), mark=True):
    """A small logo: a coloured field with a mark on it (a flat single colour counts as a broken image)."""
    from PIL import ImageDraw

    im = Image.new("RGBA", (w, h), color)
    if mark:
        inv = tuple(int(c * 0.8) for c in color[:3]) + (255,)
        ImageDraw.Draw(im).rectangle([w // 4, h // 4, w * 3 // 4, h * 3 // 4], fill=inv)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class FakeWeb:
    def __init__(self, pages):
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url):
        self.calls.append(url)
        if url in self.pages:
            body, ctype = self.pages[url]
            return 200, body if isinstance(body, bytes) else body.encode(), ctype
        return 404, b"", "text/html"


LEVER = "https://jobs.lever.co/acme/1111"
LEVER_HTML = ('<html><script>{"hiringOrganization":{"@type":"Organization","name":"Acme Robotics",'
              '"logo":"https://cdn.lever.co/acme-logo.png"}}</script></html>')


def test_company_key_and_names():
    assert company_key("Method, a GlobalLogic company") == company_key("method") == "method"
    assert company_key("NVIDIA Corporation") == company_key("NVIDIA") == "nvidia"
    assert company_key("Acme Technologies, Inc.") == company_key("Acme") == "acme"
    assert company_key("Capital Technology Group") != company_key("Capital Group")
    assert company_key("Palantir Technologies") == company_key("palantir")
    assert employer_label("apply.careers.microsoft.com", "Microsoft") == "microsoft"
    assert employer_label("www.metacareers.com", "Meta") == "meta" and employer_label("amazon.jobs", "Amazon") == "amazon"
    assert employer_label("nvidia.wd5.myworkdayjobs.com", "NVIDIA") is None  # a job system, not the employer's site
    assert employer_label("careers.example.com", "Acme") is None
    assert domain_matches("www.shield.ai", "Shield AI") and domain_matches("acmerobotics.com", "Acme Robotics")
    assert not domain_matches("ai.com", "Shield AI") and not domain_matches("shieldmaker-industries.com", "Shield AI")
    assert not domain_matches("example.com", "Acme Robotics")


def test_lever_logo_and_name_are_cached(tmp_path):
    web = FakeWeb({LEVER: (LEVER_HTML, "text/html"), "https://cdn.lever.co/acme-logo.png": (png(), "image/png")})
    st = LogoStore(tmp_path, fetch=web)
    info = st.get("acme", [{"apply_url": LEVER}])
    assert info.ok and info.source == "lever" and info.name == "Acme Robotics" and info.tile == "none"
    assert Image.open(st.path(info)).format == "PNG"
    n = len(web.calls)
    assert LogoStore(tmp_path, fetch=web).get("acme", [{"apply_url": LEVER}]).ok  # from the index, no network
    assert len(web.calls) == n
    assert display_name("acme", info) == "Acme Robotics" and display_name("Acme Inc", info) == "Acme Inc"


def test_wide_wordmark_gets_a_tile_and_tiny_or_svg_images_are_refused(tmp_path):
    web = FakeWeb({LEVER: ('{"logo":"https://cdn.lever.co/wide.png"}', "text/html"),
                   "https://cdn.lever.co/wide.png": (png(240, 60, (255, 255, 255, 255)), "image/png")})
    assert LogoStore(tmp_path / "a", fetch=web).get("acme", [{"apply_url": LEVER}]).tile == "dark"
    for body, ctype in ((png(24, 24), "image/png"), (b"<svg onload=alert(1)></svg>", "image/svg+xml"),
                        (b"<html>not an image</html>", "image/png"), (png(mark=False), "image/x-flat"),
                        (png(color=(0, 0, 0, 0), mark=False), "image/x-clear")):
        web = FakeWeb({LEVER: ('{"logo":"https://cdn.lever.co/x.png"}', "text/html"),
                       "https://cdn.lever.co/x.png": (body, ctype)})
        info = LogoStore(tmp_path / ctype.replace("/", "_") / str(len(body)), fetch=web).get(
            "acme", [{"apply_url": LEVER}])
        assert not info.ok and info.file is None


def test_no_logo_is_remembered_and_domains_are_never_guessed(tmp_path):
    web = FakeWeb({})
    st = LogoStore(tmp_path, fetch=web)
    job = {"apply_url": "https://job-boards.greenhouse.io/shield/jobs/1",
           "description": "Learn more at https://www.example-partner.com and https://shield.ai/careers"}
    info = st.get("Shield", [job])
    assert not info.ok
    assert not any("shield.com" in u or "example-partner" in u for u in web.calls)
    n = len(web.calls)
    assert not st.get("Shield", [job]).ok and len(web.calls) == n  # the failure is cached (retried after a week)


def test_local_postings_never_touch_the_network(tmp_path):
    web = FakeWeb({})
    assert not LogoStore(tmp_path, fetch=web).get("Sim", [{"apply_url": "http://127.0.0.1:9/apply/1",
                                                           "description": "https://sim.com"}]).ok
    assert web.calls == []


def test_real_fetcher_refuses_private_hosts_and_plain_http(tmp_path):
    st = LogoStore(tmp_path)
    for url in ("http://example.com/x.png", "https://127.0.0.1/x.png", "https://localhost/x.png"):
        with pytest.raises(ValueError):
            st._http_get(url)


def test_logo_endpoints_for_dashboard_and_extension(container):
    from test_extension import ext_client

    c = container
    c.db.save_job(Job(source="lever:acme", external_id="1111", company="acme", title="Software Intern",
                      apply_url=LEVER, url=LEVER))
    web = FakeWeb({LEVER: (LEVER_HTML, "text/html"), "https://cdn.lever.co/acme-logo.png": (png(), "image/png")})
    api = dashboard_client(c, logo_fetch=web)
    first = api.get("/api/logos").json()
    assert "acme" in first["companies"]
    import time
    for _ in range(50):  # resolved in the background
        out = api.get("/api/logos").json()
        if out["pending"] == 0 and out["companies"]["acme"]["logo"]:
            break
        time.sleep(0.1)
    acme = out["companies"]["acme"]
    assert acme["name"] == "Acme Robotics" and acme["tile"] == "none"
    r = api.get(acme["logo"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert api.get("/api/logos/nobody.png").status_code == 404
    assert api.get("/api/logos/..%2F..%2Fconfig.png").status_code == 404
    # The extension's token reaches the logos (for the side panel) but nothing near them.
    ext = ext_client(c)
    assert ext.get("/api/logos").status_code == 200
    assert ext.get(acme["logo"]).status_code == 200
    assert ext.get("/api/logo").status_code == 403
    assert json.loads((c.settings.data_path / "logos" / "index.json").read_text())["acme"]["ok"] is True


# --------------------------------------------------------------------------- verified domains beyond job boards
WD = "https://www.wikidata.org/w/api.php?"


def wikidata_pages(name, qid, site, icon=None, logo=None, p31="Q4830453", alias=None):
    """Fake Wikidata answers for one entity (name search, names, four statements)."""
    from urllib.parse import urlencode

    def claim(prop, value, item=False):
        v = {"id": value} if item else value
        return {"claims": {prop: [{"rank": "normal", "mainsnak": {"datavalue": {"value": v}}}] if value else []}}

    def q(**kw):
        return WD + urlencode(kw)

    ent = {"labels": {"en": {"value": name}}, "aliases": {"en": [{"value": alias}] if alias else []},
           "descriptions": {"en": {"value": "made-up company"}}, "sitelinks": {"enwiki": {}}}
    pages = {
        q(action="wbsearchentities", search=alias or name, language="en", type="item", limit=7, format="json"):
            (json.dumps({"search": [{"id": qid}]}), "application/json"),
        q(action="wbgetentities", ids=qid, props="labels|aliases|descriptions|sitelinks/urls", languages="en",
          format="json"): (json.dumps({"entities": {qid: ent}}), "application/json"),
    }
    for prop, val, item in (("P31", p31, True), ("P856", site, False), ("P8972", icon, False), ("P154", logo, False)):
        pages[q(action="wbgetclaims", entity=qid, property=prop, format="json")] = (
            json.dumps(claim(prop, val, item)), "application/json")
    return pages


def commons(file):
    from urllib.parse import urlencode
    return "https://commons.wikimedia.org/w/index.php?" + urlencode({"title": f"Special:FilePath/{file}", "width": 500})


def test_employer_site_logo_from_wikidata_when_its_domain_matches_the_application_site(tmp_path):
    apply = "https://apply.careers.megasoft.com/careers/job/1970393557044765"
    pages = wikidata_pages("Megasoft", "Q9001", "https://www.megasoft.com/", icon="Megasoft icon.svg")
    pages[commons("Megasoft icon.svg")] = (png(), "image/png")
    web = FakeWeb(pages)
    info = LogoStore(tmp_path, fetch=web).get("Megasoft", [{"apply_url": apply}])
    assert info.ok and info.source == "wikimedia" and info.domain == "www.megasoft.com" and info.evidence == "wikidata"
    # The employer's own sites were tried first (they publish nothing here).
    assert any(u.startswith("https://megasoft.com/") for u in web.calls)


def test_wikidata_entity_on_another_domain_than_the_employers_links_is_refused(tmp_path):
    apply = "https://apply.careers.megasoft.com/careers/job/1970393557044765"
    pages = wikidata_pages("Megasoft", "Q9002", "https://www.megasoft-games.net/", icon="Other.svg")
    pages[commons("Other.svg")] = (png(), "image/png")
    web = FakeWeb(pages)
    assert not LogoStore(tmp_path, fetch=web).get("Megasoft", [{"apply_url": apply}]).ok
    assert not any("commons" in u for u in web.calls)


def test_short_name_needs_the_entity_to_list_it_or_the_employer_to_corroborate(tmp_path):
    # "Orbit" has only a job-board link naming no website, and the entity is "Orbit Platforms": refused.
    pages = wikidata_pages("Orbit Platforms", "Q9003", "https://orbit.com/", logo="Orbit.svg")
    pages[WD + "action=wbsearchentities&search=Orbit&language=en&type=item&limit=7&format=json"] = (
        json.dumps({"search": [{"id": "Q9003"}]}), "application/json")
    pages[commons("Orbit.svg")] = (png(), "image/png")
    job = {"apply_url": "https://job-boards.greenhouse.io/orbit/jobs/4012345"}
    assert not LogoStore(tmp_path / "a", fetch=FakeWeb(pages)).get("Orbit", [job]).ok
    # With the employer's own careers site on the same domain, the same entity is accepted.
    job2 = {"apply_url": "https://www.orbitcareers.com/jobs/12345"}
    assert LogoStore(tmp_path / "b", fetch=FakeWeb(pages)).get("Orbit", [job2]).ok


def test_temporary_failures_retry_sooner_and_a_failed_refresh_keeps_the_logo(tmp_path):
    import time as _t

    from internpilot import logos as L

    class Down(FakeWeb):
        def __call__(self, url):
            self.calls.append(url)
            return 503, b"", "text/html"

    st = LogoStore(tmp_path, fetch=Down({}))
    info = st.get("acme", [{"apply_url": LEVER}])
    assert not info.ok and info.transient
    info.fetched = _t.time() - L.RETRY_TRANSIENT_S - 1
    assert st._stale(info)
    # A working logo whose refresh fails is kept and tried again later.
    web = FakeWeb({LEVER: (LEVER_HTML, "text/html"), "https://cdn.lever.co/acme-logo.png": (png(), "image/png")})
    st2 = LogoStore(tmp_path / "ok", fetch=web)
    good = st2.get("acme", [{"apply_url": LEVER}])
    assert good.ok
    good.fetched = _t.time() - L.REFRESH_S - 1
    st2._fetch = Down({})
    kept = st2.get("acme", [{"apply_url": LEVER}])
    assert kept.ok and st2.path(kept) is not None and not st2._stale(kept)


def test_domain_made_from_the_name_and_job_system_tenants_do_not_veto_it(tmp_path):
    assert name_shaped("gm", "General Motors") and name_shaped("deere", "John Deere")
    assert name_shaped("sig", "Susquehanna International Group") and name_shaped("acmerobotics", "Acme Robotics")
    assert not name_shaped("gm", "Acme") and not name_shaped("ge", "General Motors")
    # Only a Workday tenant link ("generalwidgets"): it names no website, so the exact-name entity's own
    # initials domain is accepted.
    pages = wikidata_pages("General Widgets", "Q9010", "https://www.gw.com/", icon="GW icon.svg")
    pages[commons("GW icon.svg")] = (png(), "image/png")
    job = {"apply_url": "https://generalwidgets.wd5.myworkdayjobs.com/en-US/Careers/job/Intern_JR-202612345"}
    info = LogoStore(tmp_path / "a", fetch=FakeWeb(pages)).get("General Widgets", [job])
    assert info.ok and info.domain == "www.gw.com"
    # A real domain of the employer's that disagrees still refuses it.
    job2 = {"apply_url": "https://apply.careers.generalwidgets.com/careers/job/1970393557044765"}
    assert not LogoStore(tmp_path / "b", fetch=FakeWeb(pages)).get("General Widgets", [job2]).ok


def test_a_rate_limited_logo_image_is_a_temporary_failure(tmp_path):
    pages = wikidata_pages("General Widgets", "Q9010", "https://www.gw.com/", icon="GW icon.svg")

    class Limited(FakeWeb):
        def __call__(self, url):
            if "commons" in url:
                self.calls.append(url)
                return 429, b"", "text/html"
            return super().__call__(url)

    job = {"apply_url": "https://generalwidgets.wd5.myworkdayjobs.com/en-US/Careers/job/Intern_JR-202612345"}
    info = LogoStore(tmp_path, fetch=Limited(pages)).get("General Widgets", [job])
    assert not info.ok and info.transient  # retried after hours, not a week


def test_official_site_on_the_brands_own_top_level_domain(tmp_path):
    pages = wikidata_pages("Gizmo", "Q9020", "https://about.gizmo/", icon="Gizmo favicon.svg")
    pages[commons("Gizmo favicon.svg")] = (png(), "image/png")
    job = {"apply_url": "https://www.gizmo.com/about/careers/applications/jobs/results/11441655281972909"}
    info = LogoStore(tmp_path, fetch=FakeWeb(pages)).get("Gizmo", [job])
    assert info.ok and info.domain == "about.gizmo"
