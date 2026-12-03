# DocLens

Ask questions about text-based PDFs and receive answers with document/page
citations. DocLens runs a Next.js frontend, a Python API and Qdrant using Docker.

**[Installation and operation](deploy/portable/README.md)** ·
[Architecture](docs/ARCHITECTURE.md) · [Testing](docs/TESTING.md) ·
[Sign-in setup](deploy/authentik/README.md) · [Monitoring](deploy/monitoring/README.md)

## Repository

- `frontend/` — login, document upload and question workspace.
- `backend/` — bounded PDF processing, retrieval, AI answers (Gemini, a local Ollama model or Claude on Bedrock) with retries, and citations. The RAG pipeline (loading, splitting, embeddings, retriever, prompt and chat models) is built with LangChain; see `docs/ARCHITECTURE.md`.
- `deploy/portable/` — the single supported Docker package and synthetic smoke test.
- `tests/` — upload/recovery, coverage, browser and publication regressions.
- `docs/` — architecture, test instructions and the current cleanup review.

The legal-workspace UI and reviewed complete-document answer path are included.
Uploads are limited to **100 MiB / 2,000 pages** by default and are processed in
the background with a progress bar (Postgres queue, MinIO file storage, worker
container). Scanned PDFs require OCR, which is not provided.
Questions and retrieved text are sent to the chosen AI provider (Google Gemini by default). Verify generated answers
against your original documents; keep source PDFs outside the vector index.

## Start and stop

In a clean checkout, copy `.env.example` to a private `.env` (mode 0600) without
overwriting an existing file. Set your Gemini key, administrator email and password,
and the database and file-storage passwords. Then:

```sh
docker compose up -d --wait
```

Docker builds the current images using cached layers and performs private first-time setup automatically.
**No host Python/Node installation or manual build/configuration commands.**

Stop with:

```sh
docker compose down
```

Documents and saved settings survive normal down/up. **Never add `-v`.** New
installs use separate project-scoped volumes; old Mac data is not migrated or
attached. See the installation guide for existing installations, resource bounds,
private settings and cloud HTTPS requirements.

## Release status

This is a **release candidate**, not approval to deploy or replace an existing
installation. Linux amd64 Docker is the packaging target; Linux arm64 also builds and
is used for the Oracle Cloud demo VM ([`deploy/oracle/README.md`](deploy/oracle/README.md)). Physical Intel Mac,
Safari, VoiceOver and whole-stack resource limits on an 8 GB Mac remain unverified.
The default product is this PDF upload-and-question application. The earlier
workspace/job/migration implementation is preserved on
[`archive/platform-milestone-2`](https://github.com/hedobriggs/DocLens/tree/archive/platform-milestone-2).
Its retirement from the default tree was explicitly authorized; no databases,
original documents or running installations were migrated or deleted.
See [cleanup scope and verification](docs/CLEANUP.md).

Use a fresh Docker project for synthetic validation. Never copy original volumes
or credentials into test fixtures. Runtime secrets, indexes, screenshots, logs and
personal backups do not belong in Git. Historical review artifacts remain
recoverable from Git history rather than duplicated in the current tree.
