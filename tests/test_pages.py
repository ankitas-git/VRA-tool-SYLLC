from pathlib import Path

from streamlit.testing.v1 import AppTest

from app import db
from app.review import manual_results, summarize

ROOT = Path(__file__).resolve().parents[1]


def _open(page, **state):
    at = AppTest.from_file(str(ROOT / "Home.py"), default_timeout=20)
    at.run()
    at.switch_page(str(ROOT / page))
    for key, value in state.items():
        at.session_state[key] = value
    at.run()
    return at


def test_vendor_page_renders_with_assessment(tmp_db):
    vid = db.add_vendor(
        "Acme",
        "SaaS",
        "IT",
        contact_name="Security",
        contact_email="security@acme.example",
        criticality="High",
        services_in_use="Payroll",
    )
    db.save_assessment(
        vid,
        {"data_sensitivity": 5, "business_criticality": 5},
        {
            "inherent": 4.5,
            "control": 2,
            "residual": 3.6,
            "tier": "High",
            "review_months": 12,
            "recommendation": "Test",
        },
    )
    at = _open("pages/1_Vendors.py", open_vendor_id=vid)
    assert not at.exception


def test_review_page_renders_compliance_charts(tmp_db):
    vid = db.add_vendor("Acme", "SaaS", "IT")
    questions = db.list_questions()
    results = manual_results(questions)
    for result in results[:5]:
        result["status"] = "Answered"
    db.save_review(vid, "manual", None, [], results, summarize(results), [])
    at = _open("pages/3_Review.py", review_vendor_id=vid)
    assert not at.exception
