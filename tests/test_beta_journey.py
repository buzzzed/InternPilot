"""Two synthetic beta accounts through the real gateway and two loopback dashboards."""
import asyncio
import os
import re
from contextlib import ExitStack, asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from conftest import EXAMPLE_PROFILE, LiveDashboard
from test_gateway import KEY, PW, client, make_admin, register

from internpilot.ats.forms import BUTTONS_JS, SCAN_JS, sel
from internpilot.config import load_settings
from internpilot.container import build
from internpilot.db import Database
from internpilot.gateway.server import create_app
from internpilot.llm import FakeLLM
from internpilot.models import AppStatus, Job
from internpilot.pdfutil import write_minimal_pdf


def _text_only_dry_run(agent, job, url):
    """Opt-in for hosts that cannot launch Chromium. Exercise real fill logic on three simulated fields."""
    response = httpx.get(url)
    response.raise_for_status()
    fields = [{"id": key, "kind": kind, "label": label, "required": True}
              for key, label, kind in re.findall(
                  r'<label for="(first_name|last_name|email)">([^<]+)</label><input type="([^"]+)"', response.text)]
    assert len(fields) == 3 and '<button type="submit">Submit application</button>' in response.text
    inputs = {sel(f["id"]): SimpleNamespace(count=AsyncMock(return_value=1), fill=AsyncMock()) for f in fields}
    missing = SimpleNamespace(count=AsyncMock(return_value=0))

    async def evaluate(script):
        if script == SCAN_JS:
            return fields
        if script == BUTTONS_JS:
            return [{"text": "Submit application", "tag": "button", "type": "submit", "id": "submit"}]
        return None

    page = SimpleNamespace(
        url=url, goto=AsyncMock(return_value=None), wait_for_timeout=AsyncMock(), screenshot=AsyncMock(),
        inner_text=AsyncMock(return_value=response.text), title=AsyncMock(return_value=job.title), evaluate=evaluate,
        locator=lambda selector: inputs.get(selector, missing), get_by_role=lambda *a, **kw: missing,
    )

    @asynccontextmanager
    async def context():
        yield SimpleNamespace(new_page=AsyncMock(return_value=page))

    app = asyncio.run(agent.apply_async(job, SimpleNamespace(context=context), submit=False))
    assert app.status == AppStatus.DRY_RUN_OK, app.error
    page.goto.assert_awaited_once_with(url, wait_until="domcontentloaded")
    inputs[sel("first_name")].fill.assert_awaited_once_with("Alex")
    inputs[sel("last_name")].fill.assert_awaited_once_with("Rivera")
    inputs[sel("email")].fill.assert_awaited_once_with("alex@example.org")
    return app


@pytest.mark.timeout(120)
def test_beta_journey(tmp_path, monkeypatch, reset_portal, submissions):
    gw = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    monkeypatch.setattr(gw.state.mailer, "send", lambda *a, **kw: True)
    admin, _ = make_admin(gw)
    cells = gw.state.cells
    # Replace only process supervision. The gateway still chooses which dashboard receives each request.
    routes = {}
    monkeypatch.setattr(cells, "get", lambda user: routes[user["id"]])
    cells.catalog_db.parent.mkdir(exist_ok=True)
    catalog = Database(str(cells.catalog_db))
    url = f"{reset_portal}/gh/2"
    job = Job(source="directory", company="Acme Robotics", title="Software Engineering Intern (Summer 2027)",
              location="Austin, TX", description="Python, C++, Linux, REST APIs.", url=url, apply_url=url, ats="sim")
    catalog.save_job(job)
    users = []
    agents = []
    with ExitStack() as stack:
        stack.callback(catalog.close)
        for name in ("Alex", "Sam"):
            email = f"{name.lower()}@example.org"
            assert client(gw).post("/gw/waitlist", json={"email": email}).json()["ok"]
            row = next(w for w in admin.get("/gw/admin/waitlist").json() if w["email"] == email)
            inv = admin.post(f"/gw/admin/waitlist/{row['id']}/approve").json()
            user = stack.enter_context(register(gw, inv["token"], email))
            users.append(user)
            uid = user.get("/gw/me").json()["user"]["id"]
            folder = cells.folder(uid)
            secret = f"synthetic-{name}"
            env = cells.env(gw.state.store.user(uid), 9001, secret)
            with monkeypatch.context() as mp:
                mp.delenv("INTERNPILOT_DATABASE_URL", raising=False)
                for k, v in env.items():
                    if k.startswith("INTERNPILOT_"):
                        mp.setenv(k, v)
                config = load_settings(env["INTERNPILOT_CONFIG"])
                profile = yaml.safe_load(EXAMPLE_PROFILE.read_text())
                profile["personal"].update(first_name=name, email=email)
                (folder / "profile.yaml").write_text(yaml.safe_dump(profile))
                config.application.resume_path = str(folder / "resume.pdf")
                write_minimal_pdf(folder / "resume.pdf", f"Synthetic resume {name}")
                config.matching.embedder = "hashing"
                config.llm.provider = "none"
                assert config.application.dry_run
                c = build(config, llm=FakeLLM(), sources=[])
                agents.append(c)
                stack.callback(c.db.close)
                stack.callback(c.browser.stop)
                dashboard = LiveDashboard(c)
                stack.callback(dashboard.stop)
                routes[uid] = SimpleNamespace(port=dashboard.port, secret=secret)
            user.headers["X-InternPilot"] = "1"
            prefs = c.profile.p.preferences.model_dump(mode="json")
            prefs["excluded_companies"] = [job.company] if name == "Sam" else []
            response = user.put("/api/profile/preferences", json={"value": prefs})
            assert response.status_code == 200, response.text
            assert c.discovery.run()["new"] == 1
            result = c.matching.score(c.db.get_job(job.id), use_llm=False)
            assert ("excluded company" in result.conflicts) == (name == "Sam")

        a, b = users
        for account, other in ((a, b), (b, a)):
            me = account.get("/gw/me").json()["user"]
            peer = other.get("/gw/me").json()["user"]
            view = account.get("/api/profile", params={"user_id": peer["id"]})
            assert me["email"] in view.text and peer["email"] not in view.text
            assert account.get("/gw/admin/users").status_code == 404
        first, second = agents
        assert httpx.get(f"{dashboard.base}/api/profile",
                         headers={"X-InternPilot-Gateway": "synthetic-Alex"}).status_code == 401
        mine = first.db.get_job(job.id)
        if os.environ.get("INTERNPILOT_TEST_TEXT_ONLY") == "1":
            app = _text_only_dry_run(first.application, mine, url)
        else:
            app = first.application.apply(mine, submit=False)
        assert app.status == AppStatus.DRY_RUN_OK and app.answers["First Name *"] == "Alex"
        assert not submissions()
        assert not second.db.list_applications()
        uid = a.get("/gw/me").json()["user"]["id"]
        path = f"/gw/admin/users/{uid}"
        login = {"email": "alex@example.org", "password": PW}
        assert admin.patch(path, json={"status": "suspended"}).status_code == 200
        assert a.get("/api/profile").status_code == 401
        assert a.post("/gw/login", json=login).status_code == 403
        assert b.get("/api/profile").status_code == 200
        assert admin.patch(path, json={"status": "active"}).status_code == 200
        assert a.get("/api/profile").status_code == 401
        assert a.post("/gw/login", json=login).status_code == 200
        assert login["email"] in a.get("/api/profile").text
