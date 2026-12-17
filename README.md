# VRA-tool-SYLLC

Streamlit app for vendor risk assessments: register vendors, collect their security documents, review them against the SYLLC questionnaire, score residual risk, and track when to reassess.

Runs at https://vra.syllc.net, which is only reachable on the tailnet and sits behind the Entra login (oauth2-proxy). Deployment lives in the platform repo under `k8s-core/vra`.

## Run locally

Needs [devbox](https://www.jetify.com/devbox) (and direnv if you want the env loaded on `cd`). Devbox provides Python 3.13 and Postgres 18 with pgvector on port 5434.

```bash
devbox run setup     # venv, local Postgres, schema and seeded questionnaire
devbox run dev       # http://localhost:8501
devbox run test      # pytest, against the vra_test database
```

Other scripts: `db:start`, `db:stop`, `db:reset`, `migrate`, `lock`.

All data is in Postgres, including uploaded files (`document_files.content`, `bytea`). The app reads `DATABASE_URL`; devbox points it at `postgresql://vra@localhost:5434/vra`.

## Schema changes

`app/migrate.py` holds an ordered list of SQL migrations. `python -m app.migrate` applies the pending ones in a single transaction under an advisory lock, records them in `schema_migrations`, and seeds the questionnaire on the first run. In the cluster it runs as an init container, so a failed migration blocks the rollout.

To change the schema, append a new entry to `MIGRATIONS`. Never edit one that has shipped.

## Release

```bash
./scripts/build-push.sh 0.1.1
```

This runs the tests, builds the arm64 image natively, and pushes `registry.gitlab.com/syllc/vra/app:<tag>`. Then bump `newTag` in `k8s-core/vra/overlays/lab/kustomization.yaml` in the platform repo. Argo CD rolls it out.

CI runs only `pytest` against a Postgres service, on merge requests and on pushes to main that touch Python or requirements.

To change dependencies, edit `requirements.txt`, then run `devbox run lock` to regenerate `requirements-lock.txt`, which is what the image installs.

## Workflow

1. **Vendors**: register the vendor.
2. **Documents**: the vendor is asked for security documents; upload them here (several files at once).
3. **Review**: check the uploaded documents against the SYLLC security questionnaire and see which questions they answer.
4. **Assess**: answer the risk questionnaire. The document request list updates from the inherent-risk answers, and the latest review's coverage is shown.
5. **History**: past assessments, including what evidence was outstanding when each was scored.
6. **Admin**: maintain the security questionnaire (password-protected).
7. **Knowledge Base**: SYLLC's own standards and guidance, which the AI review judges vendor evidence against.

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string. Required. In the cluster it comes from the CNPG `vra-pg-app` secret. |
| `ANTHROPIC_API_KEY` | Enables the AI document review. Without it, only the offline keyword scan is available. |
| `VRA_ADMIN_PASSWORD` | Password for the Admin page. Or set `admin_password` in `.streamlit/secrets.toml` (see `secrets.toml.example`). With neither, the Admin page stays locked. |
| `VRA_REVIEW_MODEL` | Model for the AI review (default `claude-opus-5-5`). |
| `VRA_REVIEW_EFFORT` | Reasoning effort for the AI review: `low`, `medium`, `high` (default), `xhigh`, `max`. |
| `VRA_DB_POOL_SIZE` | Maximum pooled database connections per process (default 5). |
| `VRA_KB_FULL_TEXT_CHARS` | Knowledge base text size up to which every review gets all of it (default 300000). Past it, reviews retrieve passages. |
| `VOYAGE_API_KEY` | Turns on meaning-based knowledge base search alongside keywords. Optional. |
| `VRA_EMBEDDING_MODEL` | Voyage model (default `voyage-4`). Any 4-series model works without re-embedding. |
| `VRA_KB_MIN_SIMILARITY` | Cosine similarity below which meaning-based matches are dropped (default 0.3). |

Behind oauth2-proxy, the questionnaire change log records the signed-in user's email from the `X-Auth-Request-Email` header. Locally it records `admin`.

## Questionnaire score

The security questionnaire is scored the same way as SYLLC's scoring workbook (`Third_Party_Consulting_Risk_Questions.xlsx`):

| Per question | |
|---|---|
| Weight | 0 to 1 (standard 0.3); 0 means asked but not scored |
| Response | Satisfactory or Unsatisfactory |
| Actual score | weight if Satisfactory, otherwise 0 |
| Possible score | weight |

- **Overall score** = Σ actual ÷ Σ possible
- **Score by NIST function** (Govern, Identify, Protect, Detect, Respond, Recover) and **score by control area**: the same ratio over that group's questions

The default questionnaire uses the workbook's control areas, NIST functions and weights (67 weighted questions, 30.1 points possible). Responses start from the document review (only *Answered* questions are Satisfactory; partial answers earn nothing until an analyst marks them Satisfactory) and can be changed on the Review page. You can also score by hand with no document review. Each review keeps the weights it was scored with, so later weight changes don't rewrite past scores.

The Review page downloads the scored questionnaire as an Excel workbook in the same layout as the scoring workbook, with live `IF` / `SUMIF` formulas, so it recalculates if responses are changed in Excel. Admins can import a questionnaire straight from a workbook in that layout. The formula logic is in `app/questionnaire_scoring.py`.

## SYLLC knowledge base

The **Knowledge Base** page holds SYLLC's own reference material: security standards, contract terms, regulatory guidance and past assessment notes. Anyone can search and download. Uploading, editing and deleting need the admin password.

The AI review judges vendor evidence against it. For example, if a SYLLC standard says SMS codes are not acceptable for administrators, a vendor policy that relies on SMS MFA is marked *Partially answered*, and the result names the SYLLC section that set the bar. Reference material is never counted or quoted as vendor evidence.

How it gets into the review (`app/knowledge.py`):

- **Small knowledge base (the normal case):** while the extracted text is under 300,000 characters (about 75k tokens, `VRA_KB_FULL_TEXT_CHARS`), every review gets all of it as one cached block ahead of the vendor documents. Nothing can be missed by retrieval. This follows Anthropic's advice to skip retrieval for knowledge bases under about 200k tokens.
- **Large knowledge base:** past that, each batch of 20 questions gets up to 3 passages per question, capped at 40,000 characters per batch, found by keyword search.

Files are stored in Postgres (`kb_files`). The extracted text is split into passages of about 1,500 characters at paragraph boundaries, each labelled with the pages it covers.

Search is hybrid when `VOYAGE_API_KEY` is set, and keyword only without it:

- **Keyword:** Postgres full-text search (`kb_chunks.tsv`, GIN), ranked by how many of the query's distinct terms a passage contains. Finds exact terms like "FIDO2" or "SOC 2".
- **Meaning:** `voyage-4` embeddings at 1,024 dimensions in pgvector (`kb_chunks.embedding`, HNSW, cosine). Finds passages that say the same thing in other words, such as "phishing-resistant MFA" for a passage about FIDO2 keys. Matches below 0.3 cosine similarity (`VRA_KB_MIN_SIMILARITY`) are dropped. That cutoff isn't tuned on SYLLC material yet.
- The two rankings are merged with reciprocal rank fusion.

Passages are embedded on upload. If Voyage is down, or the key is added later, they stay keyword searchable, and **Embed missing passages** on the Knowledge Base page catches them up. Retrieval embeds a batch's questions in one Voyage call.

Possible next steps: contextual chunks (Claude writes a line of context for each passage before indexing) and a reranker.

## Questionnaire review

The SYLLC security questionnaire (67 questions in 14 control areas) is stored in the database. It is seeded from `app/company_questionnaire.py` by the first migration run; after that the **Admin** page is the source of truth:

- edit question text, control area, NIST function, weight, order, keywords and reviewer guidance in place; add or delete questions; deactivate questions without deleting them
- export the questionnaire as CSV; import it from CSV or from a workbook in the scoring-workbook layout; or reset to the shipped default
- every change is recorded in a change log

The **Review** page compares a vendor's documents with the active questions and marks each one **Answered**, **Partially answered**, or **Not answered**, with what the documents say, verbatim evidence excerpts and their source document, what is still missing, and a follow-up request for the vendor.

- **AI review (Claude)**: reads each document. PDFs are sent as-is (scanned PDFs work), Word/Excel/CSV/TXT as extracted text, PNG/JPG through vision. Questions go in batches of 20 with the documents cached between batches. A question that asks the vendor to attach something only counts as answered if that item is among the uploads. Uploaded documents are sent to the Anthropic API.
- **Notes for the reviewer**: before an AI review, the analyst can add up to 4,000 characters of context, such as scope, questions that don't apply, what to look at closely, or facts confirmed outside the documents ("on the 3 Nov call they confirmed MFA for all admins"). Claude gets them with every batch, and they're saved with the review and prefilled on the next run for that vendor. Questions marked out of scope come back *Not answered* with that reason. A fact from the notes can make a question *Answered*: the answer says it came from the analyst's notes, it is never quoted as evidence, and a question that asks for a document still needs the document.
- **Keyword scan (offline)**: finds where each question's keywords appear. It shows where a topic is mentioned, not whether the question is answered. Use it when no API key is available.
- Legacy `.doc` / `.xls` files can't be read; ask the vendor for PDF or `.docx` / `.xlsx`.
- Results are saved per vendor, and can be downloaded as CSV along with a Markdown follow-up request listing every question that isn't fully answered.

## Security documents

- **Requested set** — every vendor: SOC 2 Type II report and information security policy. More are added by risk: incident response plan (internal data or more sensitive), DPA (PII or more sensitive), pen test summary and security questionnaire (PII or production access), BCP/DR plan (core or mission-critical), cyber insurance (regulated data or admin access).
- **Validation** — allowed types are PDF, Word, Excel, CSV, TXT, PNG and JPG, up to 25 MB. The file's leading bytes must match its extension. Files are stored in Postgres with a SHA-256 hash, and downloads use a sanitized filename.
- **Expiry** — taken from the issue date plus the document type's validity (for example SOC 2 is 12 months, ISO 27001 is 36 months, a DPA does not expire), or set by hand. Documents show as Current, Expiring soon (within 30 days), or Expired; expired ones count as outstanding.
- **Unverified claims** — a control answer of 4 or above with no current supporting document is flagged, e.g. "SOC 2 Type II current" with no SOC 2 report or ISO certificate on file. Scores are not changed; flags are recorded with the assessment.

## Scoring

- **Inherent** — weighted answers on data sensitivity, volume, system access, criticality, subprocessors.
- **Control** — assurance, encryption, identity, incident response, privacy terms, BCP.
- **Residual** — inherent reduced by control strength (`inherent × (1 − 0.75 × control/5)`).
- **Tiers** — Low &lt; 2, Moderate 2–3, High 3–4, Critical ≥ 4. Review cadence is 36 / 24 / 12 / 6 months.

Change questions in `app/questionnaire.py`, the formula in `app/scoring.py`, and document types, request rules and evidence mappings in `app/documents.py`.
