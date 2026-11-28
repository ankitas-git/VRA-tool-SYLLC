from __future__ import annotations

import re

import pandas as pd
import streamlit as st

from app import knowledge as kb
from app.auth import current_user, require_admin
from app.documents import MAX_UPLOAD_BYTES, safe_filename, validate_upload

st.set_page_config(page_title="Knowledge base — VRA-tool-SYLLC", layout="wide")
st.title("SYLLC knowledge base")
st.caption(
    "SYLLC's own reference material: security standards, contract terms, regulatory guidance and "
    "past assessment notes. The AI document review judges vendor evidence against it. It is never "
    "counted as vendor evidence."
)

stats = kb.stats()
docs = kb.list_documents()
full_limit = kb.full_text_limit()
c1, c2, c3 = st.columns(3)
c1.metric("Documents", stats["documents"])
c2.metric("Searchable passages", stats["passages"])
c3.metric(
    "Sent to each review",
    "Everything" if stats["text_chars"] <= full_limit else "Best matches",
    help=(
        f"While the knowledge base holds under {full_limit // 1000}k characters of text (about "
        f"{full_limit // 4000}k tokens), every review gets all of it. Past that, each batch of "
        "questions gets the passages keyword search finds for it."
    ),
)
if stats["documents"]:
    st.progress(min(1.0, stats["text_chars"] / full_limit),
                text=f"{stats['text_chars']:,} of {full_limit:,} characters before reviews switch to search")


def _md_escape(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|>~<$])", r"\\\1", text)


tab_search, tab_docs, tab_manage = st.tabs(["Search", "Documents", "Upload and manage"])

with tab_search:
    query = st.text_input("Search the knowledge base", placeholder="e.g. MFA for remote access")
    if query.strip():
        hits = kb.search(query, limit=15, min_terms=1)
        if not hits:
            st.info("No passages match. Search looks for the words themselves, so try other terms.")
        for h in hits:
            where = f" · {h['location']}" if h["location"] else ""
            st.markdown(f"**{_md_escape(h['document'])}**{_md_escape(where)}")
            snippet = _md_escape(kb.headline(query, h["content"]))
            st.markdown(snippet.replace("⟦", "**").replace("⟧", "**"))
            st.divider()

with tab_docs:
    if not docs:
        st.info("No documents yet. An admin can upload them in the Upload and manage tab.")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "file": d["original_name"],
                        "category": d["category"],
                        "passages": d["passages"],
                        "size_kb": round(d["size_bytes"] / 1024, 1),
                        "uploaded": d["uploaded_at"],
                        "by": d["uploaded_by"],
                        "note": d["extract_note"] or d["notes"],
                    }
                    for d in docs
                ]
            ),
            width="stretch",
            hide_index=True,
        )
        names = {f"#{d['id']} — {d['original_name']}": d for d in docs}
        doc = names[st.selectbox("Download a document", list(names.keys()))]
        data = kb.read_document(doc["id"])
        if data is not None:
            st.download_button("Download", data=data, file_name=safe_filename(doc["original_name"]),
                               mime=doc["content_type"] or "application/octet-stream")

with tab_manage:
    if require_admin():
        st.subheader("Upload")
        with st.form("kb_upload", clear_on_submit=True):
            uploads = st.file_uploader(
                "Files",
                type=[e.lstrip(".") for e in sorted(kb.KB_EXTENSIONS)],
                accept_multiple_files=True,
                help=f"PDF, Word, Excel, CSV or TXT, up to {MAX_UPLOAD_BYTES // (1024 * 1024)} MB each. "
                     "Scanned PDFs need a text layer to be searchable.",
            )
            category = st.selectbox("Category", kb.CATEGORIES)
            notes = st.text_input("Notes", placeholder="e.g. version 3.2, approved March 2026")
            if st.form_submit_button("Upload", type="primary"):
                if not uploads:
                    st.error("Choose at least one file.")
                for up in uploads or []:
                    data = up.getvalue()
                    errs = validate_upload(up.name, data)
                    if errs:
                        st.error(f"{up.name}: " + " ".join(errs))
                        continue
                    try:
                        added = kb.add_document(up.name, data, up.type or "", category, notes, current_user())
                    except ValueError as exc:
                        st.warning(str(exc))
                        continue
                    if added["passages"]:
                        st.success(f"{up.name}: {added['passages']} passage(s) indexed.")
                    else:
                        st.warning(f"{up.name}: stored, but no text could be indexed. {added['note']}")

        if docs:
            st.subheader("Edit or delete")
            names = {f"#{d['id']} — {d['original_name']}": d for d in docs}
            doc = names[st.selectbox("Document", list(names.keys()), key="kb_manage_pick")]
            with st.form(f"kb_edit_{doc['id']}"):
                cat_index = kb.CATEGORIES.index(doc["category"]) if doc["category"] in kb.CATEGORIES else len(kb.CATEGORIES) - 1
                new_cat = st.selectbox("Category", kb.CATEGORIES, index=cat_index)
                new_notes = st.text_input("Notes", value=doc["notes"])
                if st.form_submit_button("Save"):
                    kb.update_document(doc["id"], new_cat, new_notes)
                    st.rerun()
            confirm = st.checkbox("Confirm delete", key=f"kb_confirm_{doc['id']}")
            if st.button("Delete document", disabled=not confirm):
                kb.delete_document(doc["id"])
                st.rerun()

            st.subheader("Re-index")
            st.caption("Re-extracts and re-splits every stored file. Only needed after the app's indexing changes.")
            if st.button("Re-index all documents"):
                with st.spinner("Re-indexing…"):
                    done = kb.reindex_all()
                st.success(f"Re-indexed {done['documents']} document(s) into {done['passages']} passage(s).")
