"""Vendor metadata and duplicate-check helpers."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

# Business criticality follows the usual Low/Moderate/High impact tiers, plus Critical.
CRITICALITIES = ["Low", "Moderate", "High", "Critical"]
CATEGORIES = [
    "SaaS",
    "Cloud / hosting",
    "Infrastructure",
    "Managed service provider",
    "Professional services",
    "Consulting",
    "Supplier",
    "Contractor / staffing",
    "Payments",
    "Financial services / insurance",
    "HR / payroll",
    "Legal / compliance",
    "Telecommunications",
    "Facilities",
    "Logistics",
    "Marketing",
    "Other",
]

_LEGAL_SUFFIXES = re.compile(
    r"\b(incorporated|inc|llc|ltd|limited|corp|corporation|company|co|gmbh|plc)\b\.?",
    re.IGNORECASE,
)


def normalize_vendor_name(value: str) -> str:
    """Lowercase a name and drop punctuation and legal suffixes for matching."""
    text = _LEGAL_SUFFIXES.sub(" ", value or "")
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def website_domain(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    return (urlparse(value).hostname or "").lower().removeprefix("www.")


def email_domain(value: str) -> str:
    value = (value or "").strip().lower()
    return value.rsplit("@", 1)[1] if "@" in value else ""


def find_duplicates(
    vendors: Iterable[Dict[str, Any]],
    name: str,
    website: str = "",
    contact_email: str = "",
    exclude_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Return likely duplicate vendors with the matching reason."""
    wanted_name = normalize_vendor_name(name)
    wanted_domains = {
        d for d in (website_domain(website), email_domain(contact_email)) if d
    }
    matches = []
    for vendor in vendors:
        if exclude_id is not None and int(vendor["id"]) == int(exclude_id):
            continue
        other_name = normalize_vendor_name(vendor["name"])
        other_domains = {
            d
            for d in (
                website_domain(vendor.get("website", "")),
                email_domain(vendor.get("contact_email", "")),
            )
            if d
        }
        reasons = []
        if wanted_name and wanted_name == other_name:
            reasons.append("same name")
        elif wanted_name and other_name:
            similar = SequenceMatcher(None, wanted_name, other_name).ratio() >= 0.9
            contained = min(len(wanted_name), len(other_name)) >= 5 and (
                wanted_name in other_name or other_name in wanted_name
            )
            if similar or contained:
                reasons.append("similar name")
        if wanted_domains and wanted_domains & other_domains:
            reasons.append("same domain")
        if reasons:
            matches.append(
                {
                    "id": vendor["id"],
                    "number": vendor.get("number"),
                    "name": vendor["name"],
                    "category": vendor.get("category", ""),
                    "owner": vendor.get("owner", ""),
                    "reason": " and ".join(reasons),
                }
            )
    return sorted(
        matches, key=lambda m: (m["reason"] != "same name", m["name"].lower())
    )


def risk_label(vendor: Dict[str, Any]) -> str:
    """One-line risk rating for a vendor row."""
    if vendor.get("latest_residual") is None or not vendor.get("latest_tier"):
        return "Not assessed"
    return f"{float(vendor['latest_residual']):.2f} / 5 · {vendor['latest_tier']}"


def risk_detail(vendor: Dict[str, Any]) -> str:
    """Two-line summary used next to the score and in chart hover labels."""
    if vendor.get("latest_residual") is None or not vendor.get("latest_tier"):
        return "No completed assessment yet"
    assessed = (vendor.get("last_assessment_at") or "")[:10] or "date unknown"
    return (
        f"Residual {float(vendor['latest_residual']):.2f} / 5 ({vendor['latest_tier']}) "
        f"· Inherent {float(vendor.get('latest_inherent') or 0):.2f} "
        f"· Controls {float(vendor.get('latest_control') or 0):.2f}\n"
        f"Assessed {assessed}"
    )
