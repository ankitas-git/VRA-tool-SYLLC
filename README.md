# VRA

Streamlit app for SYLLC vendor risk assessments. It tracks vendors, their security documents, questionnaire reviews and risk over time.

Live at https://vra.syllc.net. It is only reachable on the tailnet and requires an Entra login through oauth2-proxy. Kubernetes manifests are in the platform repo under `k8s-core/vra`.

## Run locally

Requires [devbox](https://www.jetify.com/devbox). It provides Python 3.13 and Postgres 18 with pgvector on port 5434.

```bash
devbox run setup   # virtualenv, local Postgres, schema and questionnaire
devbox run dev     # http://localhost:8501
devbox run test    # pytest against the vra_test database
```

Other scripts: `db:start`, `db:stop`, `db:reset`, `migrate`, `lock`.

All data is in Postgres, including uploaded files. `DATABASE_URL` points at the database. Devbox sets it to `postgresql://vra@localhost:5434/vra`.

## Changes and releases

Add schema changes to the end of `MIGRATIONS` in `app/migrate.py`. Never edit a migration that has shipped. `python -m app.migrate` applies pending migrations in one transaction and seeds the questionnaire on the first run. In the cluster it runs as an init container and blocks the rollout if it fails.

To release:

```bash
./scripts/build-push.sh 0.5.0
```

The script runs tests, builds the arm64 image and pushes `registry.gitlab.com/syllc/vra/app:<tag>`. Then bump `newTag` in `k8s-core/vra/overlays/lab/kustomization.yaml` in the platform repo. Argo CD rolls it out.

CI only runs pytest on merge requests and relevant pushes to main. To change dependencies, edit `requirements.txt` and run `devbox run lock`. The image installs `requirements-lock.txt`.

## Using the app

1. **Vendors** stores contact details, owner, category, business criticality and services in use. It warns about likely duplicates. Select a row to edit it and see its documents, reviews and assessment history.
2. **Documents** requests and stores the vendor's security evidence.
3. **Review** checks those documents against the SYLLC questionnaire. It shows NIST and control-area scores, with the same radar charts as the scoring workbook.
4. **Assess** scores inherent risk, controls and residual risk. Each run is a new assessment. Vendor detail compares assessments and plots the trend.
5. **Admin** edits the questionnaire and is protected by the admin password.
6. **Knowledge Base** stores SYLLC standards and guidance. The AI review uses it to judge vendor evidence.

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string. Required. |
| `ANTHROPIC_API_KEY` | Enables the AI review. Without it only the offline keyword scan runs. |
| `VRA_ADMIN_PASSWORD` | Admin page password. It can also come from `admin_password` in `.streamlit/secrets.toml`. |
| `VRA_REVIEW_MODEL` | AI review model. Default `claude-opus-5-5`. |
| `VRA_REVIEW_EFFORT` | Review reasoning effort: `low`, `medium`, `high`, `xhigh`, or `max`. Default `high`. |
| `VRA_DB_POOL_SIZE` | Database connections per process. Default 5. |
| `VRA_KB_FULL_TEXT_CHARS` | Knowledge base text sent in full to each review. Default 300000. Past this, reviews retrieve passages. |
| `VOYAGE_API_KEY` | Optional. Enables meaning-based knowledge base search. |
| `VRA_EMBEDDING_MODEL` | Voyage model. Default `voyage-4`. |
| `VRA_KB_MIN_SIMILARITY` | Minimum cosine similarity for meaning-based matches. Default 0.3. |

Behind oauth2-proxy, questionnaire changes are logged against the email in `X-Auth-Request-Email`. Local runs record `admin`.

## Scoring

The security questionnaire matches SYLLC's scoring workbook. Each response is Satisfactory or Unsatisfactory. The actual score is the question weight when Satisfactory, otherwise zero. The possible score is the weight. Overall and group scores are actual divided by possible. Scores are grouped by the six NIST functions and by control area.

The default has 67 weighted questions worth 30.1 points. Only a fully answered question starts as Satisfactory. Analysts can change responses on the Review page. Saved reviews keep their weights, so later questionnaire edits do not rewrite old scores. The Review page exports an Excel workbook with live formulas.

Risk scoring uses three parts:

- **Inherent**: data sensitivity, volume, system access, business criticality and subprocessors.
- **Control**: assurance, encryption, identity, incident response, privacy terms and BCP.
- **Residual**: `inherent × (1 - 0.75 × control/5)`.

Residual tiers are Low below 2, Moderate from 2 to 3, High from 3 to 4, and Critical at 4 or more. Review cadence is 36, 24, 12 or 6 months.

Vendor criticality is set separately as Low, Moderate, High or Critical. It records the business impact of losing or compromising the vendor.

Radar charts show inherent and control answers for each assessment. Vendor detail compares assessments and plots scores over time.

## Reviews and the knowledge base

The questionnaire lives in Postgres and is seeded from `app/company_questionnaire.py`. After that, Admin is the source of truth. Every change is logged.

The Review page marks questions Answered, Partially answered or Not answered. It includes evidence, missing items and a follow-up request. It can run an AI review with Claude or an offline keyword scan. AI reviews send uploaded documents to Anthropic. Analyst notes can add scope and facts confirmed outside the documents, but they are never quoted as vendor evidence.

The knowledge base holds SYLLC standards, contract terms and guidance. Reference material is never counted as vendor evidence. Small knowledge bases are sent in full with each review. Larger ones use search per batch. Search uses Postgres full-text search, with optional Voyage embeddings in pgvector.

Allowed uploads are PDF, Word, Excel, CSV, TXT, PNG and JPG up to 25 MB. Files are stored in Postgres with a SHA-256 hash. Expiry comes from the issue date and document type unless set by hand. Expired documents count as outstanding. Strong control claims without a current supporting document are flagged on the assessment.

Change questions in `app/questionnaire.py`, formulas in `app/scoring.py`, and document rules in `app/documents.py`.
