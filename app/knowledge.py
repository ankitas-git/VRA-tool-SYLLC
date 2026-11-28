"""SYLLC knowledge base: reference material for the AI review.

Admins upload SYLLC's own material (security standards, contract clauses,
regulatory guidance, past assessment notes). Each file is stored in Postgres
with its extracted text, which is also split into passages that Postgres
full-text search indexes.

How the review uses it (`review_reference`):

* While the total text is under FULL_TEXT_CHARS, the review sends every
  document whole, cached, so nothing can be missed by retrieval. This is
  Anthropic's advice for knowledge bases under about 200k tokens.
* Past that, each batch of questions gets the passages search finds for it.

Search is hybrid when VOYAGE_API_KEY is set:

* Keyword: Postgres full-text search, ranked by how many of the query's
  distinct terms a passage contains (English stemming), then ts_rank_cd.
  Finds exact terms like "FIDO2" or "SOC 2".
* Meaning: Voyage embeddings in pgvector (HNSW, cosine). Finds passages that
  say the same thing in other words.
* The two rankings are merged with reciprocal rank fusion.

Without the key, search is keyword only. Passages uploaded before the key
existed are embedded with embed_missing, from the Knowledge Base page.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app import db, embeddings
from app.extract import extract_text
from app.review import Reference

log = logging.getLogger(__name__)

CATEGORIES = [
    "Policies & standards",
    "Contract & legal",
    "Regulatory guidance",
    "Past assessments",
    "Other",
]
# What extract_text can read. Images and legacy Office files have no text to index.
KB_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".csv", ".txt"}

CHUNK_CHARS = 1500  # about 250 words
# Up to this much extracted text, the review gets the whole knowledge base,
# cached. About 75k tokens, which leaves most of the context for vendor
# documents. Past it, the review falls back to retrieving passages per batch.
FULL_TEXT_CHARS = 300_000
RETRIEVE_PER_QUESTION = 3
RETRIEVE_MAX_CHARS = 40_000  # per batch of questions, about 10k tokens
# Reciprocal rank fusion constant, the usual 60.
RRF_K = 60
# Cosine similarity below which a meaning-based match is dropped. A starting
# point, not tuned on SYLLC material yet. VRA_KB_MIN_SIMILARITY overrides it.
MIN_SIMILARITY = 0.3
OVERLAP_CHARS = 300  # carry a short trailing paragraph into the next passage

# Question wording that says nothing about the topic. Postgres drops common
# English stopwords itself.
_QUERY_STOPWORDS = {
    "please", "provide", "describe", "explain", "detail", "details", "attach", "upload",
    "vendor", "vendors", "company", "organization", "organisation", "yes", "also",
    "including", "include", "ensure", "copy", "would", "could", "may", "use", "used",
}

_MARKER = re.compile(r"^\[(Page \d+|Sheet: [^\]]+)\]$")


# --- Chunking -----------------------------------------------------------------


def _split_long(para: str, limit: int) -> List[str]:
    """Split a paragraph longer than `limit` at sentence ends where possible."""
    out = []
    while len(para) > limit:
        cut = para.rfind(". ", 0, limit)
        cut = cut + 1 if cut > limit // 3 else limit
        out.append(para[:cut].strip())
        para = para[cut:].strip()
    if para:
        out.append(para)
    return out


def _span(locations: List[str]) -> str:
    """'Page 3', 'Pages 3-4', or 'Sheet: Controls', for the paragraphs in a passage."""
    locs = [loc for loc in dict.fromkeys(locations) if loc]
    if len(locs) <= 1:
        return locs[0] if locs else ""
    first, last = locs[0], locs[-1]
    if first.startswith("Page ") and last.startswith("Page "):
        return f"Pages {first[5:]}-{last[5:]}"
    return f"{first} to {last}"


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP_CHARS) -> List[Tuple[str, str]]:
    """Split extracted text into (location, passage) pairs.

    Paragraphs are packed into passages of about `size` characters. When a
    passage ends on a paragraph shorter than `overlap`, that paragraph also
    starts the next one, so a heading or short lead-in is not cut off from
    what follows. `[Page N]` and `[Sheet: X]` markers from the extractor give
    each passage the page or sheet range it covers.
    """
    paras: List[Tuple[str, str]] = []
    location = ""
    for block in re.split(r"\n\s*\n", text):
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        while lines and _MARKER.match(lines[0].strip()):
            location = _MARKER.match(lines[0].strip()).group(1)
            lines = lines[1:]
        para = " ".join(" ".join(lines).split())
        if para:
            paras += [(location, p) for p in _split_long(para, size)]

    chunks: List[Tuple[str, str]] = []
    current: List[Tuple[str, str]] = []
    length = 0
    def emit() -> None:
        chunks.append((_span([loc for loc, _ in current]), "\n".join(p for _, p in current)))

    for loc, para in paras:
        if current and length + len(para) + 1 > size:
            emit()
            tail = current[-1]
            fits = len(tail[1]) <= overlap and len(tail[1]) + len(para) + 2 <= size
            current = [tail] if fits else []
            length = sum(len(p) + 1 for _, p in current)
        current.append((loc, para))
        length += len(para) + 1
    if current:
        emit()
    return chunks


# --- Documents ----------------------------------------------------------------


def find_duplicate(data: bytes) -> Optional[Dict[str, Any]]:
    digest = hashlib.sha256(data).hexdigest()
    with db.connect() as conn:
        return conn.execute(
            "SELECT id, original_name FROM kb_documents WHERE sha256 = %s", (digest,)
        ).fetchone()


def _index(conn, document_id: int, name: str, data: bytes) -> Tuple[int, str]:
    text, note = extract_text(name, data)
    chunks = chunk_text(text) if text else []
    conn.execute("DELETE FROM kb_chunks WHERE document_id = %s", (document_id,))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO kb_chunks (document_id, chunk_index, location, content) VALUES (%s, %s, %s, %s)",
            [(document_id, i, loc, content) for i, (loc, content) in enumerate(chunks)],
        )
    if not chunks and not note:
        note = "No text found."
    conn.execute(
        "UPDATE kb_documents SET text = %s, extract_note = %s WHERE id = %s",
        (text if chunks else "", note, document_id),
    )
    return len(chunks), note


def add_document(
    original_name: str,
    data: bytes,
    content_type: str = "",
    category: str = "",
    notes: str = "",
    uploaded_by: str = "",
) -> Dict[str, Any]:
    """Store, extract and index one file. Returns id, passages and any note.

    Raises ValueError if the same file is already in the knowledge base.
    """
    with db.connect() as conn:
        row = conn.execute(
            """
            INSERT INTO kb_documents
                (original_name, category, content_type, size_bytes, sha256, notes, uploaded_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (sha256) DO NOTHING
            RETURNING id
            """,
            (original_name, category, content_type or "", len(data),
             hashlib.sha256(data).hexdigest(), notes.strip(), uploaded_by),
        ).fetchone()
        if not row:
            raise ValueError(f"{original_name} is already in the knowledge base.")
        doc_id = int(row["id"])
        conn.execute("INSERT INTO kb_files (document_id, content) VALUES (%s, %s)", (doc_id, data))
        passages, note = _index(conn, doc_id, original_name, data)
    # After the commit, so a Voyage outage never blocks an upload.
    embedded, embed_error = embed_missing(doc_id)
    return {"id": doc_id, "passages": passages, "note": note,
            "embedded": embedded, "embed_error": embed_error}


def embed_missing(document_id: Optional[int] = None) -> Tuple[int, str]:
    """Embed passages that have no embedding yet. Returns (count, error message).

    Best effort: with no VOYAGE_API_KEY it does nothing, and on a Voyage error
    the passages stay keyword searchable and can be embedded later.
    """
    if not embeddings.enabled():
        return 0, ""
    query = "SELECT id, content FROM kb_chunks WHERE embedding IS NULL"
    params: tuple = ()
    if document_id is not None:
        query += " AND document_id = %s"
        params = (document_id,)
    with db.connect() as conn:
        rows = conn.execute(query + " ORDER BY id", params).fetchall()
    done = 0
    for start in range(0, len(rows), embeddings.BATCH_SIZE):
        batch = rows[start:start + embeddings.BATCH_SIZE]
        try:
            vectors = embeddings.embed([r["content"] for r in batch], "document")
        except embeddings.EmbeddingError as exc:
            log.warning("knowledge base embedding failed: %s", exc)
            return done, str(exc)
        with db.connect() as conn, conn.cursor() as cur:
            cur.executemany(
                "UPDATE kb_chunks SET embedding = %s::vector WHERE id = %s",
                [(embeddings.to_vector(v), r["id"]) for r, v in zip(batch, vectors)],
            )
        done += len(batch)
    return done, ""


def list_documents() -> List[Dict[str, Any]]:
    """Every document's metadata and passage count, without its text or bytes."""
    with db.connect() as conn:
        return conn.execute(
            """
            SELECT d.id, d.original_name, d.category, d.content_type, d.size_bytes, d.sha256,
                   d.notes, d.extract_note, d.uploaded_by, d.uploaded_at,
                   length(d.text) AS text_chars, COUNT(c.id) AS passages
            FROM kb_documents d
            LEFT JOIN kb_chunks c ON c.document_id = d.id
            GROUP BY d.id
            ORDER BY d.category, lower(d.original_name), d.id
            """
        ).fetchall()


def read_document(document_id: int) -> Optional[bytes]:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT content FROM kb_files WHERE document_id = %s", (document_id,)
        ).fetchone()
    return bytes(row["content"]) if row else None


def update_document(document_id: int, category: str, notes: str) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE kb_documents SET category = %s, notes = %s WHERE id = %s",
            (category, notes.strip(), document_id),
        )


def delete_document(document_id: int) -> bool:
    with db.connect() as conn:
        return conn.execute("DELETE FROM kb_documents WHERE id = %s", (document_id,)).rowcount > 0


def reindex_all() -> Dict[str, int]:
    """Re-extract and re-chunk every stored file, e.g. after the chunker changes."""
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM kb_documents ORDER BY id").fetchall()]
    total = 0
    for doc_id in ids:
        with db.connect() as conn:
            row = conn.execute(
                """
                SELECT d.original_name, f.content FROM kb_documents d
                JOIN kb_files f ON f.document_id = d.id WHERE d.id = %s FOR UPDATE OF d
                """,
                (doc_id,),
            ).fetchone()
            if row:
                total += _index(conn, doc_id, row["original_name"], bytes(row["content"]))[0]
    embedded, error = embed_missing()
    return {"documents": len(ids), "passages": total, "embedded": embedded, "embed_error": error}


def stats() -> Dict[str, int]:
    with db.connect() as conn:
        return conn.execute(
            "SELECT (SELECT COUNT(*) FROM kb_documents) AS documents, "
            "(SELECT COUNT(*) FROM kb_chunks) AS passages, "
            "(SELECT COUNT(*) FROM kb_chunks WHERE embedding IS NOT NULL) AS embedded, "
            "(SELECT COALESCE(SUM(length(text)), 0) FROM kb_documents) AS text_chars"
        ).fetchone()


# --- Search -------------------------------------------------------------------


def _query_lexemes(conn, text: str) -> List[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _QUERY_STOPWORDS]
    if not words:
        return []
    row = conn.execute(
        "SELECT tsvector_to_array(to_tsvector('english', %s)) AS lexemes", (" ".join(words),)
    ).fetchone()
    return sorted({lx for lx in row["lexemes"] if re.fullmatch(r"[a-z0-9]+", lx)})


def _keyword_hits(conn, query: str, limit: int, min_terms: int) -> List[Dict[str, Any]]:
    """Passages ranked by how many of the query's distinct terms they contain."""
    lexemes = _query_lexemes(conn, query)
    if not lexemes:
        return []
    return conn.execute(
        """
        WITH q AS (SELECT to_tsquery('simple', %(tsq)s) AS query)
        SELECT c.id, c.document_id, d.original_name AS document, d.category,
               c.location, c.content, hit.matched, ts_rank_cd(c.tsv, q.query) AS rank
        FROM kb_chunks c
        JOIN kb_documents d ON d.id = c.document_id
        CROSS JOIN q
        CROSS JOIN LATERAL (
            SELECT COUNT(*) AS matched
            FROM unnest(tsvector_to_array(c.tsv)) AS lx
            WHERE lx = ANY(%(lexemes)s)
        ) hit
        WHERE c.tsv @@ q.query AND hit.matched >= %(need)s
        ORDER BY hit.matched DESC, rank DESC, c.id
        LIMIT %(limit)s
        """,
        {"tsq": " | ".join(lexemes), "lexemes": lexemes,
         "need": min(min_terms, len(lexemes)), "limit": limit},
    ).fetchall()


def _vector_hits(conn, vector: List[float], limit: int) -> List[Dict[str, Any]]:
    """Passages nearest the query embedding, above MIN_SIMILARITY."""
    rows = conn.execute(
        """
        SELECT c.id, c.document_id, d.original_name AS document, d.category,
               c.location, c.content, 1 - (c.embedding <=> %(v)s::vector) AS similarity
        FROM kb_chunks c
        JOIN kb_documents d ON d.id = c.document_id
        WHERE c.embedding IS NOT NULL
        ORDER BY c.embedding <=> %(v)s::vector
        LIMIT %(limit)s
        """,
        {"v": embeddings.to_vector(vector), "limit": limit},
    ).fetchall()
    floor = float(os.getenv("VRA_KB_MIN_SIMILARITY", str(MIN_SIMILARITY)))
    return [r for r in rows if r["similarity"] >= floor]


def _has_embeddings(conn) -> bool:
    return conn.execute(
        "SELECT EXISTS (SELECT 1 FROM kb_chunks WHERE embedding IS NOT NULL) AS e"
    ).fetchone()["e"]


def search_mode() -> str:
    """'hybrid' when meaning-based search is available, else 'keyword'."""
    if not embeddings.enabled():
        return "keyword"
    with db.connect() as conn:
        return "hybrid" if _has_embeddings(conn) else "keyword"


def _query_vectors(queries: List[str]) -> List[Optional[List[float]]]:
    """Embeddings for the queries, or Nones when meaning-based search is off or fails."""
    if not queries or search_mode() != "hybrid":
        return [None] * len(queries)
    try:
        return embeddings.embed(queries, "query")
    except embeddings.EmbeddingError as exc:
        log.warning("query embedding failed, using keyword search only: %s", exc)
        return [None] * len(queries)


def search(query: str, limit: int = 10, min_terms: int = 2,
           query_vector: Optional[List[float]] = None, embed_query: bool = True) -> List[Dict[str, Any]]:
    """Knowledge base passages for a query, best first.

    Keyword search needs `min_terms` distinct query terms in a passage (or all
    of them, for a one-word query). When passages have embeddings, meaning-based
    matches are added and the two rankings are merged with reciprocal rank
    fusion, so a passage near the top of either list ranks well, and one near
    the top of both ranks best.

    Each hit has document, category, location, content, matched (keyword
    terms, 0 if found only by meaning), similarity (None if found only by
    keywords) and score.
    """
    if query_vector is None and embed_query:
        query_vector = _query_vectors([query])[0]
    pool = max(limit * 3, 20)
    with db.connect() as conn:
        keyword = _keyword_hits(conn, query, pool, min_terms)
        vector = _vector_hits(conn, query_vector, pool) if query_vector is not None else []
    merged: Dict[int, Dict[str, Any]] = {}
    for hits in (keyword, vector):
        for rank, hit in enumerate(hits):
            entry = merged.setdefault(hit["id"], {**hit, "matched": 0, "similarity": None, "score": 0.0})
            entry["score"] += 1.0 / (RRF_K + rank + 1)
            if "matched" in hit and hit is not entry:
                entry["matched"] = hit["matched"]
            if "similarity" in hit:
                entry["similarity"] = hit["similarity"]
    return sorted(merged.values(), key=lambda h: (-h["score"], h["id"]))[:limit]


def headline(query: str, content: str) -> str:
    """The passage with matching terms wrapped in ⟦ ⟧, for display."""
    with db.connect() as conn:
        lexemes = _query_lexemes(conn, query)
        if not lexemes:
            return content
        return conn.execute(
            "SELECT ts_headline('english', %s, to_tsquery('simple', %s), "
            "'StartSel=⟦, StopSel=⟧, MaxWords=60, MinWords=25, MaxFragments=3') AS h",
            (content, " | ".join(lexemes)),
        ).fetchone()["h"]


def _question_query(q: Dict[str, Any]) -> str:
    return " ".join(str(q.get(k) or "") for k in ("text", "keywords", "section"))


def references_for(
    questions: Iterable[Dict[str, Any]],
    per_question: int = 2,
    max_chars: int = 12000,
) -> Tuple[List[Dict[str, Any]], Dict[int, List[str]]]:
    """Passages for a batch of questions, and which passages belong to which question.

    Returns (passages, by_question). Each passage gets a ref id ("R1", "R2"...)
    and appears once even if several questions retrieved it. Passages are kept
    in question order until `max_chars` is reached.
    """
    questions = list(questions)
    queries = [_question_query(q) for q in questions]
    vectors = _query_vectors(queries)  # one Voyage call for the whole batch
    passages: List[Dict[str, Any]] = []
    by_chunk: Dict[int, Dict[str, Any]] = {}
    by_question: Dict[int, List[str]] = {}
    used = 0
    for q, query, vector in zip(questions, queries, vectors):
        refs = []
        for hit in search(query, limit=per_question, query_vector=vector, embed_query=False):
            ref = by_chunk.get(hit["id"])
            if ref is None:
                if used + len(hit["content"]) > max_chars:
                    continue
                ref = {**hit, "ref": f"R{len(passages) + 1}"}
                by_chunk[hit["id"]] = ref
                passages.append(ref)
                used += len(hit["content"])
            refs.append(ref["ref"])
        if refs:
            by_question[q["id"]] = refs
    return passages, by_question


# --- What the AI review gets -----------------------------------------------------


def _passages_text(passages: List[Dict[str, Any]], by_question: Dict[int, List[str]]) -> str:
    if not passages:
        return ""
    lines = [
        "SYLLC reference passages retrieved for this batch of questions. Each question_id lists "
        "the passages found for it, best first. Other parts of the knowledge base were not "
        "retrieved, so do not assume SYLLC has no guidance on a topic."
    ]
    for p in passages:
        where = f", {p['location']}" if p["location"] else ""
        source = html.escape(f"{p['document']}{where}")
        lines.append(f'\n<reference_passage id="{p["ref"]}" source="{source}">\n'
                     f"{p['content']}\n</reference_passage>")
    lines.append("\nPassages by question_id: " + json.dumps(by_question))
    return "\n".join(lines)


def full_text_limit() -> int:
    """Characters of text up to which reviews get the whole knowledge base."""
    return int(os.getenv("VRA_KB_FULL_TEXT_CHARS", str(FULL_TEXT_CHARS)))


def review_reference(full_text_chars: Optional[int] = None) -> Reference:
    """The SYLLC reference material for one review run.

    While the knowledge base's text fits in `full_text_chars`, every document
    goes into the review whole and is cached across batches. Past that, each
    batch gets the passages keyword search finds for its questions.
    """
    limit = full_text_chars if full_text_chars is not None else full_text_limit()
    with db.connect() as conn:
        info = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(length(text)), 0) AS chars "
            "FROM kb_documents WHERE text <> ''"
        ).fetchone()
        if not info["n"]:
            return Reference()
        if info["chars"] <= limit:
            rows = conn.execute(
                "SELECT original_name, category, text FROM kb_documents "
                "WHERE text <> '' ORDER BY category, lower(original_name), id"
            ).fetchall()
            return Reference(
                documents=[{"name": r["original_name"], "category": r["category"], "text": r["text"]}
                           for r in rows],
                note=f"Judged against all {len(rows)} SYLLC knowledge base document(s).",
            )

    def retrieve(batch: List[Dict[str, Any]]) -> str:
        return _passages_text(*references_for(batch, RETRIEVE_PER_QUESTION, RETRIEVE_MAX_CHARS))

    return Reference(
        retrieve=retrieve,
        note=(f"The SYLLC knowledge base ({info['n']} documents) is too large to send whole, so "
              "each batch got the passages keyword search found for its questions."),
    )
