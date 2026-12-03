"""Ask a real Ollama model one cited question through DocLens's answer code.

Used by CI's arm64 job (and handy on the Oracle VM) to prove the Ollama path works
on arm64 and to time a CPU answer. Run it inside the backend image so the exact
dependencies are used, for example:

    docker compose exec -T backend python - < tests/oracle_ollama_smoke.py

Environment: OLLAMA_URL, OLLAMA_MODEL (defaults as in generation.py).
"""
import os
import sys
import time

os.environ["LLM_PROVIDER"] = "ollama"
sys.path.insert(0, "/app")
if "__file__" in globals():  # run from a checkout instead of the image
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))

from langchain_core.documents import Document  # noqa: E402
import generation  # noqa: E402

chunks = [
    Document(page_content="This Services Agreement may be terminated by either party on ninety (90) days' "
                          "prior written notice to the other party.",
             metadata={"document_name": "synthetic-agreement.pdf", "page_number": 4}),
    Document(page_content="The Supplier's total liability under this Agreement shall not exceed the fees "
                          "paid in the twelve (12) months preceding the claim.",
             metadata={"document_name": "synthetic-agreement.pdf", "page_number": 7}),
    Document(page_content="This Agreement is governed by the laws of England and Wales.",
             metadata={"document_name": "synthetic-agreement.pdf", "page_number": 9}),
]

started = time.monotonic()
reply = generation.generate_answer("How much notice is needed to terminate the agreement?", chunks)
elapsed = time.monotonic() - started
print(f"model={generation.OLLAMA_MODEL} seconds={elapsed:.1f} reply={reply}")
assert isinstance(reply.get("answer"), str) and reply["answer"].strip(), reply
assert all(1 <= int(i) <= len(chunks) for i in reply.get("source_ids", [])), reply
