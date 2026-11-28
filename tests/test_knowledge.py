from app import knowledge as kb
from app.review import ANSWERED, Reference, build_reference_block, claude_review

STANDARD = """[Page 1]
Vendor Security Standard

Section 4. Multi-factor authentication (MFA) is required for all remote access, privileged accounts and email. SMS codes are not acceptable for administrators.

[Page 2]
Section 7. Penetration testing must be performed annually by an independent third party, with critical findings remediated within 30 days."""


# --- chunking -----------------------------------------------------------------

def test_chunks_carry_page_ranges():
    one = kb.chunk_text(STANDARD)
    assert len(one) == 1 and one[0][0] == "Pages 1-2"
    small = kb.chunk_text(STANDARD, size=200, overlap=40)
    assert [loc for loc, _ in small] == ["Page 1", "Page 2"]
    assert small[0][1].startswith("Vendor Security Standard\nSection 4.")  # heading kept with its text


def test_short_trailing_paragraph_overlaps_into_next_chunk():
    text = "A" * 150 + "\n\nShort heading\n\n" + "B" * 150
    chunks = kb.chunk_text(text, size=180, overlap=40)
    assert chunks[0][1].endswith("Short heading")
    assert chunks[1][1].startswith("Short heading")


def test_long_paragraph_splits_at_sentences():
    para = " ".join(f"Sentence number {i} is here." for i in range(40))
    chunks = kb.chunk_text(para, size=200)
    assert len(chunks) > 1 and all(len(c) <= 200 for _, c in chunks)
    assert all(c.endswith(".") for _, c in chunks[:-1])


# --- storage and search -------------------------------------------------------

def test_add_search_and_delete(tmp_db):
    added = kb.add_document("standard.txt", STANDARD.encode(), "text/plain", "Policies & standards",
                            uploaded_by="me@example.com")
    assert added["passages"] == 1 and added["note"] == ""
    try:
        kb.add_document("copy.txt", STANDARD.encode())
        raise AssertionError("duplicate accepted")
    except ValueError:
        pass

    hits = kb.search("Do you require multi-factor authentication for remote access?")
    assert hits and hits[0]["document"] == "standard.txt" and hits[0]["matched"] >= 3
    assert kb.search("Do you encrypt data at rest?") == []  # unrelated: no terms in common
    assert "⟦" in kb.headline("penetration testing", hits[0]["content"])

    [doc] = kb.list_documents()
    assert doc["passages"] == 1 and doc["uploaded_by"] == "me@example.com" and "text" not in doc
    assert kb.read_document(doc["id"]) == STANDARD.encode()
    assert kb.reindex_all() == {"documents": 1, "passages": 1}
    assert kb.delete_document(doc["id"])
    assert kb.stats() == {"documents": 0, "passages": 0, "text_chars": 0}


def test_unreadable_file_is_stored_but_not_indexed(tmp_db):
    added = kb.add_document("scan.pdf", b"%PDF-1.7 not really a pdf", "application/pdf")
    assert added["passages"] == 0 and added["note"]
    assert kb.review_reference().documents == []  # nothing with text, so nothing to send


def test_review_reference_switches_to_search_when_large(tmp_db):
    kb.add_document("standard.txt", STANDARD.encode(), "text/plain", "Policies & standards")
    full = kb.review_reference()
    assert [d["name"] for d in full.documents] == ["standard.txt"] and full.retrieve is None

    searched = kb.review_reference(full_text_chars=10)
    assert not searched.documents and searched.retrieve
    q = {"id": 7, "section": "Access", "text": "Is MFA required for remote access?", "keywords": "mfa"}
    text = searched.retrieve([q])
    assert '<reference_passage id="R1" source="standard.txt, Pages 1-2">' in text
    assert 'Passages by question_id: {"7": ["R1"]}' in text


# --- review integration -------------------------------------------------------

def test_reference_block_goes_first_and_is_cached():
    from tests.test_review import POLICY, Q, FakeClient, doc

    ref = Reference(documents=[{"name": 'Std "v3"', "category": "Policies & standards", "text": "MFA everywhere."}],
                    note="Judged against all 1 SYLLC knowledge base document(s).")
    client = FakeClient()
    results, notes = claude_review(Q, [doc("notes.txt", POLICY)], client=client, model="m",
                                   effort="high", reference=ref)
    blocks = client.calls[0]["messages"][0]["content"]
    assert blocks[0]["text"].startswith("<syllc_reference>")
    assert 'name="Std &quot;v3&quot;"' in blocks[0]["text"]
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[1]["cache_control"] == {"type": "ephemeral"}  # vendor documents still cached
    assert "Reference material is never vendor evidence" in client.calls[0]["system"]
    assert notes[0] == ref.note
    assert "syllc_reference" in client.calls[0]["output_config"]["format"]["schema"]["properties"]["results"]["items"]["required"]
    assert results[0]["status"] == ANSWERED and results[0]["syllc_reference"] == ""
    assert build_reference_block(Reference()) is None


def test_retrieved_passages_sent_per_batch_and_failures_tolerated():
    from tests.test_review import POLICY, Q, FakeClient, doc

    seen = []

    def retrieve(batch):
        seen.append([q["id"] for q in batch])
        return "<reference_passage id=\"R1\" source=\"s\">x</reference_passage>"

    client = FakeClient()
    claude_review(Q, [doc("notes.txt", POLICY)], client=client, model="m", effort="high",
                  reference=Reference(retrieve=retrieve))
    blocks = client.calls[0]["messages"][0]["content"]
    assert seen == [[1, 2, 3]]
    assert blocks[-2]["text"].startswith("<reference_passage") and "cache_control" not in blocks[-2]

    def broken(batch):
        raise RuntimeError("db down")

    results, notes = claude_review(Q, [doc("notes.txt", POLICY)], client=FakeClient(), model="m",
                                   effort="high", reference=Reference(retrieve=broken))
    assert any("knowledge base search failed" in n for n in notes)
    assert results[0]["status"] == ANSWERED  # the review still ran
