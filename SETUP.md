# Setup

See [README.md](README.md) for the full setup and configuration.

```bash
devbox run setup
devbox run dev
```

Open http://localhost:8501. Tests run with `devbox run test`.

To run an AI review, set `ANTHROPIC_API_KEY`. The Admin page uses `VRA_ADMIN_PASSWORD` or `admin_password` in `.streamlit/secrets.toml`.
