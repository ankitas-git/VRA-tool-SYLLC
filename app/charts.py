"""Radar charts for assessment risk and questionnaire compliance."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import plotly.graph_objects as go

NAVY = "#113a69"
BLUE = "#3c78a8"
GOLD = "#d99a2b"
GRID = "#dbe3ef"
TEXT = "#263445"

SHORT_LABELS = {
    "data_sensitivity": "Data sensitivity",
    "data_volume": "Data volume",
    "system_access": "System access",
    "business_criticality": "Business criticality",
    "fourth_party": "Fourth parties",
    "soc2_iso": "Assurance",
    "encryption": "Encryption",
    "identity": "Identity",
    "incident_response": "Incident response",
    "privacy": "Privacy terms",
    "bcp": "BCP / DR",
}


def _radar(
    title: str,
    labels: Sequence[str],
    series: Sequence[Dict[str, Any]],
    ceiling: float,
    tick_suffix: str = "",
    value_format: str = ".2f",
    height: int = 380,
) -> go.Figure:
    """Build a closed radar chart."""
    if not labels:
        raise ValueError("A radar chart needs at least one axis")
    theta = list(labels) + [labels[0]]
    fig = go.Figure()
    for i, item in enumerate(series):
        values = list(item["values"])
        fig.add_trace(
            go.Scatterpolar(
                r=values + [values[0]],
                theta=theta,
                mode="lines+markers",
                name=item["name"],
                line=dict(
                    color=item.get("color", NAVY),
                    width=2,
                    dash="solid" if i == 0 else "dash",
                ),
                marker=dict(size=5),
                fill="toself" if i == 0 else "none",
                opacity=0.72 if i == 0 else 1.0,
                hovertemplate=(
                    "%{theta}<br>%{r:"
                    + value_format
                    + "}"
                    + tick_suffix
                    + "<extra>%{fullData.name}</extra>"
                ),
            )
        )
    ticks = [ceiling * i / 5 for i in range(6)]
    if tick_suffix == "%":
        tick_text = [f"{int(t * 100)}%" for t in ticks]
    else:
        tick_text = [f"{t:g}" for t in ticks]
    fig.update_layout(
        title=dict(text=title, x=0, xanchor="left", font=dict(size=16, color=NAVY)),
        height=height,
        margin=dict(l=75, r=75, t=70, b=45),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXT, size=12),
        showlegend=len(series) > 1,
        legend=dict(orientation="h", yanchor="bottom", y=1.04, x=0),
        polar=dict(
            bgcolor="rgba(0,0,0,0)",
            radialaxis=dict(
                range=[0, ceiling],
                tickvals=ticks,
                ticktext=tick_text,
                tickfont=dict(size=9),
                gridcolor=GRID,
                linecolor=GRID,
            ),
            angularaxis=dict(
                tickfont=dict(size=11),
                gridcolor=GRID,
                linecolor=GRID,
                rotation=90,
                direction="clockwise",
            ),
        ),
    )
    return fig


def assessment_figures(
    answers: Dict[str, Any],
    previous: Optional[Dict[str, Any]] = None,
    previous_label: str = "Previous",
) -> List[Tuple[str, go.Figure]]:
    """Inherent and control radars, with an optional earlier assessment."""
    from app.questionnaire import CONTROL_QUESTIONS, INHERENT_QUESTIONS

    figures = []
    for title, questions in (
        ("Inherent risk profile", INHERENT_QUESTIONS),
        ("Control strength profile", CONTROL_QUESTIONS),
    ):
        labels = [SHORT_LABELS.get(q["id"], q["domain"]) for q in questions]
        series = [
            {
                "name": "Latest",
                "values": [answers.get(q["id"]) for q in questions],
                "color": NAVY,
            }
        ]
        if previous is not None:
            series.append(
                {
                    "name": previous_label,
                    "values": [previous.get(q["id"]) for q in questions],
                    "color": GOLD,
                }
            )
        figures.append((title, _radar(title, labels, series, 5.0)))
    return figures


def compliance_figures(score: Dict[str, Any]) -> List[Tuple[str, go.Figure]]:
    """NIST and control-area radars from score_review output."""
    figures = []
    for title, groups in (
        ("Vendor compliance by NIST function", score["by_nist_function"]),
        ("Vendor compliance by control area", score["by_control_area"]),
    ):
        labels = [g["name"] for g in groups]
        values = [g["score"] if g["score"] is not None else 0 for g in groups]
        figures.append(
            (
                title,
                _radar(
                    title,
                    labels,
                    [{"name": "Compliance", "values": values, "color": NAVY}],
                    1.0,
                    tick_suffix="%",
                    value_format=".0%",
                    height=420,
                ),
            )
        )
    return figures


def trend_figure(assessments: Iterable[Dict[str, Any]]) -> go.Figure:
    """Inherent, control and residual scores across completed assessments."""
    rows = sorted(assessments, key=lambda a: (a.get("created_at") or "", a["id"]))
    labels = [f"{str(a.get('created_at') or '')[:10]} (#{a['id']})" for a in rows]
    fig = go.Figure()
    for key, name, color in (
        ("inherent", "Inherent", GOLD),
        ("control", "Control strength", BLUE),
        ("residual", "Residual", NAVY),
    ):
        fig.add_trace(
            go.Scatter(
                x=labels,
                y=[a.get(key) for a in rows],
                mode="lines+markers",
                name=name,
                line=dict(color=color, width=2),
                hovertemplate="%{x}<br>%{y:.2f} / 5<extra>%{fullData.name}</extra>",
            )
        )
    fig.update_layout(
        height=320,
        margin=dict(l=45, r=30, t=25, b=60),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXT, size=12),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
        yaxis=dict(title="Score", range=[0, 5], gridcolor=GRID),
        xaxis=dict(title="Assessment", gridcolor=GRID),
    )
    return fig
