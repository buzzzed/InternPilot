"""Microsoft identity platform device-code sign-in and read-only Microsoft Graph mail access.

Only delegated, read-only scopes are requested (`Mail.Read`, plus `offline_access` for a refresh token and `openid
profile` to show which account is connected). Nothing here can send, move, flag or delete a message: the only Graph
calls are two GETs. The person signs in on Microsoft's own page in their own browser and types the code shown in
the dashboard there; InternPilot never sees their password.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

import httpx

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = "offline_access openid profile https://graph.microsoft.com/Mail.Read"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
LIST_FIELDS = "id,subject,from,receivedDateTime,bodyPreview,webLink,isDraft"

# AADSTS error codes worth explaining in plain words (the rest are shown as Microsoft words them).
AADSTS_HELP = {
    "65001": "your organization has not consented to this app reading mail. Ask your IT help desk to approve it, "
             "or use an app registration your organization already allows",
    "90094": "your organization requires an administrator to approve apps that read mail. Use the request form on "
             "Microsoft's sign-in page, or ask your IT help desk",
    "90095": "your organization requires an administrator to approve apps that read mail",
    "700016": "the client ID was not found in this tenant. Check it, and that the tenant setting is the directory "
              "the app was registered in (or organizations, if it allows any organizational directory)",
    "50194": "the app registration only accepts accounts in its own organization, so the tenant setting must be "
             "that organization's domain or tenant ID (for example yourschool.edu), not organizations",
    "7000218": "the app registration must allow public client flows (Authentication > Allow public client flows)",
    "50020": "this account type is not accepted by the app registration or tenant setting",
    "500200": "a personal Microsoft account was used with a school/work tenant setting",
    "53003": "your organization's Conditional Access policy blocked the sign-in",
    "50076": "your organization requires multi-factor authentication; finish it on Microsoft's page",
}


class GraphError(Exception):
    def __init__(self, message: str, code: str = "", status: int = 0, retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after = retry_after  # seconds Microsoft asked us to wait (429 / 503)


def explain(err: dict[str, Any]) -> str:
    """A readable reason from a token-endpoint error body (no tokens are ever in it)."""
    desc = str(err.get("error_description") or err.get("error") or "sign-in failed")
    for code in [str(c) for c in err.get("error_codes") or []] + [desc[7:].split(":")[0] if desc.startswith("AADSTS")
                                                                     else ""]:
        if code in AADSTS_HELP:
            return f"Microsoft refused the sign-in: {AADSTS_HELP[code]} (AADSTS{code})."
    return f"Microsoft refused the sign-in: {desc.splitlines()[0][:300]}"


def account_from_id_token(id_token: str | None) -> str | None:
    """The signed-in address from the id_token, for display only (not used for any security decision)."""
    if not id_token or id_token.count(".") < 2:
        return None
    try:
        part = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except ValueError:
        return None
    return claims.get("preferred_username") or claims.get("email") or claims.get("upn")


class GraphClient:
    """Stateless HTTP calls. `http` is an httpx.Client (tests pass one with a MockTransport)."""

    def __init__(self, client_id: str, tenant: str = "organizations", http: httpx.Client | None = None,
                 timeout: float = 20.0):
        self.client_id = client_id
        self.tenant = tenant or "organizations"
        self.http = http or httpx.Client(timeout=timeout)

    def _authority(self) -> str:
        return f"{LOGIN}/{self.tenant}/oauth2/v2.0"

    # ------------------------------------------------------------------ sign-in
    def start_device_flow(self) -> dict[str, Any]:
        r = self.http.post(f"{self._authority()}/devicecode", data={"client_id": self.client_id, "scope": SCOPES})
        body = _json(r)
        if r.status_code != 200 or "device_code" not in body:
            raise GraphError(explain(body), str(body.get("error") or ""), r.status_code)
        return body

    def poll_device_flow(self, device_code: str) -> tuple[str, dict[str, Any]]:
        """One poll: ("pending" | "slow_down" | "ok" | "error", body)."""
        r = self.http.post(f"{self._authority()}/token", data={"grant_type": DEVICE_GRANT, "client_id": self.client_id,
                                                               "device_code": device_code})
        body = _json(r)
        if r.status_code == 200 and body.get("access_token"):
            return "ok", body
        err = str(body.get("error") or "")
        if err == "authorization_pending":
            return "pending", body
        if err == "slow_down":
            return "slow_down", body
        return "error", body

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        r = self.http.post(f"{self._authority()}/token", data={"grant_type": "refresh_token", "client_id": self.client_id,
                                                               "refresh_token": refresh_token, "scope": SCOPES})
        body = _json(r)
        if r.status_code != 200 or not body.get("access_token"):
            raise GraphError(explain(body), str(body.get("error") or ""), r.status_code)
        return body

    # ------------------------------------------------------------------ read-only mail
    def list_messages(self, token: str, since: datetime, limit: int) -> list[dict[str, Any]]:
        """Message metadata (no bodies) received at or after `since`, oldest first, across all folders."""
        params: dict[str, Any] | None = {
            "$filter": f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}",
            "$orderby": "receivedDateTime asc", "$select": LIST_FIELDS, "$top": str(min(50, limit))}
        url: str | None = f"{GRAPH}/me/messages"
        out: list[dict[str, Any]] = []
        while url and len(out) < limit:
            r = self.http.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
            body = _json(r)
            if r.status_code != 200:
                raise GraphError(_graph_error(body, r.status_code), str(r.status_code), r.status_code, _retry_after(r))
            out.extend(body.get("value") or [])
            url, params = body.get("@odata.nextLink"), None  # the next link already carries the query
        return out[:limit]

    def message_text(self, token: str, message_id: str) -> str:
        """One message's body as plain text (Graph converts HTML; scripts and remote images are never loaded)."""
        r = self.http.get(f"{GRAPH}/me/messages/{message_id}", params={"$select": "body"},
                          headers={"Authorization": f"Bearer {token}", "Prefer": 'outlook.body-content-type="text"'})
        body = _json(r)
        if r.status_code != 200:
            raise GraphError(_graph_error(body, r.status_code), str(r.status_code), r.status_code, _retry_after(r))
        return str((body.get("body") or {}).get("content") or "")


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        v = r.json()
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _retry_after(r: httpx.Response) -> float | None:
    if r.status_code not in (429, 503, 504):
        return None
    try:
        return max(1.0, min(3600.0, float(r.headers.get("Retry-After") or 60)))
    except ValueError:
        return 60.0


def _graph_error(body: dict[str, Any], status: int) -> str:
    e = body.get("error") or {}
    msg = e.get("message") if isinstance(e, dict) else str(e)
    return f"Microsoft Graph returned {status}: {(msg or 'request failed')[:300]}"
