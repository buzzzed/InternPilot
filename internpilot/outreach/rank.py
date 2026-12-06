"""Which recruiters at a company are worth a student's message, from their job title alone.

Deterministic and explainable: a title earns points for recruiting interns and students (university, campus,
early career) and for recruiting engineers (technical, hardware, software), loses points for recruiting other
functions or for being far from day-to-day hiring, and scores zero when it is not a recruiting role at all. No
model call: the same title always gets the same score and the same one-line reason.
"""
from __future__ import annotations

import re

RECRUITING = re.compile(r"\b(recruit\w*|talent (acquisition|partner|scout|sourc\w*|attraction)|sourcer|sourcing|"
                        r"staffing|hiring (partner|lead|manager, talent)|"
                        r"hiring (top )?(interns?|new( college)? grad\w*|students?|engineers?|talent))\b", re.I)
# Program roles that hire students even without "recruiter" in the title.
STUDENT_PROGRAMS = re.compile(r"\b(university|campus|early[- ]career|early[- ]talent|emerging talent|intern(ship)?)\s+"
                              r"(programs?|relations|talent|partner(ship)?s?|lead|manager|specialist)\b", re.I)
UNIVERSITY = re.compile(r"\b(universit(y|ies)|campus|early[- ]career|early[- ]talent|emerging[- ]talent|new[- ]grad\w*|"
                        r"graduates?|intern(ship)?s?|students?|college|academic|entry[- ]level|future talent)\b", re.I)
TECHNICAL = re.compile(r"\b(technical|tech|engineering|engineers?|software|hardware|silicon|semiconductor|firmware|"
                       r"embedded|r&d|research|it|stem|product development)\b", re.I)
HARDWARE = re.compile(r"\b(hardware|silicon|semiconductor|asic|fpga|chips?|firmware|embedded|electrical|robotics|"
                      r"avionics|rf|mechanical)\b", re.I)
SOFTWARE = re.compile(r"\b(software|swe|platform|infrastructure|ml|ai|machine learning|data|full[- ]?stack|backend|"
                      r"frontend|cloud|security engineering)\b", re.I)
OFF_TARGET = re.compile(r"\b(executive (recruit\w*|search|hiring)|sales|go[- ]to[- ]market|gtm|finance|accounting|legal|"
                        r"marketing|g&a|corporate functions?|business (functions|roles)|hourly|retail|warehouse|"
                        r"clinical|nurs\w*|healthcare|leadership hiring|manufacturing associates?|customer success)\b",
                        re.I)
COORDINATION = re.compile(r"\b(coordinator|scheduler|scheduling|assistant|recruiting operations|ops)\b", re.I)
LEADERSHIP = re.compile(r"\b(vp|svp|vice president|head of|chief|global head|director)\b", re.I)
HR_NOT_RECRUITING = re.compile(r"\b(hr business partner|hrbp|people partner|benefits|payroll|compensation|"
                               r"people operations|hr generalist|employee relations)\b", re.I)

SUGGEST_AT = 35  # below this a person is not shown as a recruiter to contact


def role_families(job_titles: list[str]) -> set[str]:
    """Kinds of internship the candidate is looking at with this company: hardware, software, or both."""
    out: set[str] = set()
    for t in job_titles:
        if HARDWARE.search(t) or re.search(r"\b(fpga|asic|rtl|verilog|circuit|validation|verification|dft)\b", t, re.I):
            out.add("hardware")
        if SOFTWARE.search(t) or re.search(r"\b(software|developer|swe|backend|frontend|web|mobile)\b", t, re.I):
            out.add("software")
    return out or {"software"}


def score_title(title: str | None, families: set[str] | None = None) -> tuple[int, str]:
    """(0-100, reason) for how relevant a person with this title is to an engineering intern."""
    t = (title or "").strip()
    if not t:
        return 0, "No title, so no way to tell whether they recruit"
    if HR_NOT_RECRUITING.search(t) and not RECRUITING.search(t):
        return 10, "HR, not recruiting"
    recruiter = bool(RECRUITING.search(t))
    program = bool(STUDENT_PROGRAMS.search(t))
    if not recruiter and not program:
        return 0, "Not a recruiting role"
    families = families or {"software"}
    uni = bool(UNIVERSITY.search(t)) or program
    tech = bool(TECHNICAL.search(t))
    hw, sw = bool(HARDWARE.search(t)), bool(SOFTWARE.search(t))
    score = 40
    if uni and tech:
        score, reason = 95, "Recruits engineering interns and new grads"
    elif uni:
        score, reason = 85, "Recruits interns and new grads"
    elif tech:
        score, reason = 70, "Technical recruiter"
    else:
        reason = "Recruiter"
    if (hw and "hardware" in families) or (sw and "software" in families):
        score += 8
        reason += " (hardware)" if hw and "hardware" in families else " (software)"
    elif (hw or sw) and not ((hw and "hardware" in families) or (sw and "software" in families)):
        score -= 10
        reason += ", for a different kind of role"
    if OFF_TARGET.search(t):
        score -= 40
        reason = "Recruits for non-engineering roles"
    if COORDINATION.search(t):
        score -= 12
        reason += "; schedules interviews more than hires"
    if LEADERSHIP.search(t):
        score -= 15
        reason += "; leads the team, less likely to reply"
    return max(0, min(100, score)), reason
