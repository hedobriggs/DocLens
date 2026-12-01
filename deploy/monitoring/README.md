# Monitoring DocLens

Three files for the home server's Prometheus and Grafana:

| File | What it is |
| --- | --- |
| `prometheus-scrape.yml` | Scrape jobs for the API (`backend:8000/metrics`) and the upload worker (`worker:9100`). |
| `doclens-alerts.yml` | Alert rules, each with a plain-English summary. |
| `grafana-dashboard.json` | A dashboard: services up, documents by status, queue wait, API traffic and latency, AI answers, tokens, uploads, deletions and sign-ins. Import it in Grafana and pick your Prometheus data source. |

## What the alerts mean

- **Backend / worker / database down:** a container stopped or cannot reach Postgres.
- **Uploads stuck:** a document has waited more than 15 minutes for the worker.
- **Processing failures:** several uploads failed because of a component (embedding, index, storage), not because the PDF was too big.
- **AI errors / AI slow:** the AI provider is failing after retries, or answers are slow.
- **Server errors:** the API is returning 5xx responses.
- **Login failures spike:** many wrong passwords in a short time.

Check the rules with `promtool check rules doclens-alerts.yml`.
