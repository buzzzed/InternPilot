"""Per-job résumé tailoring (decision 078): coverage, no invented content, readable PDF, valid DOCX, versions."""
import io
import zipfile
from xml.etree import ElementTree

import pytest
from conftest import EXAMPLE_PROFILE, dashboard_client
from pypdf import PdfReader

from internpilot.agents.profile import CandidateProfile
from internpilot.models import Job, JobStatus
from internpilot.tailoring import TailoredStore, coverage, grounded, job_keywords, render_docx, render_pdf, tailor

DESCRIPTION = """Embedded Firmware Intern

Requirements:
- Experience with C or C++ and embedded Linux
- Familiarity with I2C, SPI and GPIO
- Rust is a plus

Preferred qualifications:
- Kubernetes
- Python scripting for test automation (Python, Python, Python)
"""


@pytest.fixture
def profile():
    return CandidateProfile.load(EXAMPLE_PROFILE)


def test_keywords_weigh_requirements_above_preferences():
    kws = {k.skill: k for k in job_keywords("Embedded Firmware Intern", DESCRIPTION)}
    assert kws["i2c"].section == "required" and kws["i2c"].weight == 3.0
    assert kws["kubernetes"].section == "preferred" and kws["kubernetes"].weight < kws["i2c"].weight


def test_coverage_reports_matched_and_missing_without_claiming_anything(profile):
    cov = coverage(profile, "Embedded Firmware Intern", DESCRIPTION)
    assert {"i2c", "gpio", "python"} <= set(cov["matched"])
    assert "kubernetes" in cov["missing"] and "spi" not in cov["matched"]
    assert 0 < cov["score"] < 100
    doc, _ = tailor(profile, "Embedded Firmware Intern", DESCRIPTION)
    text = doc.text().lower()
    for skill in cov["missing"]:
        assert skill not in text, f"{skill} is not in the profile and must not appear"
    assert grounded(doc, profile) == []


def test_relevant_project_comes_first(profile):
    doc, _ = tailor(profile, "Embedded Firmware Intern", DESCRIPTION)
    projects = next(s for s in doc.sections if s.title == "Projects")
    assert projects.entries[0]["head"] == "SensorBot"          # I2C, GPIO, Raspberry Pi
    doc, _ = tailor(profile, "AI Engineering Intern", "Requirements:\n- RAG pipelines, LLM agents and FastAPI")
    projects = next(s for s in doc.sections if s.title == "Projects")
    assert projects.entries[0]["head"] == "DocChat"


def test_pdf_is_text_an_ats_can_read_and_docx_is_valid(profile):
    doc, _ = tailor(profile, "Embedded Firmware Intern", DESCRIPTION)
    pdf = render_pdf(doc)
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
    assert profile.personal.last_name in text and "SensorBot" in text and "EXPERIENCE" in text
    z = zipfile.ZipFile(io.BytesIO(render_docx(doc)))
    assert z.testzip() is None
    xml = ElementTree.fromstring(z.read("word/document.xml"))
    words = "".join(t.text or "" for t in xml.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"))
    assert "SensorBot" in words and profile.personal.email in words


def test_long_profiles_flow_onto_more_pages(profile):
    profile.experience[0].bullets = [f"Delivered firmware test improvement number {i} for the team" for i in range(80)]
    doc, _ = tailor(profile, "Firmware Intern", DESCRIPTION, max_bullets=80)
    assert len(PdfReader(io.BytesIO(render_pdf(doc))).pages) >= 2


def test_versions_and_the_file_an_application_attaches(container):
    c = container
    job = Job(id="tj1", source="greenhouse", company="Acme", title="Embedded Firmware Intern",
              url="https://x.test/1", apply_url="https://x.test/1", description=DESCRIPTION,
              status=JobStatus.QUEUED_AUTO)
    c.db.save_job(job)
    store = TailoredStore(c.db, c.settings.data_path, "Jane_Resume.pdf")
    base = c.settings.application.resume_path
    assert store.for_application(job.id, base) == base                       # nothing approved yet
    v1 = store.create(job, c.profile.p)
    assert store.for_application(job.id, base) == base                       # made, not approved
    store.approve(v1["id"])
    path = store.for_application(job.id, base)
    assert path.endswith("Jane_Resume.pdf") and path != base                 # the person's own file name
    v2 = store.create(job, c.profile.p, approve=True)
    assert [r["approved"] for r in store.rows(job.id)] == [1, 0] and v2["id"] != v1["id"]
    # The application agent: "approved" uses it, "off" never, "auto" makes one for a job without.
    assert c.application.resume_for(job) == str(store.pdf_path(v2))
    c.settings.application.tailor = "off"
    assert c.application.resume_for(job) == base
    other = job.model_copy(update={"id": "tj2"})
    c.db.save_job(other)
    c.settings.application.tailor = "auto"
    assert c.application.resume_for(other) != base and store.approved("tj2") is not None


def test_dashboard_routes(container):
    c = container
    job = Job(id="tj3", source="lever", company="Acme", title="Embedded Firmware Intern",
              url="https://x.test/3", apply_url="https://x.test/3", description=DESCRIPTION)
    c.db.save_job(job)
    client = dashboard_client(c)
    fit = client.get("/api/jobs/tj3/resume-fit").json()
    assert fit["fit"]["score"] > 0 and fit["versions"] == []
    v = client.post("/api/jobs/tj3/tailored-resume?approve=true").json()
    assert v["approved"] and "kubernetes" in v["keywords"]["missing"]
    pdf = client.get(f"/api/tailored-resumes/{v['id']}/file")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    docx = client.get(f"/api/tailored-resumes/{v['id']}/file?format=docx")
    assert docx.headers["content-disposition"].startswith("attachment") and docx.content[:2] == b"PK"
    assert client.get(f"/api/tailored-resumes/{v['id']}/file?format=exe").status_code == 404
    assert client.delete("/api/jobs/tj3/tailored-resume/approval").json()["ok"]
    assert client.get("/api/jobs/tj3/resume-fit").json()["versions"][0]["approved"] is False


def test_a_changed_tailored_file_is_not_attached(container):
    c = container
    job = Job(id="tj9", source="greenhouse", company="Acme", title="Embedded Firmware Intern",
              url="https://x.test/9", apply_url="https://x.test/9", description=DESCRIPTION,
              status=JobStatus.QUEUED_AUTO)
    c.db.save_job(job)
    store = TailoredStore(c.db, c.settings.data_path, "../../evil name?.pdf")
    assert store.base_name == "evil name_.pdf"                                  # never a path out of the folder
    row = store.create(job, c.profile.p, approve=True)
    base = c.settings.application.resume_path
    path = store.for_application(job.id, base)
    assert path == str(store.pdf_path(row)) and "tailored" in path
    store.pdf_path(row).write_bytes(b"%PDF-1.4 changed")                        # not the approved bytes
    assert store.for_application(job.id, base) == base
