from __future__ import annotations

import streamlit as st

from app import charts
from app.db import latest_review, list_documents, list_questions, list_vendors, save_assessment
from app.questionnaire_scoring import fmt_pct, score_review
from app.documents import evidence_gaps, required_doc_types
from app.questionnaire import CONTROL_QUESTIONS, INHERENT_QUESTIONS, questions_by_id
from app.scoring import score_assessment
from app.ui import checklist_table, page_chrome, upload_form

page_chrome("Run assessment")
st.title("Run assessment")

vendors = list_vendors()
if not vendors:
    st.warning("Add a vendor first.")
    st.stop()

options = {f"{v['name']} (#{v['number']})": v["id"] for v in vendors}
wanted = st.session_state.get("assessment_vendor_id")
labels = list(options)
default_index = next((i for i, label in enumerate(labels) if options[label] == wanted), 0)
label = st.selectbox("Vendor", labels, index=default_index)
vendor_id = options[label]
st.session_state["assessment_vendor_id"] = vendor_id
st.page_link("pages/1_Vendors.py", label="Back to vendor directory", icon="🏢")

answers = {}

st.subheader("Inherent risk")
st.caption("What could go wrong given the data, access, and business dependency.")
for q in INHERENT_QUESTIONS:
    labels = [c["label"] for c in q["choices"]]
    picked = st.radio(q["prompt"], labels, key=q["id"])
    answers[q["id"]] = next(c["value"] for c in q["choices"] if c["label"] == picked)

st.subheader("Control environment")
st.caption("Evidence of how the vendor reduces that risk.")
for q in CONTROL_QUESTIONS:
    labels = [c["label"] for c in q["choices"]]
    picked = st.radio(q["prompt"], labels, key=q["id"])
    answers[q["id"]] = next(c["value"] for c in q["choices"] if c["label"] == picked)

st.subheader("Security documents")
st.caption(
    "Upload the vendor's security evidence. The request list follows the inherent-risk "
    "answers above, and strong control answers are checked against what is on file."
)
inherent_answers = {q["id"]: answers[q["id"]] for q in INHERENT_QUESTIONS}
control_answers = {q["id"]: answers[q["id"]] for q in CONTROL_QUESTIONS}
required = required_doc_types(inherent_answers)
docs = [dict(d) for d in list_documents(vendor_id)]
rows = checklist_table(required, docs)
outstanding = [r for r in rows if r["status"] in ("Missing", "Expired")]
if outstanding:
    st.warning("Please upload: " + ", ".join(r["document"] for r in outstanding) + ".")
with st.expander("Upload a document", expanded=bool(outstanding)):
    upload_form(
        vendor_id,
        key=f"assess_{vendor_id}",
        default_type=outstanding[0]["doc_type"] if outstanding else None,
    )

review = latest_review(vendor_id)
q_score = score_review(review, list_questions()) if review else None
if review:
    st.info(
        f"Latest questionnaire review (#{review['id']}, {review['created_at']}): "
        f"weighted score **{fmt_pct(q_score['overall'])}** "
        f"({q_score['actual']:.1f} of {q_score['possible']:.1f} points), "
        f"{review['summary']['coverage_pct']}% document coverage."
    )
else:
    st.caption("No questionnaire review yet for this vendor. Run one on the Review page.")
st.page_link("pages/3_Review.py", label="Review documents against the questionnaire", icon="🔍")

gaps = evidence_gaps(control_answers, docs)
qmap = questions_by_id()
for g in gaps:
    st.warning(
        f"**Unverified claim** — {qmap[g['question_id']]['prompt']} "
        f"No current supporting document. Upload one of: {', '.join(g['needs_one_of'])}."
    )

if st.button("Score and save", type="primary"):
    scores = score_assessment(answers)
    evidence = {
        "requested": required,
        "outstanding": [r["doc_type"] for r in outstanding],
        "document_ids": [d["id"] for d in docs],
        "gaps": gaps,
        "questionnaire_review_id": review["id"] if review else None,
        "questionnaire_coverage_pct": review["summary"]["coverage_pct"] if review else None,
        "questionnaire_score": q_score["overall"] if q_score else None,
        "questionnaire_score_by_nist": (
            {g["name"]: g["score"] for g in q_score["by_nist_function"]} if q_score else None
        ),
    }
    assessment_id = save_assessment(vendor_id, answers, scores, evidence=evidence)
    st.success(f"Saved assessment #{assessment_id}")
    if outstanding or gaps:
        st.warning(
            f"Saved with {len(outstanding)} outstanding document(s) and "
            f"{len(gaps)} unverified control claim(s)."
        )
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Inherent", scores["inherent"])
    c2.metric("Control strength", scores["control"])
    c3.metric("Residual", scores["residual"])
    c4.metric("Tier", scores["tier"])
    st.write(f"Reassess in **{scores['review_months']} months**.")
    st.info(scores["recommendation"])
    figures = charts.assessment_figures(answers)
    cols = st.columns(len(figures))
    for col, (_, figure) in zip(cols, figures):
        with col:
            st.plotly_chart(figure, width="stretch", config={"displayModeBar": False})
