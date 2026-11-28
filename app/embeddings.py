"""Voyage AI embeddings for knowledge base passages.

Optional. With VOYAGE_API_KEY set, passages are embedded when they are
indexed and knowledge base search adds meaning-based matches to keyword
matches. Without it, nothing here is called and search is keyword only.
"""

from __future__ import annotations

import os
from typing import List

import requests

API_URL = "https://api.voyageai.com/v1/embeddings"
# voyage-4 is Voyage's general-purpose retrieval model. Every 4-series model
# shares one embedding space, so the model can change without re-embedding.
DEFAULT_MODEL = "voyage-4"
DIMENSIONS = 1024  # must match kb_chunks.embedding vector(1024)
BATCH_SIZE = 128
MAX_INPUT_CHARS = 30_000  # well under the model's 32k token input limit


class EmbeddingError(Exception):
    pass


def enabled() -> bool:
    return bool(os.getenv("VOYAGE_API_KEY", "").strip())


def model() -> str:
    return os.getenv("VRA_EMBEDDING_MODEL", DEFAULT_MODEL)


def embed(texts: List[str], input_type: str) -> List[List[float]]:
    """Embed texts as "document" (passages) or "query" (search text), in order."""
    key = os.getenv("VOYAGE_API_KEY", "").strip()
    if not key:
        raise EmbeddingError("VOYAGE_API_KEY is not set.")
    out: List[List[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        batch = [" ".join(t.split())[:MAX_INPUT_CHARS] or " " for t in texts[start:start + BATCH_SIZE]]
        try:
            resp = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {key}"},
                json={"input": batch, "model": model(), "input_type": input_type,
                      "output_dimension": DIMENSIONS},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise EmbeddingError(f"Could not reach Voyage ({type(exc).__name__}).") from exc
        if resp.status_code != 200:
            raise EmbeddingError(f"Voyage returned HTTP {resp.status_code}: {resp.text[:200]}")
        data = sorted(resp.json()["data"], key=lambda d: d["index"])
        if len(data) != len(batch) or any(len(d["embedding"]) != DIMENSIONS for d in data):
            raise EmbeddingError("Voyage returned an unexpected number or size of embeddings.")
        out += [d["embedding"] for d in data]
    return out


def to_vector(values: List[float]) -> str:
    """pgvector text form, e.g. [0.1,0.2]."""
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"
