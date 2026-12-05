"""Company logos: taken only from employer-controlled sources, re-encoded as PNG, cached (failures too), served to
the dashboard and the extension, and never guessed."""
import io
import json

import pytest
from conftest import dashboard_client
from PIL import Image

from internpilot.logos import LogoStore, company_key, display_name, domain_matches
from internpilot.models import Job

pytestmark = pytest.mark.timeout(60)


def png(w=128, h=128, color=(20, 120, 200, 255)):
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), color).save(buf, "PNG")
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
                        (b"<html>not an image</html>", "image/png")):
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
