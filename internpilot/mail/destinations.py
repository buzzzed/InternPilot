"""Read-only projection of retained receipt evidence. Never creates a job or submission."""
import hashlib
import html
import re

from sqlalchemy import select

from ..models import norm_company
from ..schema import emails, jobs
from .service import is_ats

_ROLE = re.compile(r"(?:application for(?: the)?|applying (?:for|to)(?: the)?|apply for the)\s+([^.!?]{2,115}?(?:intern(?:ship)?|co-op)[^.?!]{0,55}?)(?= (?:at |role\b|position\b|has been|ref:|and your)|[.?!]|$)", re.I)
_CITY = re.compile(r"(?:[Ll]ocation[: ]+|\bin |[–—(]\s*)([A-Z][a-zA-Z .'-]{1,35},\s*[A-Z]{2})\b")


def _company(row, subject):
    if row["company"]:
        return row["company"]
    match = re.search(r"\bintern(?:ship)? at ([\w& ,.'-]{2,65})[.!]?$", subject, re.I)
    if not match:
        match = re.search(r"(?:applying to|application (?:at|to)) ([\w& ,.'-]{2,65})[.!]?$", subject, re.I)
    if match and not re.search(r"\b(intern|role|position|the)\b", match[1], re.I):
        return match[1].strip(". ")
    address = row["sender_address"] or ""
    name = re.sub(r"\s+(?:careers|recruiting|talent acquisition)$", "", row["sender_name"] or "", flags=re.I)
    # Recruiting platforms sometimes use the employer's notification address as the display name.
    if is_ats(address) and re.fullmatch(r"(?:no-?reply|careers|jobs|recruiting)@[a-z0-9.-]+", name, re.I):
        address = name.lower()
        name = ""
    domain = address.partition("@")[2].lower()
    if domain and not is_ats(address) and domain not in {"gmail.com", "outlook.com", "yahoo.com", "hotmail.com"}:
        brand = domain.split(".")[0]
        if brand and brand not in {"jobs", "careers", "mail"} and brand in norm_company(name).replace(" ", "") and "@" not in name:
            return name
        if brand.isalpha() and 2 <= len(brand) <= 32 and brand not in {"mail", "jobs", "careers", "email"}:
            return brand.upper() if len(brand) <= 4 else brand.capitalize()
    return None


def _place_key(mid):
    return "receipt_location:" + hashlib.sha256(mid.encode()).hexdigest()


def save_location(db, eid, city):
    rows = db._all(select(emails.c.message_id).where(emails.c.id == eid, emails.c.kind == "confirmation"))
    if not rows:
        return False
    db.set_state(_place_key(rows[0]["message_id"]), city.strip())
    return True


def destinations(db):
    rows = db._all(select(emails).where(emails.c.kind == "confirmation").order_by(emails.c.received_at.desc(), emails.c.id.desc()))
    if not rows:
        return []
    ids = {r["job_id"] for r in rows if r["job_id"]}
    j = jobs.c
    linked = {r["id"]: r for r in db._all(select(j.id, j.status, j.title, j.location, j.remote)
                                           .where(j.id.in_(ids)))} if ids else {}
    result, seen = [], set()
    for r in rows:
        job = linked.get(r["job_id"])
        if job and job["status"] == "submitted" and r["match"] in ("exact", "company"):
            continue
        subject = html.unescape(r["subject"] or "").strip()
        company = _company(r, subject)
        if not company:
            continue
        text = html.unescape(r["snippet"] or "").replace("\xa0", " ")
        role = _ROLE.search(subject) or _ROLE.search(text)
        exact = job if r["match"] == "exact" else None
        if not exact and not role and not re.search(r"\b(intern(ship)?|co-op)\b", subject + " " + text, re.I):
            continue
        title = exact["title"] if exact else re.sub(r"^position of (the )?", "", role[1].strip(), flags=re.I) if role else "Internship"
        cities = set(_CITY.findall(subject + " " + text))
        location = exact["location"] if exact else next(iter(cities)) if len(cities) == 1 else None
        key = (norm_company(company), title.casefold(), location, r["received_at"][:10])
        if key in seen:
            continue
        seen.add(key)
        url = r["web_link"] or ""
        if not url.startswith(("https://mail.google.com/", "https://outlook.office.com/",
                               "https://outlook.live.com/", "https://outlook.office365.com/")):
            url = None
        override = db.get_state(_place_key(r["message_id"]))
        result.append({"id": -r["id"], "company": company, "title": title, "location": override or location,
                       "remote": bool(not override and exact and exact["remote"]), "receipt": url, "external": True})
    return result
