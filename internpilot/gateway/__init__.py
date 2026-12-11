"""Multi-user private beta: invitation-only accounts in front of one InternPilot agent per person.

    browser ──HTTPS──> Caddy ──> gateway (this package, port 8765)
                                   ├─ accounts, sessions, invitations, admin dashboard   (data/gateway.db)
                                   ├─ /api/* of a signed-in person ──> that person's agent only
                                   │     users/<id>/  : its own process, config, database, profile, resume,
                                   │                    encrypted secrets (own key), browser session, receipts
                                   └─ catalog/   : one discovery process; public listings shared by every agent

Isolation comes from structure: an agent process only ever opens its own folder and is reachable only through the
gateway, which forwards a request solely to the agent of the account whose session it carries. See docs/BETA.md.
"""
