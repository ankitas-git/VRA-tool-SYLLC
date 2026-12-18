from app.charts import assessment_figures, compliance_figures, trend_figure
from app.questionnaire import CONTROL_QUESTIONS, INHERENT_QUESTIONS
from app.questionnaire_scoring import SATISFACTORY, score_questionnaire

QS = [
    {"id": 1, "section": "Policies", "nist_function": "Govern", "weight": 1.0},
    {"id": 2, "section": "Access", "nist_function": "Protect", "weight": 0.5},
]


def test_assessment_radars_compare_two_assessments():
    latest = {q["id"]: 4 for q in INHERENT_QUESTIONS + CONTROL_QUESTIONS}
    previous = {q["id"]: 2 for q in INHERENT_QUESTIONS + CONTROL_QUESTIONS}
    figures = dict(assessment_figures(latest, previous, "2025 assessment"))
    assert set(figures) == {"Inherent risk profile", "Control strength profile"}
    fig = figures["Inherent risk profile"]
    assert len(fig.data) == 2
    assert fig.data[0].name == "Latest"
    assert list(fig.data[0].r) == [4] * (len(INHERENT_QUESTIONS) + 1)
    assert list(fig.data[1].r) == [2] * (len(INHERENT_QUESTIONS) + 1)
    assert fig.layout.polar.radialaxis.range == (0, 5.0)


def test_compliance_radars_match_workbook_groups():
    score = score_questionnaire(QS, {1: SATISFACTORY, 2: SATISFACTORY})
    figures = dict(compliance_figures(score))
    nist = figures["Vendor compliance by NIST function"]
    areas = figures["Vendor compliance by control area"]
    assert list(nist.data[0].theta) == ["Govern", "Protect", "Govern"]
    assert list(areas.data[0].theta) == ["Policies", "Access", "Policies"]
    assert list(areas.data[0].r) == [1.0, 1.0, 1.0]
    assert nist.layout.polar.radialaxis.range == (0, 1.0)


def test_trend_uses_all_assessments_in_date_order():
    rows = [
        {
            "id": 2,
            "created_at": "2026-06-01 10:00:00",
            "inherent": 4,
            "control": 2,
            "residual": 3,
        },
        {
            "id": 1,
            "created_at": "2025-06-01 10:00:00",
            "inherent": 3,
            "control": 3,
            "residual": 2,
        },
    ]
    fig = trend_figure(rows)
    assert list(fig.data[0].x) == ["2025-06-01 (#1)", "2026-06-01 (#2)"]
    assert [t.name for t in fig.data] == ["Inherent", "Control strength", "Residual"]
