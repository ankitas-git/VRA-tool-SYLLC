from app import db
from app.vendors import (
    find_duplicates,
    normalize_vendor_name,
    risk_detail,
    risk_label,
    website_domain,
)


def test_normalize_name_and_domain():
    assert normalize_vendor_name("Acme Cloud, Inc.") == "acme cloud"
    assert website_domain("https://www.Example.com/login") == "example.com"
    assert website_domain("example.com") == "example.com"


def test_duplicate_warnings():
    vendors = [
        {
            "id": 1,
            "number": 1,
            "name": "Acme Cloud Inc.",
            "website": "https://acme.example",
            "contact_email": "security@acme.example",
            "category": "SaaS",
            "owner": "IT",
        },
        {
            "id": 2,
            "number": 2,
            "name": "Other Co",
            "website": "",
            "contact_email": "",
            "category": "Supplier",
            "owner": "Ops",
        },
    ]
    assert find_duplicates(vendors, "Acme Cloud LLC")[0]["id"] == 1
    assert (
        find_duplicates(vendors, "New", "https://acme.example")[0]["reason"]
        == "same domain"
    )
    assert find_duplicates(vendors, "New", contact_email="person@acme.example")
    assert find_duplicates(vendors, "Completely Different") == []
    assert find_duplicates(vendors, "Acme Cloud", exclude_id=1) == []


def test_vendor_details_and_assessment_history(tmp_db):
    vid = db.add_vendor(
        "Acme",
        "SaaS",
        "IT",
        website="https://acme.example",
        contact_name="Security team",
        contact_email="security@acme.example",
        contact_phone="555-0100",
        criticality="High",
        services_in_use="Payroll and employee PII",
    )
    db.update_vendor(
        vid,
        "Acme",
        "Supplier",
        "Procurement",
        contact_name="Accounts",
        criticality="Critical",
        services_in_use="Payroll",
    )
    vendor = db.get_vendor(vid)
    assert vendor["category"] == "Supplier"
    assert vendor["contact_name"] == "Accounts"
    assert vendor["criticality"] == "Critical"
    assert vendor["services_in_use"] == "Payroll"

    db.save_assessment(
        vid,
        {"data_sensitivity": 2},
        {
            "tier": "Low",
            "residual": 1.5,
            "inherent": 2.0,
            "control": 4.0,
            "review_months": 36,
        },
    )
    db.save_assessment(
        vid,
        {"data_sensitivity": 5},
        {
            "tier": "High",
            "residual": 3.6,
            "inherent": 4.5,
            "control": 2.0,
            "review_months": 12,
        },
    )
    row = db.list_vendors()[0]
    assert row["assessment_count"] == 2
    assert row["latest_tier"] == "High"
    assert row["latest_residual"] == 3.6
    assert row["last_assessment_at"]
    assert risk_label(row) == "3.60 / 5 · High"
    assert "Inherent 4.50" in risk_detail(row)
    assert [a["id"] for a in db.list_assessments(vid)] == [2, 1]
