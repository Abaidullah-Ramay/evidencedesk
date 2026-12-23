# Deployment and operations — EvidenceDesk

**Status: not deployed anywhere.** Verified only as a local process and a local Docker Compose stack (2026-12-23).
The project is a portfolio demonstration over fictional data. It has **no authentication**, so do not expose it on a
public network as-is.

## Requirements

| | |
|---|---|
| Runtime | Python 3.12 with [uv](https://docs.astral.sh/uv/) 0.13+, **or** Docker 24+ with Compose v2 |
| Ports | API `8106`, UI `8506`, bound to `127.0.0.1` by default (`EVIDENCEDESK_API_PORT`, `EVIDENCEDESK_UI_PORT`) |
| Disk | About 80 KB of generated data under `data/generated/`, plus the SQLite DB and logs under `.runtime/` |
| Network | None in fixture mode. Live mode makes outbound HTTPS calls to the Anthropic API only. |
| Secrets | None in fixture mode. Live mode: `ANTHROPIC_API_KEY`, or an `ant auth login` profile. Never in the image or the repo. |

## Option A — local processes

```bash
uv sync --frozen --extra ui --group dev
uv run evidencedesk seed            # generates data/generated/ and verifies the manifest hash
uv run evidencedesk api             # http://127.0.0.1:8106  (OpenAPI at /docs)
uv run evidencedesk ui              # http://127.0.0.1:8506  (second terminal)
uv run evidencedesk smoke           # end-to-end HTTP check against the running API
```

## Option B — Docker Compose

```bash
docker compose up --build -d        # project name: evidencedesk-06
docker compose ps                   # both services should report (healthy)
uv run evidencedesk smoke           # or: curl -fsS http://127.0.0.1:8106/readyz
docker compose down                 # add -v to also delete the run database volume
```

* One image (`Dockerfile`) serves both services. Dependencies are installed with `uv sync --frozen`, and the dataset
  is generated at build time and checked against `data/manifest.json`.
* Runs as the non-root user `app` (uid 10001). Run state lives in the `runtime` named volume.
* Health: the API container is healthy when `/readyz` returns 200. The UI starts only after that and has its own
  health check on `/_stcore/health`.
* Live mode: `EVIDENCEDESK_MODE=live ANTHROPIC_API_KEY=... docker compose up -d`. This costs money, within the
  per-run caps in `.env.example`.

## Health and readiness

| Probe | Meaning |
|---|---|
| `GET /healthz` → 200 | The process is serving HTTP (liveness) |
| `GET /readyz` → 200 / 503 | The dataset files hash to the committed manifest, SQLite answers and, in live mode, credentials are present. The JSON body says which check failed. |

## Operational behaviour

* **Restarts.** On startup, runs that were in flight are marked `interrupted`. `POST /research-runs/{id}/resume`
  continues them and reuses completed worker results (fixture mode adds no cost; in live mode the reuse avoids
  repeating model calls). A run cannot resume if its plan was edited in the meantime.
* **Limits.** At most 2 active runs, 3 concurrent workers per run, 90 tool calls per run, a 90 s worker timeout and a
  600 s run timeout. Live mode adds a 400k-token cap and a $3 estimated-cost cap per run. All are configurable
  downward (and upward only to hard caps), see `.env.example`.
* **Logs.** Standard output, structured as `key=value` for model calls (purpose, model, stop reason, token counts,
  request id). No prompts, documents or secrets are logged. No hosted tracing.
* **Data.** `.runtime/evidencedesk.sqlite3` holds plans, runs, events and briefs. Deleting it resets history and does
  not touch the corpus.

## Upgrades and rollback

* Changing the generator changes the dataset hash: `seed` then fails until `evidencedesk seed --update-manifest` is
  run deliberately, and the evaluation must be re-run and its reports re-committed (CI enforces reproducibility).
* Rollback = redeploy the previous image tag or commit. The SQLite schema is created idempotently (`CREATE TABLE IF
  NOT EXISTS`). There are no migrations yet, so if a future schema change is incompatible, move the old `.runtime/`
  aside rather than mixing versions.

## Before any public deployment (not done)

Add authentication and authorisation for plan approval, put TLS and rate limiting in front, keep live mode off or
behind per-user quotas, set `EVIDENCEDESK_API_HOST`/`UI_HOST` deliberately, and keep the fictional-data banner.
