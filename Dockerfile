# Built natively on Apple silicon for the arm64 cluster. See scripts/build-push.sh.
FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# uid 1000 matches the pod securityContext.
RUN groupadd --gid 1000 vra && useradd --uid 1000 --gid vra --no-create-home --shell /usr/sbin/nologin vra

WORKDIR /app
COPY requirements-lock.txt ./
RUN pip install -r requirements-lock.txt

# Owned by root, so the app user can read the code but not change it.
COPY . .
# Bytecode is compiled here because the root filesystem is read only at runtime.
RUN python -m compileall -q app pages Home.py

# Production settings layered on .streamlit/config.toml. HOME points at the
# writable /tmp mount so Streamlit never tries to write elsewhere.
ENV HOME=/tmp \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none \
    STREAMLIT_CLIENT_SHOW_ERROR_DETAILS=type \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

USER 1000:1000
EXPOSE 8501
CMD ["streamlit", "run", "Home.py"]
