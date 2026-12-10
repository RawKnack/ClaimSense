"""Lightweight policy RAG over policy terms + adjudication rules."""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from app.core.config import get_settings

logger = logging.getLogger(__name__)

CHUNK_SIZE = 400


@dataclass
class PolicyChunk:
    chunk_id: str
    source: str
    text: str
    tokens: list[str]
    keywords: set[str]


def _tokenize(text: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[a-zA-Z0-9]{2,}", text)]


def _chunk_text(source: str, text: str, prefix: str) -> list[PolicyChunk]:
    chunks: list[PolicyChunk] = []
    words = text.split()
    for i in range(0, len(words), CHUNK_SIZE // 4):
        segment = " ".join(words[i : i + CHUNK_SIZE // 4])
        if len(segment) < 40:
            continue
        tokens = _tokenize(segment)
        chunks.append(
            PolicyChunk(
                chunk_id=f"{prefix}_{len(chunks)}",
                source=source,
                text=segment,
                tokens=tokens,
                keywords=set(tokens),
            )
        )
    return chunks


@lru_cache
def load_policy_chunks() -> list[PolicyChunk]:
    settings = get_settings()
    chunks: list[PolicyChunk] = []

    if settings.policy_terms_path.exists():
        policy_json = json.loads(settings.policy_terms_path.read_text(encoding="utf-8"))
        chunks.extend(_chunk_text("policy_terms.json", json.dumps(policy_json, indent=2), "policy"))

    if settings.adjudication_rules_path.exists():
        rules_text = settings.adjudication_rules_path.read_text(encoding="utf-8")
        chunks.extend(_chunk_text("adjudication_rules.md", rules_text, "rules"))

    logger.info("Loaded %s policy RAG chunks", len(chunks))
    return chunks


def retrieve_policy_context(
    diagnosis: str | None = None,
    treatment: str | None = None,
    top_k: int = 3,
    db=None,
) -> list[dict[str, str]]:
    """Retrieve policy context using lightweight BM25-style scoring (no heavy ML weights)."""
    query_text = f"{diagnosis or ''} {treatment or ''}".strip()
    query_tokens = set(_tokenize(query_text))
    chunks = load_policy_chunks()
    if not query_tokens or not chunks:
        return []

    n_docs = len(chunks)
    avg_len = sum(len(c.tokens) for c in chunks) / max(n_docs, 1)
    df = Counter(tok for c in chunks for tok in c.keywords if tok in query_tokens)

    scored: list[tuple[float, PolicyChunk]] = []
    k1, b = 1.5, 0.75
    for chunk in chunks:
        tf = Counter(chunk.tokens)
        dl = len(chunk.tokens) or 1
        score = 0.0
        for tok in query_tokens:
            if tok not in tf:
                continue
            idf = math.log((n_docs - df[tok] + 0.5) / (df[tok] + 0.5) + 1.0)
            freq = tf[tok]
            score += idf * (freq * (k1 + 1)) / (freq + k1 * (1 - b + b * dl / avg_len))
        if score > 0:
            scored.append((score, chunk))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        {"chunk_id": c.chunk_id, "source": c.source, "text": c.text}
        for _, c in scored[:top_k]
    ]
