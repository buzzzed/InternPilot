"""How complete a candidate profile is, and exactly what is missing.

Three groups:

* ``required``     - what applications ask for constantly. Missing one stops applications midway (or makes the
                     agent ask the same question on every form), so it is shown before a large batch starts.
* ``recommended``  - asked often enough that answering once saves interruptions later.
* ``voluntary``    - self-identification. Shown with its status only; declining or leaving it unset never lowers
                     the score.

Recurring open questions from paused applications are listed too, so they can be answered once from the profile
instead of on each application.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .agents.profile import CandidateProfile


@dataclass
class Item:
    id: str
    section: str
    label: str
    done: bool
    hint: str = ""


def check(p: CandidateProfile, resume: bool, self_id: dict[str, dict[str, Any]] | None = None,
          open_questions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    per, wa, prefs = p.personal, p.work_authorization, p.preferences
    cur = next((e for e in p.education if e.current), p.education[0] if p.education else None)
    req: list[Item] = [
        Item("resume", "resume", "Resume uploaded", resume),
        Item("name", "personal", "Legal first and last name", bool(per.first_name and per.last_name)),
        Item("email", "personal", "Email address", bool(per.email)),
        Item("phone", "personal", "Phone number", bool(per.phone)),
        Item("location", "personal", "City, state and ZIP code",
             bool(per.address.city and (per.address.state or per.address.state_abbr) and per.address.zip)),
        Item("education", "education", "Current school, degree and major",
             bool(cur and cur.school and cur.degree and cur.major)),
        Item("graduation", "education", "Expected graduation (month and year)",
             bool(cur and cur.grad_month and cur.grad_year)),
    ]
    for e in p.education:
        req.append(Item(f"gpa:{e.school}", "education", f"GPA at {e.school} (or mark it not yet established)",
                        bool(e.gpa or e.gpa_status), "Kept separate per school."))
    req += [
        Item("authorized", "work_authorization", "Authorized to work in the U.S.?", wa.authorized_us is not None),
        Item("sponsorship_now", "work_authorization", "Need visa sponsorship now?", wa.needs_sponsorship is not None),
        Item("sponsorship_future", "work_authorization", "Need visa sponsorship in the future?",
             wa.needs_sponsorship_future is not None or wa.needs_sponsorship is True),
        Item("over_18", "work_authorization", "At least 18 years old?", wa.over_18 is not None),
        Item("terms", "preferences", "Internship season you're applying for", bool(prefs.target_terms)),
        Item("start", "preferences", "Earliest start date", bool(prefs.start_date)),
        Item("relocate", "preferences", "Willing to relocate?", wa.willing_to_relocate is not None),
    ]
    rec: list[Item] = [
        Item("linkedin", "personal", "LinkedIn URL", bool(per.links.get("linkedin"))),
        Item("github", "personal", "GitHub or portfolio URL",
             bool(per.links.get("github") or per.links.get("portfolio") or per.links.get("website"))),
        Item("address", "personal", "Street address", bool(per.address.street)),
        Item("languages", "personal", "Spoken languages", bool(per.languages)),
        Item("experience", "experience", "Work experience", bool(p.experience)),
        Item("skills", "experience", "Technical skills", bool(p.skills)),
        Item("onsite", "preferences", "Willing to work on-site?", wa.willing_onsite is not None),
        Item("clearance", "work_authorization", "Security clearance status", wa.has_clearance is not None),
        Item("end", "preferences", "Latest end date or internship length", bool(prefs.end_date or prefs.duration)),
        Item("roles", "preferences", "Kinds of roles you want", bool(prefs.roles or p.interests)),
        Item("writing", "writing", "Writing preferences or a writing sample",
             bool(p.writing.voice or p.writing.samples)),
    ]
    items = self_id or {}
    voluntary = [{"id": k, "status": (items[k]["policy"] if k in items else "not_provided")}
                 for k in ("gender", "race", "hispanic_latino", "veteran", "disability", "pronouns")]
    done = sum(i.done for i in req) + sum(i.done for i in rec)
    total = len(req) + len(rec)
    return {
        "score": round(100 * done / total) if total else 100,
        "ready": all(i.done for i in req),
        "required": [asdict(i) for i in req],
        "recommended": [asdict(i) for i in rec],
        "missing_required": [asdict(i) for i in req if not i.done],
        "voluntary": voluntary,
        "recurring_questions": (open_questions or [])[:20],
    }
