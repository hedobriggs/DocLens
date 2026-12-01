# DocLens architecture

The frontend authenticates one configured administrator and forwards authenticated
requests to the private Python backend. Qdrant stores document chunks, embeddings
and publication pointers. Docker Compose exposes only the frontend on loopback;
an optional Caddy proxy supplies HTTPS. Backend and database ports stay private.

Every document belongs to one user. The frontend puts the signed-in user's
stable ID in the session (`sub`) and forwards it to the backend in the
`X-DocLens-User` header, next to the internal key. The backend stores that ID as
`owner_id` on every vector point and publication pointer, and every search,
listing and complete-document read filters by it, so users only ever see their
own documents. Two users can upload files with the same name without affecting
each other. Points indexed before ownership existed have no owner and are never
shown to anyone. The built-in email/password account uses `local:` plus a hash
of the email as its ID; the planned sign-in provider will supply its own IDs.
Sessions created before this change must sign in again.
`tests/test_user_isolation.py` checks that user A cannot see user B's data.

Uploads are processed in the background. The API checks the upload (signed-in
user, PDF header, size), stores the file in MinIO under `<user id>/<document id>.pdf`,
adds a row to the Postgres `documents` table and answers `202` straight away.
A separate worker container (`worker.py`) claims queued rows one at a time
(`SELECT ... FOR UPDATE SKIP LOCKED`, so more workers can be added), reads the
pages, embeds and indexes them, and writes its stage and percentage back to the
row. The dashboard lists the user's documents from `GET /documents` and refreshes
every two seconds while any are processing, showing a progress bar. If a worker
dies mid-job the row is retried after 45 minutes, up to three attempts.

Default limits are 100 MiB, 2,000 pages, 10 million extracted characters (100,000
per page), 15,000 passages and 30 minutes of processing per document. They are set
by `DOCLENS_MAX_UPLOAD_MB`, `DOCLENS_MAX_PAGES`, `DOCLENS_MAX_TEXT_CHARACTERS`,
`DOCLENS_MAX_CHUNKS` and `DOCLENS_PROCESSING_SECONDS` (the frontend shows 100 MiB and
2,000 pages; change both together). The file transfer itself is bounded to 240
seconds in the backend, 270 in the gateway and 290 in the browser. A failed job
keeps any earlier indexed version of that document and shows the reason in the list.

Users control their data (see the in-app page at `/privacy`):

- **Signing out** keeps everything.
- **Delete a document** (`DELETE /documents/{id}`) removes every revision of it from
  Qdrant, its file from MinIO and its row from Postgres. The row goes last, so a
  part-way failure leaves the document listed and the delete can simply be retried.
- **Delete my account** (`DELETE /account`) does the same for all of the user's
  documents and removes their `users` row, then signs them out.
- **Auto-delete:** asking about a document (or re-uploading it) sets its
  `last_used_at`. Once an hour the worker emails a warning for documents unused
  for 23 days and deletes those unused for 30 days (`DOCLENS_RETENTION_DAYS`,
  `DOCLENS_RETENTION_WARNING_DAYS`). Email needs the optional `SMTP_*` settings;
  without them deletion still happens on schedule and the list shows each
  document's delete date. Deletes refuse while a document is still processing.

Replacement stages a complete new revision and then changes a publication pointer.
Existing points are retained, including after failed or uncertain publication.
Retrieval captures one visibility snapshot, so concurrent replacements do not mix
revisions. Retired revisions accumulate; cleanup remains inventory-only. No
original PDFs, customer ownership or provenance may be inferred from filenames.

Ordinary questions use hybrid retrieval and reranking of three passages.
Comprehensive questions gather one selected document's visible passages, bounded
by 120,000 context characters and 1,500 chunks. Oversized requests fail explicitly;
they do not generate a truncated “complete” list. Detection is an English heuristic
and the API also accepts `comprehensive: true`.

The AI pipeline is built with LangChain:

| Step | LangChain piece | File |
|---|---|---|
| Load | each PDF page becomes a `Document` (PyMuPDF reads it, with the limits above) | `upload_processing.py` |
| Split | `RecursiveCharacterTextSplitter`, about 1,000 characters with 200 overlap | `chunking.py` |
| Embed | `HuggingFaceEmbeddings` (all-MiniLM-L6-v2, runs locally) | `embeddings.py` |
| Retrieve | `DocLensRetriever`, a `BaseRetriever` over the hybrid search below, fixed to one user | `vector_store.py` |
| Answer | `ChatPromptTemplate` piped into the chat model and a reply reader (LCEL) | `generation.py` |
| Switch | `ChatGoogleGenerativeAI`, `ChatOllama` or `ChatBedrockConverse`, picked by `LLM_PROVIDER` | `generation.py` |

The retriever keeps DocLens's own Qdrant search instead of LangChain's
`QdrantVectorStore`, because that search is where per-user isolation and the
revision snapshot live. Hybrid search = Qdrant vectors + BM25 keywords, fused by
rank, then a cross-encoder reranks the candidates.

The AI provider receives the question and retrieved context and returns source
numbers; the API maps them back to document/page/chunk citations. `LLM_PROVIDER`
chooses Gemini (default), Ollama (a local model on the home server) or Claude on
Amazon Bedrock. Every call has a 60-second timeout; timeouts, lost connections, rate
limits, server errors and unreadable replies are retried up to three times with
growing pauses (two minutes at most overall). Permanent errors fail at once, and
the user sees a short "temporarily unavailable" message (HTTP 503) instead of a
server error. Logs record only the error type, never prompt or document text.
Original-page viewing is not implemented. Model output may still be incomplete
or inaccurate.

Monitoring: the API serves Prometheus metrics at `/metrics` (HTTP traffic,
upload stages, AI calls and tokens, sign-ins, deletions, and documents by status
with the oldest queue wait read from Postgres at scrape time). The worker serves
its own on port 9100. `deploy/monitoring/` holds the scrape jobs, alert rules and
a Grafana dashboard; neither port is published outside Docker.

Runtime memory controls remain backend 1,536 MiB/two CPUs and frontend 512 MiB.
Qdrant, Docker, models and host need additional capacity. These caps are not proof
that a whole installation fits an 8 GB Mac. Pinned models are built into the
backend image and operate offline at runtime; Gemini still needs network access.

The earlier workspace/durable-admission platform, including PostgreSQL migrations
and storage reservations, is retained on `archive/platform-milestone-2` at
`31eb3455cd5dc02c47f343d62328d41c8a2c3458`. It is not part of the default PDF
application after the authorized consolidation. Existing platform databases and
volumes remain untouched; restoring its code is not a data migration.

Root Compose startup adds one short-lived setup container, not a background job
system. It has no network, sees initial credentials only as a read-only secret,
and writes role-separated private settings to `app_config`. The backend/frontend
mount that volume read-only as different non-root UIDs. Settings and session
identities persist across down/up; mismatching input, partial setup and an existing
unowned index cause rejection without replacement. API/frontend entrypoints load
only their own settings; parsing, inference, retrieval and publication are unchanged.
