"""The feedback loop: responses, interviews and outreach replies by résumé version, score band and platform."""
import json

from conftest import dashboard_client
from sqlalchemy import insert

from internpilot.dashboard.outcomes import funnel
from internpilot.models import Application, AppStatus, Job
from internpilot.schema import emails, outreach_messages


def _submit(db, i, score, tailored, finished="2026-12-10T12:00:00"):
    j = Job(id=f"o{i}", source="greenhouse", company=f"Co{i}", title="Intern", url=f"https://c{i}.test",
            apply_url=f"https://c{i}.test", score=score)
    j.discovered_at = j.discovered_at.replace(year=2026, month=12, day=10, hour=6, minute=0, second=0, microsecond=0)
    db.save_job(j)
    a = Application(job_id=j.id, status=AppStatus.SUBMITTED, ats="greenhouse",
                    evidence={"resume": {"tailored": tailored, "sha256": ("t" if tailored else "u") * 64}})
    db.save_application(a)
    db._exec(f"UPDATE applications SET finished_at = '{finished}' WHERE id = {a.id}")
    return j


def _mail(db, job, kind, company=None, when="2026-12-12T09:00:00"):
    db._exec(insert(emails).values(message_id=f"m-{job.id if job else company}-{kind}", received_at=when,
                                   kind=kind, classified_by="rules", job_id=job.id if job else None,
                                   company=company or (job.company if job else None), match="exact"))


def test_funnel_counts_each_job_once_and_compares_resume_versions(db):
    jobs = [_submit(db, i, 85 if i < 4 else 65, tailored=i % 2 == 0) for i in range(8)]
    _submit(db, 0, 85, tailored=True)          # the same job again: still one application
    _mail(db, jobs[0], "interview")
    _mail(db, jobs[2], "rejection")
    _mail(db, jobs[5], "recruiter_response")
    f = funnel(db)
    t = f["totals"]
    assert t["applications"] == 8 and t["responses"] == 3 and t["interviews"] == 1 and t["rejections"] == 1
    by = {x["resume"]: x for x in f["by_resume"]}
    assert by["tailored"]["applications"] == 4 and by["tailored"]["responses"] == 2
    assert by["uploaded"]["responses"] == 1 and by["uploaded"]["thin"]          # 4 < MIN_N: flagged
    assert {x["band"] for x in f["by_score"]} == {"80+", "60-69"}
    assert f["latency_hours"] == {"median": 6.0, "n": 8}
    assert f["days_to_first_reply"]["median"] == 1.9


def test_outreach_reply_rate_counts_replies_after_the_message(db):
    for i, (company, sent) in enumerate([("Acme", "2026-12-01T00:00:00"), ("Globex", "2026-12-01T00:00:00")]):
        db._exec(insert(outreach_messages).values(contact_id=i + 1, company=company, channel="email", body="hi",
                                                  status="sent", sent_at=sent))
    _mail(db, None, "recruiter_response", company="Acme", when="2026-12-03T00:00:00")
    _mail(db, None, "recruiter_response", company="Globex", when="2026-11-20T00:00:00")   # before the message
    o = funnel(db)["outreach"]
    assert o == {"companies_messaged": 2, "replied": 1, "reply_rate": 0.5, "thin": True}


def test_route(container):
    r = dashboard_client(container).get("/api/outcomes")
    assert r.status_code == 200 and r.json()["totals"]["applications"] == 0
    assert json.dumps(r.json())
