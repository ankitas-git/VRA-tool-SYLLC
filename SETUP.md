# Quick setup

1. Install [devbox](https://www.jetify.com/devbox).
2. `devbox run setup` creates the virtualenv, starts a local Postgres on port 5434, creates the schema and seeds the SYLLC questionnaire.
3. `cp .streamlit/secrets.toml.example .streamlit/secrets.toml` and set `admin_password`.
4. Optional: `export ANTHROPIC_API_KEY=sk-ant-...` for the AI document review.
5. `devbox run dev` opens the app at http://localhost:8501.

Run tests with `devbox run test`. Stop the database with `devbox run db:stop`.

See README.md for deployment and configuration details.

## Vendor questionnaire

Blank, ready-to-send copies of the 67-question questionnaire (Excel and Word) are in `questionnaire/`.
After you edit questions on the Admin page, regenerate them against your database with:

    devbox run -- .venv/bin/python -m tools.export_vendor_questionnaire questionnaire

The vendor copies leave out internal scoring data (weights, NIST functions, keywords).
