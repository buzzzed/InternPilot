"""Recruiter outreach: find relevant recruiters at companies you pick, draft a note for each, and you send it."""
from .service import KEYS, Outreach, OutreachError, store_key

__all__ = ["KEYS", "Outreach", "OutreachError", "store_key"]
