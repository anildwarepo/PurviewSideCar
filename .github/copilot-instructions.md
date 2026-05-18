# PurviewSideCar — Project Guidelines

Standalone Python scripts that automate Microsoft Purview tasks (asset tagging, business metadata, classification, governance-domain management) via REST APIs.

## Environment

- Python `>=3.12`, dependency manager: **uv** (`uv sync`, `uv add <pkg>`).
- Always run scripts via the local virtual env: `.\.venv\Scripts\python.exe <script>.py`.
- Secrets and config come from `.env` (loaded via `python-dotenv`). Required keys vary per script but commonly include:
  - `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`
  - `PURVIEW_ACCOUNT_NAME` (the bare account name, not the FQDN)
- Never hard-code secrets, account names, or tenant IDs in source files.

## Auth Pattern (use everywhere)

1. `load_dotenv()` at module top.
2. Build credentials with the dual pattern from `purview_asset_tagging.py`:
   - Prefer `DefaultAzureCredential` (supports `az login` / managed identity).
   - Fall back to `ClientSecretCredential` only when SP env vars are present.
3. Acquire tokens against the correct scope:
   - Atlas / Catalog data-plane: `https://purview.azure.net/.default` against `https://<account>.purview.azure.com`
   - Unified Catalog (preview): `https://purview.azure.net/.default` against `https://api.purview-service.microsoft.com`

## REST API Conventions

- Always set `Authorization: Bearer <token>`, `Content-Type: application/json`, `Accept: application/json`.
- Pin the `api-version` query param explicitly (Unified Catalog preview: `2026-03-20-preview`).
- Use `requests` with an explicit `timeout=` (60s default).
- On `>=400`: log `resp.status_code` + `resp.text`, then `raise_for_status()`.
- Respect documented rate limits (e.g. 150 req / 20s for UC Update) — back off on `429`.

## Code Style

- Each script is a standalone CLI with `argparse` and a `main()` returning an exit code.
- Use the shared logging helpers (`info`, `step`, `warn`, `error`) with UTC timestamps — see `purview_asset_tagging.py` for the canonical implementation.
- Prefer small focused functions; type-hint public helpers.
- Keep destructive operations (`PUT`, `DELETE`) behind a `--dry-run` flag when bulk-processing.

## Reference Files

- Auth + Atlas tagging: `purview_asset_tagging.py`
- Atlas business metadata typedefs + assignment: `purview_business_metadata_tagging.py`
- Classification on assets: `purview_data_classification.py`
- Smart-scan + tag pipeline: `purview_smart_scan_and_tag.py`
- Unified Catalog governance domain creation: `create_governance_domain.py`

## Anti-patterns

- Don't introduce new HTTP clients (stick with `requests`) or alternative auth libs.
- Don't add features beyond what's asked — these scripts are intentionally small and operational.
- Don't commit `.env`, tokens, or anything under `.venv/`.
