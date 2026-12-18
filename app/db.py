"""Postgres persistence for vendors, assessments, documents and the questionnaire.

The connection string comes from DATABASE_URL. The schema is created and
upgraded by ``python -m app.migrate``, which runs before the app starts, so
nothing here issues DDL.

Rows come back as dicts. Timestamps are returned as UTC strings
("YYYY-MM-DD HH:MM:SS") and dates as ISO strings, so pages and exports can
treat them as plain text.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.string import TextLoader
from psycopg_pool import ConnectionPool

from app.vendors import CRITICALITIES

# Tables that hang off a vendor, in the order a vendor's footprint is reported.
VENDOR_TABLES = ("documents", "document_reviews", "assessments")

_pool: Optional[ConnectionPool] = None
_pool_lock = threading.Lock()


def database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Point it at the VRA Postgres database.")
    return url


def _normalize(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _row_factory(cursor: psycopg.Cursor) -> Any:
    make = dict_row(cursor)

    def row(values: Any) -> Dict[str, Any]:
        return {k: _normalize(v) for k, v in make(values).items()}

    return row


def _configure(conn: psycopg.Connection) -> None:
    # Callers encode and decode the json columns themselves, so read them as text.
    conn.adapters.register_loader("json", TextLoader)
    conn.adapters.register_loader("jsonb", TextLoader)
    conn.row_factory = _row_factory


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(
                    database_url(),
                    min_size=1,
                    max_size=int(os.getenv("VRA_DB_POOL_SIZE", "5")),
                    configure=_configure,
                    # A single instance Postgres restarts on node drains, so
                    # check a connection before handing it out.
                    check=ConnectionPool.check_connection,
                    name="vra",
                    open=True,
                )
                atexit.register(close_pool)
    return _pool


def close_pool() -> None:
    """Close the pool. The next query opens a new one against DATABASE_URL."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """One transaction: commits on success, rolls back on an exception."""
    with _get_pool().connection() as conn:
        yield conn


def _insert_default_questions(conn: psycopg.Connection) -> None:
    from app.company_questionnaire import DEFAULT_QUESTIONS, needs_document

    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO questionnaire_questions
                (section, nist_function, weight, text, keywords, requires_document, sort_order)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (area, nist, weight, text, ", ".join(keywords), int(needs_document(text)), i * 10)
                for i, (area, nist, weight, text, keywords) in enumerate(DEFAULT_QUESTIONS, start=1)
            ],
        )


# --- Vendors ------------------------------------------------------------------


def add_vendor(
    name: str,
    category: str,
    owner: str,
    website: str = "",
    notes: str = "",
    contact_name: str = "",
    contact_email: str = "",
    contact_phone: str = "",
    criticality: str = "",
    services_in_use: str = "",
) -> int:
    if criticality and criticality not in CRITICALITIES:
        raise ValueError(f"Criticality must be one of {', '.join(CRITICALITIES)}.")
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO vendors (
                name, category, owner, website, notes, contact_name, contact_email,
                contact_phone, criticality, services_in_use
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                name.strip(),
                category.strip(),
                owner.strip(),
                website.strip(),
                notes.strip(),
                contact_name.strip(),
                contact_email.strip(),
                contact_phone.strip(),
                criticality,
                services_in_use.strip(),
            ),
        ).fetchone()
        return int(row["id"])


def update_vendor(
    vendor_id: int,
    name: str,
    category: str,
    owner: str,
    website: str = "",
    notes: str = "",
    contact_name: str = "",
    contact_email: str = "",
    contact_phone: str = "",
    criticality: str = "",
    services_in_use: str = "",
) -> None:
    if criticality and criticality not in CRITICALITIES:
        raise ValueError(f"Criticality must be one of {', '.join(CRITICALITIES)}.")
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE vendors
            SET name = %s, category = %s, owner = %s, website = %s, notes = %s,
                contact_name = %s, contact_email = %s, contact_phone = %s,
                criticality = %s, services_in_use = %s, updated_at = now()
            WHERE id = %s
            RETURNING id
            """,
            (
                name.strip(),
                category.strip(),
                owner.strip(),
                website.strip(),
                notes.strip(),
                contact_name.strip(),
                contact_email.strip(),
                contact_phone.strip(),
                criticality,
                services_in_use.strip(),
                vendor_id,
            ),
        ).fetchone()
        if not row:
            raise KeyError(vendor_id)


def list_vendors() -> List[Dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT v.*,
                   -- Display number: 1, 2, 3... in the order vendors were added, with no
                   -- gaps after a deletion. `id` stays fixed because documents, reviews
                   -- and assessments all point at it.
                   ROW_NUMBER() OVER (ORDER BY v.id) AS number,
                   latest.tier AS latest_tier,
                   latest.residual AS latest_residual,
                   latest.inherent AS latest_inherent,
                   latest.control AS latest_control,
                   latest.due_date AS next_review,
                   latest.created_at AS last_assessment_at,
                   counts.assessments AS assessment_count,
                   counts.documents AS document_count
            FROM vendors v
            LEFT JOIN LATERAL (
                SELECT a.tier, a.residual, a.inherent, a.control, a.due_date, a.created_at
                FROM assessments a
                WHERE a.vendor_id = v.id AND a.status = 'completed'
                ORDER BY a.id DESC
                LIMIT 1
            ) latest ON true
            LEFT JOIN LATERAL (
                SELECT
                    (SELECT COUNT(*) FROM assessments a WHERE a.vendor_id = v.id) AS assessments,
                    (SELECT COUNT(*) FROM documents d WHERE d.vendor_id = v.id) AS documents
            ) counts ON true
            ORDER BY lower(v.name), v.id
            """
        ).fetchall()


def get_vendor(vendor_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        return conn.execute("SELECT * FROM vendors WHERE id = %s", (vendor_id,)).fetchone()


def _footprint(conn: psycopg.Connection, vendor_id: int) -> Dict[str, int]:
    return {
        table: conn.execute(
            sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE vendor_id = %s").format(sql.Identifier(table)),
            (vendor_id,),
        ).fetchone()["n"]
        for table in VENDOR_TABLES
    }


def vendor_footprint(vendor_id: int) -> Dict[str, int]:
    """How many records belong to a vendor (shown before deleting it)."""
    with connect() as conn:
        return _footprint(conn, vendor_id)


def delete_vendor(vendor_id: int) -> Dict[str, int]:
    """Delete a vendor with its documents (metadata and file bytes), reviews and assessments.

    Everything goes in one transaction through ON DELETE CASCADE. Returns how
    many records of each kind were deleted. Raises KeyError if the vendor
    doesn't exist.
    """
    with connect() as conn:
        # Lock the vendor row so the counts match what the cascade removes.
        if not conn.execute("SELECT 1 FROM vendors WHERE id = %s FOR UPDATE", (vendor_id,)).fetchone():
            raise KeyError(vendor_id)
        deleted = _footprint(conn, vendor_id)
        conn.execute("DELETE FROM vendors WHERE id = %s", (vendor_id,))
    return deleted


# --- Assessments --------------------------------------------------------------


def save_assessment(
    vendor_id: int,
    answers: Dict[str, int],
    scores: Dict[str, Any],
    status: str = "completed",
    evidence: Optional[Dict[str, Any]] = None,
) -> int:
    due = None
    months = scores.get("review_months")
    if months:
        due = date.today() + timedelta(days=int(months) * 30)
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO assessments (
                vendor_id, status, answers_json, inherent, control, residual,
                tier, review_months, recommendation, due_date, evidence_json
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                vendor_id,
                status,
                json.dumps(answers),
                scores.get("inherent"),
                scores.get("control"),
                scores.get("residual"),
                scores.get("tier"),
                scores.get("review_months"),
                scores.get("recommendation"),
                due,
                json.dumps(evidence or {}),
            ),
        ).fetchone()
        return int(row["id"])


def list_assessments(vendor_id: Optional[int] = None) -> List[Dict[str, Any]]:
    query = """
        SELECT a.*, v.name AS vendor_name
        FROM assessments a
        JOIN vendors v ON v.id = a.vendor_id
    """
    params: tuple = ()
    if vendor_id is not None:
        query += " WHERE a.vendor_id = %s"
        params = (vendor_id,)
    query += " ORDER BY a.id DESC"
    with connect() as conn:
        return conn.execute(query, params).fetchall()


def get_assessment(assessment_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT a.*, v.name AS vendor_name, v.category, v.owner
            FROM assessments a
            JOIN vendors v ON v.id = a.vendor_id
            WHERE a.id = %s
            """,
            (assessment_id,),
        ).fetchone()


def portfolio_rows() -> List[Dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT v.name, v.category, v.owner, v.criticality, v.services_in_use,
                   a.tier, a.residual, a.inherent,
                   a.control, a.due_date, a.created_at
            FROM vendors v
            JOIN LATERAL (
                SELECT * FROM assessments a
                WHERE a.vendor_id = v.id AND a.status = 'completed'
                ORDER BY a.id DESC
                LIMIT 1
            ) a ON true
            ORDER BY a.residual DESC NULLS LAST
            """
        ).fetchall()


def latest_answers(vendor_id: int) -> Dict[str, int]:
    """Answers from the vendor's most recent completed assessment, or {}."""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT answers_json FROM assessments
            WHERE vendor_id = %s AND status = 'completed'
            ORDER BY id DESC LIMIT 1
            """,
            (vendor_id,),
        ).fetchone()
    return json.loads(row["answers_json"]) if row else {}


# --- Security documents -------------------------------------------------------
#
# Metadata lives in `documents` and the bytes in `document_files`, so listing
# documents never reads file contents.


def add_document(
    vendor_id: int,
    doc_type: str,
    original_name: str,
    data: bytes,
    content_type: str = "",
    issued_on: Optional[str] = None,
    expires_on: Optional[str] = None,
    notes: str = "",
) -> int:
    """Store the file and its metadata in one transaction."""
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO documents (
                vendor_id, doc_type, original_name, content_type,
                size_bytes, sha256, issued_on, expires_on, notes
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                vendor_id,
                doc_type,
                original_name,
                content_type or "",
                len(data),
                hashlib.sha256(data).hexdigest(),
                issued_on,
                expires_on,
                notes.strip(),
            ),
        ).fetchone()
        conn.execute(
            "INSERT INTO document_files (document_id, content) VALUES (%s, %s)",
            (row["id"], data),
        )
        return int(row["id"])


def list_documents(vendor_id: Optional[int] = None) -> List[Dict[str, Any]]:
    query = """
        SELECT d.*, v.name AS vendor_name
        FROM documents d
        JOIN vendors v ON v.id = d.vendor_id
    """
    params: tuple = ()
    if vendor_id is not None:
        query += " WHERE d.vendor_id = %s"
        params = (vendor_id,)
    query += " ORDER BY d.id DESC"
    with connect() as conn:
        return conn.execute(query, params).fetchall()


def get_document(document_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        return conn.execute("SELECT * FROM documents WHERE id = %s", (document_id,)).fetchone()


def read_document(document_id: int) -> Optional[bytes]:
    with connect() as conn:
        row = conn.execute(
            "SELECT content FROM document_files WHERE document_id = %s", (document_id,)
        ).fetchone()
    return bytes(row["content"]) if row else None


def delete_document(document_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM documents WHERE id = %s", (document_id,))
        return cur.rowcount > 0


# --- Company questionnaire (admin-managed) -----------------------------------

QUESTION_FIELDS = (
    "section", "nist_function", "weight", "text", "keywords", "guidance",
    "requires_document", "sort_order", "active",
)


def list_questions(active_only: bool = True) -> List[Dict[str, Any]]:
    query = "SELECT * FROM questionnaire_questions"
    if active_only:
        query += " WHERE active = 1"
    query += " ORDER BY sort_order, id"
    with connect() as conn:
        return conn.execute(query).fetchall()


def _clean_question(fields: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: fields[k] for k in QUESTION_FIELDS if k in fields}
    for k in ("section", "text", "keywords", "guidance"):
        if k in out:
            out[k] = "" if out[k] is None else str(out[k]).strip()
    for k in ("requires_document", "active"):
        if k in out:
            out[k] = int(bool(out[k]))
    if "sort_order" in out:
        out["sort_order"] = int(out["sort_order"] or 0)
    if "weight" in out:
        out["weight"] = parse_weight(out["weight"])
    if "nist_function" in out:
        from app.company_questionnaire import NIST_FUNCTIONS

        nf = "" if out["nist_function"] is None else str(out["nist_function"]).strip()
        match = next((f for f in NIST_FUNCTIONS if f.lower() == nf.lower()), None)
        if nf and not match:
            raise ValueError(f"NIST function must be one of {', '.join(NIST_FUNCTIONS)} (got '{nf}').")
        out["nist_function"] = match or ""
    if not out.get("text", "x") or not out.get("section", "x"):
        raise ValueError("Every question needs a section and question text.")
    return out


def parse_weight(value: Any) -> float:
    """Weights run from 0 (not scored) to 1. Accepts 0.3, "0.3" or "30%"."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.0
    if isinstance(value, str):
        v = value.strip()
        w = float(v.rstrip("%")) / 100 if v.endswith("%") else float(v)
    else:
        w = float(value)
    if w != w or w < 0 or w > 1:  # NaN or out of range
        raise ValueError(f"Weight must be between 0 and 1 (got {value}).")
    return round(w, 4)


def _log_change(conn, question_id, action, before, after, changed_by) -> None:
    conn.execute(
        """
        INSERT INTO questionnaire_changes (question_id, action, before_json, after_json, changed_by)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (
            question_id,
            action,
            json.dumps(before) if before is not None else None,
            json.dumps(after) if after is not None else None,
            changed_by,
        ),
    )


def _insert_question(conn: psycopg.Connection, data: Dict[str, Any]) -> int:
    query = sql.SQL("INSERT INTO questionnaire_questions ({}) VALUES ({}) RETURNING id").format(
        sql.SQL(", ").join(map(sql.Identifier, data)),
        sql.SQL(", ").join(sql.Placeholder() * len(data)),
    )
    return int(conn.execute(query, tuple(data.values())).fetchone()["id"])


def add_question(fields: Dict[str, Any], changed_by: str = "admin") -> int:
    from app.company_questionnaire import STANDARD_WEIGHT

    data = _clean_question(
        {"keywords": "", "guidance": "", "requires_document": 0, "active": 1,
         "weight": STANDARD_WEIGHT, "nist_function": "", **fields}
    )
    with connect() as conn:
        if "sort_order" not in data:
            top = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS n FROM questionnaire_questions"
            ).fetchone()["n"]
            data["sort_order"] = int(top) + 10
        qid = _insert_question(conn, data)
        _log_change(conn, qid, "add", None, data, changed_by)
        return qid


def update_question(question_id: int, fields: Dict[str, Any], changed_by: str = "admin") -> bool:
    """Apply changed fields; returns False when nothing actually changed."""
    data = _clean_question(fields)
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM questionnaire_questions WHERE id = %s FOR UPDATE", (question_id,)
        ).fetchone()
        if not row:
            raise KeyError(question_id)
        before = {k: row[k] for k in data}
        changed = {k: v for k, v in data.items() if before[k] != v}
        if not changed:
            return False
        sets = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(k)) for k in changed
        )
        conn.execute(
            sql.SQL("UPDATE questionnaire_questions SET {}, updated_at = now() WHERE id = %s").format(sets),
            (*changed.values(), question_id),
        )
        _log_change(conn, question_id, "update", {k: before[k] for k in changed}, changed, changed_by)
        return True


def delete_question(question_id: int, changed_by: str = "admin") -> None:
    with connect() as conn:
        row = conn.execute(
            "DELETE FROM questionnaire_questions WHERE id = %s RETURNING *", (question_id,)
        ).fetchone()
        if row:
            _log_change(conn, question_id, "delete", row, None, changed_by)


def reset_questionnaire(changed_by: str = "admin") -> None:
    """Replace every question with the shipped default set."""
    with connect() as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM questionnaire_questions").fetchone()["n"]
        conn.execute("DELETE FROM questionnaire_questions")
        _insert_default_questions(conn)
        _log_change(conn, None, "reset", {"questions": count}, None, changed_by)


def replace_questionnaire(rows: List[Dict[str, Any]], changed_by: str = "admin") -> int:
    """Bulk import: replace all questions with `rows` (validated first).

    A blank weight imports as 0 (not scored), as a blank weight cell does in
    the scoring workbook.
    """
    from app.company_questionnaire import needs_document

    clean = []
    for i, r in enumerate(rows, start=1):
        r = {"keywords": "", "guidance": "", "active": 1, "sort_order": i * 10,
             "weight": 0, "nist_function": "", **r}
        if "requires_document" not in r or r["requires_document"] in ("", None):
            r["requires_document"] = needs_document(str(r.get("text", "")))
        clean.append(_clean_question(r))
    with connect() as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM questionnaire_questions").fetchone()["n"]
        conn.execute("DELETE FROM questionnaire_questions")
        for data in clean:
            _insert_question(conn, data)
        _log_change(conn, None, "import", {"questions": count}, {"questions": len(clean)}, changed_by)
    return len(clean)


def list_question_changes(limit: int = 200) -> List[Dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM questionnaire_changes ORDER BY id DESC LIMIT %s", (limit,)
        ).fetchall()


# --- Document reviews ---------------------------------------------------------


def save_review(
    vendor_id: int,
    method: str,
    model: Optional[str],
    document_ids: List[int],
    results: List[Dict[str, Any]],
    summary: Dict[str, Any],
    notes: Optional[List[str]] = None,
    responses: Optional[Dict[Any, str]] = None,
    analyst_notes: str = "",
) -> int:
    """Save a review. `responses` defaults to the review's suggested responses."""
    from app.questionnaire_scoring import suggested_response

    if responses is None:
        responses = {r["question_id"]: suggested_response(r["status"]) for r in results}
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO document_reviews
                (vendor_id, method, model, document_ids_json, results_json, summary_json,
                 notes_json, responses_json, analyst_notes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                vendor_id,
                method,
                model,
                json.dumps(document_ids),
                json.dumps(results),
                json.dumps(summary),
                json.dumps(notes or []),
                json.dumps({str(k): v for k, v in responses.items()}),
                (analyst_notes or "").strip(),
            ),
        ).fetchone()
        return int(row["id"])


def update_review_responses(review_id: int, responses: Dict[Any, str]) -> None:
    from app.questionnaire_scoring import RESPONSES

    bad = {v for v in responses.values() if v not in RESPONSES}
    if bad:
        raise ValueError(f"Invalid response(s): {', '.join(sorted(bad))}")
    with connect() as conn:
        conn.execute(
            "UPDATE document_reviews SET responses_json = %s WHERE id = %s",
            (json.dumps({str(k): v for k, v in responses.items()}), review_id),
        )


def _review_row(row: Dict[str, Any]) -> Dict[str, Any]:
    d = dict(row)
    d["documents"] = json.loads(d.pop("document_ids_json") or "[]")
    for k in ("results", "summary", "notes"):
        d[k] = json.loads(d.pop(f"{k}_json") or "null")
    d["responses"] = {int(k): v for k, v in json.loads(d.pop("responses_json") or "{}").items()}
    return d


def list_reviews(vendor_id: int) -> List[Dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM document_reviews WHERE vendor_id = %s ORDER BY id DESC", (vendor_id,)
        ).fetchall()
    return [_review_row(r) for r in rows]


def latest_review(vendor_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM document_reviews WHERE vendor_id = %s ORDER BY id DESC LIMIT 1",
            (vendor_id,),
        ).fetchone()
    return _review_row(row) if row else None
