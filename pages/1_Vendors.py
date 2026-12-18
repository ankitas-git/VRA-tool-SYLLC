from __future__ import annotations

import json
from typing import Any, Dict, Optional

import pandas as pd
import streamlit as st

from app import charts
from app.db import (
    add_vendor,
    delete_vendor,
    get_vendor,
    latest_review,
    list_assessments,
    list_questions,
    list_vendors,
    update_vendor,
    vendor_footprint,
)
from app.questionnaire_scoring import fmt_pct, score_review
from app.ui import page_chrome
from app.vendors import (
    CATEGORIES,
    CRITICALITIES,
    find_duplicates,
    risk_detail,
    risk_label,
)

page_chrome("Vendors")
st.title("Vendors")
st.caption(
    "Vendor directory, assessment history and current risk. Select a row to open it."
)

if flash := st.session_state.pop("vendor_flash", ""):
    st.success(flash)


def _options(options: list[str], current: str) -> list[str]:
    return options if not current or current in options else [current, *options]


def _vendor_fields(
    values: Optional[Dict[str, Any]] = None, prefix: str = ""
) -> Dict[str, str]:
    """Add/edit fields. Values are keyed so add and edit forms don't collide."""
    v = values or {}
    name = st.text_input(
        "Legal / product name *",
        value=v.get("name", ""),
        key=f"{prefix}name",
        placeholder="Acme Cloud Inc.",
    )
    c1, c2 = st.columns(2)
    with c1:
        category = st.selectbox(
            "Category",
            _options(CATEGORIES, v.get("category", "")),
            index=_options(CATEGORIES, v.get("category", "")).index(
                v.get("category") or "SaaS"
            ),
            key=f"{prefix}category",
        )
        owner = st.text_input(
            "Internal owner",
            value=v.get("owner", ""),
            key=f"{prefix}owner",
            placeholder="Name or team",
        )
        criticality_options = ["", *CRITICALITIES]
        current_criticality = v.get("criticality", "") or ""
        if current_criticality not in criticality_options:
            criticality_options.insert(0, current_criticality)
        criticality = st.selectbox(
            "Business criticality",
            criticality_options,
            index=criticality_options.index(current_criticality),
            format_func=lambda c: c or "Not set",
            key=f"{prefix}criticality",
            help=(
                "The business impact if this vendor is unavailable or compromised. "
                "This is separate from the calculated assessment risk."
            ),
        )
    with c2:
        website = st.text_input(
            "Website",
            value=v.get("website", ""),
            key=f"{prefix}website",
            placeholder="https://example.com",
        )
        contact_name = st.text_input(
            "Vendor contact",
            value=v.get("contact_name", ""),
            key=f"{prefix}contact_name",
            placeholder="Security or account contact",
        )
        contact_email = st.text_input(
            "Contact email",
            value=v.get("contact_email", ""),
            key=f"{prefix}contact_email",
        )
        contact_phone = st.text_input(
            "Contact phone",
            value=v.get("contact_phone", ""),
            key=f"{prefix}contact_phone",
        )
    services_in_use = st.text_area(
        "Services in use",
        value=v.get("services_in_use", ""),
        key=f"{prefix}services",
        height=70,
        placeholder="e.g. Payroll processing, employee PII, SSO integration",
    )
    notes = st.text_area(
        "Notes",
        value=v.get("notes", ""),
        key=f"{prefix}notes",
        height=70,
    )
    return {
        "name": name,
        "category": category,
        "owner": owner,
        "website": website,
        "notes": notes,
        "contact_name": contact_name,
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "criticality": criticality,
        "services_in_use": services_in_use,
    }


def _save_new(payload: Dict[str, str]) -> None:
    add_vendor(**payload)
    st.session_state["vendor_flash"] = f"Added {payload['name']}."
    st.session_state.pop("pending_vendor", None)
    st.session_state.pop("pending_duplicates", None)


vendors = list_vendors()
with st.expander("Add a vendor", expanded=not vendors):
    with st.form("new_vendor", clear_on_submit=True):
        new_vendor = _vendor_fields()
        if st.form_submit_button("Save vendor", type="primary"):
            if not new_vendor["name"].strip():
                st.error("Name is required.")
            else:
                duplicates = find_duplicates(
                    vendors,
                    new_vendor["name"],
                    new_vendor["website"],
                    new_vendor["contact_email"],
                )
                if duplicates:
                    st.session_state["pending_vendor"] = new_vendor
                    st.session_state["pending_duplicates"] = duplicates
                else:
                    _save_new(new_vendor)
                    st.rerun()

if pending := st.session_state.get("pending_vendor"):
    st.warning(
        f"Possible duplicate vendor(s) for **{pending['name']}**. Check before adding."
    )
    st.dataframe(
        pd.DataFrame(st.session_state.get("pending_duplicates", [])),
        width="stretch",
        hide_index=True,
    )
    p1, p2 = st.columns(2)
    if p1.button("Add anyway", type="primary"):
        _save_new(pending)
        st.rerun()
    if p2.button("Cancel"):
        st.session_state.pop("pending_vendor", None)
        st.session_state.pop("pending_duplicates", None)
        st.rerun()

st.subheader("Directory")
if not vendors:
    st.info("No vendors yet. Add the first one above.")
    st.stop()

f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
search = (
    f1.text_input(
        "Search",
        placeholder="Name, owner, services, contact or website",
        key="vendor_search",
    )
    .strip()
    .lower()
)
category_options = sorted(
    set(CATEGORIES) | {v["category"] for v in vendors if v["category"]}
)
category_filter = f2.selectbox(
    "Category", ["All", *category_options], key="vendor_category_filter"
)
criticality_filter = f3.selectbox(
    "Criticality", ["All", *CRITICALITIES], key="vendor_criticality_filter"
)
risk_filter = f4.selectbox(
    "Risk",
    ["All", "Not assessed", "Critical", "High", "Moderate", "Low"],
    key="vendor_risk_filter",
)


def matches(v: Dict[str, Any]) -> bool:
    haystack = " ".join(
        str(v.get(k, ""))
        for k in (
            "name",
            "owner",
            "services_in_use",
            "contact_name",
            "contact_email",
            "website",
        )
    ).lower()
    if search and search not in haystack:
        return False
    if category_filter != "All" and v["category"] != category_filter:
        return False
    if criticality_filter != "All" and v["criticality"] != criticality_filter:
        return False
    if risk_filter == "Not assessed" and v["latest_tier"]:
        return False
    if risk_filter not in ("All", "Not assessed") and v["latest_tier"] != risk_filter:
        return False
    return True


filtered = [v for v in vendors if matches(v)]
st.caption(
    f"{len(filtered)} of {len(vendors)} vendors. Select a row to open its history."
)
if not filtered:
    st.info("No vendors match these filters.")
    st.stop()

rows = []
for v in filtered:
    assessed = (v.get("last_assessment_at") or "")[:10]
    rows.append(
        {
            "vendor_id": v["id"],
            "Vendor": v["name"],
            "Owner": v["owner"] or "Not set",
            "Criticality": v["criticality"] or "Not set",
            "Services in use": v["services_in_use"] or "Not set",
            "Residual": v["latest_residual"],
            "Risk": v["latest_tier"] or "Not assessed",
            "Last assessment": assessed or "Not yet",
            "Category": v["category"] or "Not set",
            "Next review": v["next_review"] or "Not scheduled",
            "Assessments": v["assessment_count"],
        }
    )
directory = pd.DataFrame(rows)
selection = st.dataframe(
    directory,
    width="stretch",
    hide_index=True,
    on_select="rerun",
    selection_mode="single-row",
    key="vendor_directory",
    column_config={
        "vendor_id": None,
        "Residual": st.column_config.NumberColumn(
            "Residual / 5",
            format="%.2f",
            help="Residual risk from the latest completed assessment. Higher means more risk.",
        ),
        "Services in use": st.column_config.TextColumn(width="large"),
    },
)

selected_id = None
if selection and selection.selection.rows:
    position = selection.selection.rows[0]
    if position < len(filtered):
        selected_id = int(filtered[position]["id"])
if selected_id is None:
    remembered = st.session_state.get("open_vendor_id")
    if remembered in {v["id"] for v in filtered}:
        selected_id = remembered
if selected_id is None:
    st.info("Select a vendor row to see its details and assessment history.")
    st.stop()
st.session_state["open_vendor_id"] = selected_id


def _assessment_label(a: Dict[str, Any]) -> str:
    when = (a.get("created_at") or "")[:10]
    residual = f"{a['residual']:.2f}" if a.get("residual") is not None else "n/a"
    return f"#{a['id']} · {when} · {a.get('tier') or 'draft'} · {residual}"


def _radar_columns(figures) -> None:
    cols = st.columns(len(figures))
    for col, (_, figure) in zip(cols, figures):
        with col:
            st.plotly_chart(figure, width="stretch", config={"displayModeBar": False})


vendor = get_vendor(selected_id)
summary = next(v for v in vendors if v["id"] == selected_id)
assessments = list_assessments(selected_id)
completed = [a for a in assessments if a["status"] == "completed"]

st.divider()
heading, close = st.columns([6, 1])
heading.subheader(vendor["name"])
if close.button("Close"):
    st.session_state.pop("open_vendor_id", None)
    st.rerun()
if vendor["criticality"] or vendor["category"]:
    st.caption(" · ".join(x for x in (vendor["criticality"], vendor["category"]) if x))
st.caption(risk_detail(summary).replace("\n", "  \n"))

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Criticality", vendor["criticality"] or "Not set")
m2.metric("Last risk", risk_label(summary))
m3.metric("Last assessed", (summary.get("last_assessment_at") or "")[:10] or "Not yet")
m4.metric("Assessments", len(assessments))
m5.metric("Next review", summary.get("next_review") or "Not scheduled")

b1, b2, b3 = st.columns(3)
if b1.button("Run new assessment", type="primary", key=f"assess_{selected_id}"):
    st.session_state["assessment_vendor_id"] = selected_id
    st.switch_page("pages/4_Assess.py")
if b2.button("Documents", key=f"docs_{selected_id}"):
    st.session_state["documents_vendor_id"] = selected_id
    st.switch_page("pages/2_Documents.py")
if b3.button("Document review", key=f"review_{selected_id}"):
    st.session_state["review_vendor_id"] = selected_id
    st.switch_page("pages/3_Review.py")

tab_overview, tab_assessments, tab_compliance = st.tabs(
    ["Overview", "Assessments", "Compliance"]
)

with tab_overview:
    c1, c2 = st.columns(2)
    with c1:
        st.write("**Vendor contact**", vendor["contact_name"] or "Not set")
        st.write("**Email**", vendor["contact_email"] or "Not set")
        st.write("**Phone**", vendor["contact_phone"] or "Not set")
        st.write("**Website**", vendor["website"] or "Not set")
    with c2:
        st.write("**Internal owner**", vendor["owner"] or "Not set")
        st.write("**Category**", vendor["category"] or "Not set")
        st.write("**Services in use**", vendor["services_in_use"] or "Not set")
        st.write("**Notes**", vendor["notes"] or "Not set")

    with st.expander("Edit vendor"):
        with st.form(f"edit_vendor_{selected_id}"):
            edited = _vendor_fields(vendor, prefix=f"edit_{selected_id}_")
            if st.form_submit_button("Save changes", type="primary"):
                if not edited["name"].strip():
                    st.error("Name is required.")
                else:
                    update_vendor(selected_id, **edited)
                    duplicates = find_duplicates(
                        vendors,
                        edited["name"],
                        edited["website"],
                        edited["contact_email"],
                        exclude_id=selected_id,
                    )
                    st.session_state["vendor_flash"] = f"Saved {edited['name']}." + (
                        " Check possible duplicate vendor(s) in the directory."
                        if duplicates
                        else ""
                    )
                    st.rerun()

with tab_assessments:
    if not assessments:
        st.info("No assessments yet. Use Run new assessment above.")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "ID": a["id"],
                        "Date": (a.get("created_at") or "")[:10],
                        "Status": a["status"],
                        "Inherent": a["inherent"],
                        "Control": a["control"],
                        "Residual": a["residual"],
                        "Tier": a["tier"],
                        "Next review": a["due_date"],
                    }
                    for a in assessments
                ]
            ),
            width="stretch",
            hide_index=True,
            column_config={
                "Inherent": st.column_config.NumberColumn(format="%.2f"),
                "Control": st.column_config.NumberColumn(format="%.2f"),
                "Residual": st.column_config.NumberColumn(format="%.2f"),
            },
        )
        if completed:
            latest = completed[0]
            previous = None
            if len(completed) > 1:
                compare_options = {_assessment_label(a): a for a in completed[1:]}
                choice = st.selectbox(
                    "Compare latest with",
                    list(compare_options),
                    key=f"compare_{selected_id}",
                )
                previous = compare_options[choice]
            latest_answers = json.loads(latest["answers_json"] or "{}")
            previous_answers = (
                json.loads(previous["answers_json"] or "{}") if previous else None
            )
            _radar_columns(
                charts.assessment_figures(
                    latest_answers,
                    previous_answers,
                    previous_label=(
                        _assessment_label(previous) if previous else "Previous"
                    ),
                )
            )
            if len(completed) > 1:
                st.write(
                    "**Year-over-year scores**",
                )
                st.plotly_chart(
                    charts.trend_figure(completed),
                    width="stretch",
                    config={"displayModeBar": False},
                )
            st.caption(latest["recommendation"] or "")

with tab_compliance:
    review = latest_review(selected_id)
    if not review:
        st.info("No questionnaire review yet. Run one from Document review.")
    else:
        score = score_review(review, list_questions())
        c1, c2, c3 = st.columns(3)
        c1.metric("Questionnaire score", fmt_pct(score["overall"]))
        c2.metric("Points", f"{score['actual']:.1f} / {score['possible']:.1f}")
        c3.metric("Review date", (review.get("created_at") or "")[:10])
        _radar_columns(charts.compliance_figures(score))

with st.expander("Delete a vendor"):
    st.warning(
        f"This permanently deletes **{vendor['name']}** and everything recorded for it. "
        "This can't be undone."
    )
    counts = vendor_footprint(selected_id)
    st.caption(
        f"{counts['documents']} document(s), {counts['document_reviews']} review(s), "
        f"{counts['assessments']} assessment(s)."
    )
    typed = st.text_input(
        "Type the vendor's name to confirm", key=f"delete_{selected_id}"
    )
    if st.button(
        "Delete vendor",
        type="primary",
        disabled=typed.strip() != vendor["name"].strip(),
    ):
        delete_vendor(selected_id)
        st.session_state.pop("open_vendor_id", None)
        st.session_state["vendor_flash"] = f"Deleted {vendor['name'].rstrip('.')}."
        st.rerun()
