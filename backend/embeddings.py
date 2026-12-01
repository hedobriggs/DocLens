"""Text embeddings through LangChain's Hugging Face integration.

`embedder` is a standard LangChain `Embeddings` object (HuggingFaceEmbeddings,
running all-MiniLM-L6-v2 locally with sentence-transformers), so anything in
LangChain that takes embeddings can use it. The two helpers below add what
DocLens needs on top: one model call at a time (inference_lock), batches with
progress for large uploads, and a cancel check between batches.
"""
import logging
import time
import os
import torch
from threading import RLock
inference_lock = RLock()
INFERENCE_THREADS = int(os.getenv("DOCLENS_INFERENCE_THREADS", "2"))
if not 1 <= INFERENCE_THREADS <= 4:
    raise ValueError("DOCLENS_INFERENCE_THREADS must be between 1 and 4")
torch.set_num_threads(INFERENCE_THREADS)
torch.set_num_interop_threads(1)

from langchain_huggingface import HuggingFaceEmbeddings

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
BATCH_SIZE = 32

logger = logging.getLogger("doclens")

# Load the embedding model once.
embedder = HuggingFaceEmbeddings(
    model_name=MODEL_NAME,
    encode_kwargs={"batch_size": BATCH_SIZE},
)


def create_embedding(text: str) -> list[float]:
    """Embed one search question."""
    with inference_lock:
        return embedder.embed_query(text)


def create_embeddings(texts: list[str], check=lambda: None, progress=lambda done, total: None) -> list[list[float]]:
    """Embed document chunks in batches, reporting progress after each batch."""

    if not texts:
        return []

    total = len(texts)
    embeddings = []
    start_time = time.perf_counter()

    logger.info(
        "Embedding started | total_chunks=%d | batch_size=%d",
        total,
        BATCH_SIZE,
    )

    for start in range(0, total, BATCH_SIZE):
        batch = texts[start:start + BATCH_SIZE]

        check()
        with inference_lock:
            check()
            batch_embeddings = embedder.embed_documents(batch)
        check()

        embeddings.extend(batch_embeddings)
        progress(len(embeddings), total)

        logger.info(
            "Embedding progress | completed=%d | total=%d | elapsed=%.1fs",
            min(start + len(batch), total),
            total,
            time.perf_counter() - start_time,
        )

    logger.info(
        "Embedding completed | total_chunks=%d | elapsed=%.1fs",
        total,
        time.perf_counter() - start_time,
    )

    return embeddings
