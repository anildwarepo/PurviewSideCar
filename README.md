# Purview SideCar

Standalone Python scripts that automate Microsoft Purview tasks via REST APIs — asset tagging, business metadata, classification, governance domains, data products, glossary management, and workflow inspection.

---

## Prerequisites

| Requirement | Details |
|-------------|---------|
| **Python** | `>= 3.12` |
| **uv** | Dependency manager ([install guide](https://github.com/astral-sh/uv)) |
| **Azure identity** | Either `az login` (interactive) **or** a Service Principal with `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` |
| **Purview account** | A Microsoft Purview account with appropriate role assignments for the APIs you intend to call |

### Optional (script-specific)

| Requirement | Needed by |
|-------------|-----------|
| Azure AI Language resource | `purview_smart_scan_and_tag.py` |
| Azure OpenAI deployment | `purview_smart_scan_and_tag.py` (falls back to heuristics if unavailable) |
| `PyPDF2` | `purview_smart_scan_and_tag.py` (PDF text extraction) |

---

## Setup

```powershell
# Clone the repo
git clone <repo-url>
cd PurviewSideCar

# Create virtual environment and install dependencies
uv sync

# Copy the example and fill in your values
copy .env.example .env   # then edit .env
```

### `.env` file

Create a `.env` file in the project root. **Never commit this file.**

```ini
# ── Authentication (pick one approach) ──────────────────────────
# Option A: Service Principal (required for non-interactive / CI)
AZURE_TENANT_ID=<your-tenant-id>
AZURE_CLIENT_ID=<your-client-id>
AZURE_CLIENT_SECRET=<your-client-secret>

# Option B: az login / DefaultAzureCredential — no env vars needed

# ── Purview ─────────────────────────────────────────────────────
# Bare account name (NOT the FQDN). Example: "contoso" → contoso.purview.azure.com
PURVIEW_ACCOUNT_NAME=<your-purview-account>

# ── Governance Domain defaults (optional) ───────────────────────
# DOMAIN_NAME=My Domain
# DOMAIN_DESCRIPTION=A governance domain for ...
# DOMAIN_TYPE=FunctionalUnit
# DOMAIN_STATUS=Draft
# DOMAIN_ID=<uuid>

# ── Data Product defaults (optional) ───────────────────────────
# DATA_PRODUCT_NAME=My Data Product
# DATA_PRODUCT_DESCRIPTION=...
# DATA_PRODUCT_TYPE=Dataset
# DATA_PRODUCT_STATUS=Draft
# DATA_PRODUCT_OWNER_ID=<entra-object-id>

# ── Glossary defaults (optional) ───────────────────────────────
# GLOSSARY_CSV=glossary.csv
# DOMAIN_NAME_FILTER=Finance

# ── Smart Scan (required only for purview_smart_scan_and_tag.py) ─
# AZURE_LANGUAGE_ENDPOINT=https://<resource>.cognitiveservices.azure.com
# AZURE_LANGUAGE_API_KEY=<key>
# AZURE_OPENAI_DEPLOYMENT=<deployment-name>  # auto-discovered if blank
```

---

## Running Scripts

All scripts are run through the local virtual environment:

```powershell
.\.venv\Scripts\python.exe <script>.py [arguments]
```

Each script is a standalone CLI with `--help`:

```powershell
.\.venv\Scripts\python.exe <script>.py --help
```

---

## Scripts

### 1. Asset Tagging — `purview_asset_tagging.py`

Apply labels to a Purview asset by Fabric FQDN or direct GUID.

```powershell
# Tag by FQDN
.\.venv\Scripts\python.exe purview_asset_tagging.py "<fabric-fqdn>" --labels Finance PII

# Tag by GUID, appending to existing labels
.\.venv\Scripts\python.exe purview_asset_tagging.py --guid <asset-guid> --labels Sensitive --append
```

| Argument | Required | Description |
|----------|----------|-------------|
| `fqdn` | No | Fabric FQDN (qualifiedName) of the asset |
| `--guid` | No | Asset GUID (skips FQDN lookup) |
| `--labels` | **Yes** | One or more labels to apply |
| `--append` | No | Append labels instead of replacing |

**Env vars:** `PURVIEW_ACCOUNT_NAME` (required), SP credentials (optional).

---

### 2. Business Metadata Tagging — `purview_business_metadata_tagging.py`

Three-step workflow: create business metadata type definitions → resolve asset GUIDs → attach metadata tags.

```powershell
# Full run
.\.venv\Scripts\python.exe purview_business_metadata_tagging.py

# Skip typedef creation (already done), dry-run only
.\.venv\Scripts\python.exe purview_business_metadata_tagging.py --skip-typedef --dry-run
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--skip-typedef` | No | Skip type-definition creation step |
| `--dry-run` | No | Show what would be applied without writing |

**Env vars:** `PURVIEW_ACCOUNT_NAME` (required), SP credentials (optional).

---

### 3. Data Classification — `purview_data_classification.py`

Apply a data classification (e.g. `MICROSOFT.PERSONAL.EMAIL`) to a Purview asset.

```powershell
# Classify by FQDN
.\.venv\Scripts\python.exe purview_data_classification.py "<fqdn>" --classification MICROSOFT.PERSONAL.EMAIL

# Classify by GUID, dry-run
.\.venv\Scripts\python.exe purview_data_classification.py --guid <guid> --classification MICROSOFT.PERSONAL.NAME --dry-run
```

| Argument | Required | Description |
|----------|----------|-------------|
| `fqdn` | No | Asset qualifiedName (has a built-in default) |
| `--guid` | No | Asset GUID (skips FQDN lookup) |
| `--classification` | No | Classification typeName (default: `MICROSOFT.PERSONAL.EMAIL`) |
| `--dry-run` | No | Resolve and display; don't write |

**Env vars:** `PURVIEW_ACCOUNT_NAME` (required), SP credentials (optional).

---

### 4. Smart Scan & Tag — `purview_smart_scan_and_tag.py`

AI-powered pipeline: extract text from a PDF → analyze with Azure AI Language (PII, sentiment, key phrases) and Azure OpenAI (document type, summary) → apply business metadata and classifications to the Purview asset.

```powershell
# Analyze a local PDF and tag the corresponding Purview asset
.\.venv\Scripts\python.exe purview_smart_scan_and_tag.py --pdf "docs/report.pdf" --fqdn "<asset-fqdn>"

# Dry-run
.\.venv\Scripts\python.exe purview_smart_scan_and_tag.py --dry-run
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--pdf` | No | Path to local PDF file (has a built-in default) |
| `--fqdn` | No | Purview qualifiedName of the asset |
| `--dry-run` | No | Analyze and display; don't write |

**Env vars:** `PURVIEW_ACCOUNT_NAME`, `AZURE_LANGUAGE_ENDPOINT`, `AZURE_LANGUAGE_API_KEY` (all required). `AZURE_OPENAI_DEPLOYMENT` (optional). SP credentials (optional).

---

### 5. Create Governance Domain — `create_governance_domain.py`

Create a Unified Catalog governance domain (business domain).

```powershell
.\.venv\Scripts\python.exe create_governance_domain.py --name "Finance" --description "Financial data governance" --type FunctionalUnit --status Draft
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--name` | Yes* | Domain name (*can come from `DOMAIN_NAME` env var) |
| `--description` | No | Domain description |
| `--type` | No | `FunctionalUnit`, `LineOfBusiness`, `DataDomain`, `Regulatory`, `Project` (default: `FunctionalUnit`) |
| `--parent-id` | No | Parent domain UUID for nesting |
| `--status` | No | `Draft` or `Published` (default: `Draft`) |

**Env vars:** SP credentials or `az login` (required). `DOMAIN_*` vars (optional defaults).

---

### 6. Create Data Product — `create_data_product.py`

Create a Unified Catalog data product under a governance domain, optionally linking assets.

```powershell
# Interactive domain picker, link two assets
.\.venv\Scripts\python.exe create_data_product.py \
    --name "Customer Analytics" \
    --description "Aggregated customer data" \
    --asset "<asset-fqdn-1>" --asset "<asset-fqdn-2>"

# Using a file of asset FQDNs
.\.venv\Scripts\python.exe create_data_product.py \
    --name "Sales Data" --domain-name "Finance" \
    --assets-file assets.txt
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--name` | Yes* | Data product name (*prompted if missing) |
| `--description` | No | Description (*prompted if missing) |
| `--type` | No | Product type (default: `Dataset`) |
| `--status` | No | `Draft`, `Published`, `Expired` (default: `Draft`) |
| `--domain-id` | No | Target governance domain UUID |
| `--domain-name` | No | Pick domain by name substring |
| `--owner-object-id` | No | Entra ID object ID of owner |
| `--business-use` | No | Business use statement |
| `--update-frequency` | No | e.g. Daily, Weekly, Monthly |
| `--endorsed` | No | Mark as endorsed |
| `--asset` | No | Asset FQDN to link (repeatable) |
| `--assets-file` | No | File with one asset FQDN per line |

**Env vars:** SP credentials or `az login` (required). `PURVIEW_ACCOUNT_NAME` (for asset linking). `DATA_PRODUCT_*`, `DOMAIN_ID` (optional defaults).

---

### 7. Move Data Product — `move_data_product.py`

Move data products between governance domains.

```powershell
# Move all products from one domain to another
.\.venv\Scripts\python.exe move_data_product.py \
    --source-domain-name "Old Domain" --target-domain-name "New Domain"

# Move specific product(s), dry-run
.\.venv\Scripts\python.exe move_data_product.py \
    --source-domain-id <uuid> --target-domain-id <uuid> \
    --product-id <product-uuid> --dry-run
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--source-domain-id` | No | Source domain UUID |
| `--source-domain-name` | No | Source domain by name |
| `--target-domain-id` | No | Target domain UUID |
| `--target-domain-name` | No | Target domain by name |
| `--product-id` | No | Specific product UUID (repeatable) |
| `--dry-run` | No | Show what would move; no writes |
| `--yes` | No | Skip confirmation prompt |

**Env vars:** SP credentials or `az login` (required).

---

### 8. Unlink Data Product — `unlink_data_product.py`

Remove all relationships from a data product (required before deletion).

```powershell
# Unlink all relationships
.\.venv\Scripts\python.exe unlink_data_product.py --product-id <uuid>

# Unlink only asset relationships, dry-run
.\.venv\Scripts\python.exe unlink_data_product.py --product-id <uuid> --type Asset --dry-run
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--product-id` | **Yes** | Data product UUID |
| `--type` | No | Only unlink this relationship type (e.g. Asset, Term) |
| `--dry-run` | No | Show what would be deleted; no writes |
| `--yes` | No | Skip confirmation prompt |

**Env vars:** SP credentials or `az login` (required).

---

### 9. List Data Product References — `list_data_product_references.py`

List entities referencing a data product (relationships, policies, access requests). Useful before attempting deletion.

```powershell
# Interactive product picker
.\.venv\Scripts\python.exe list_data_product_references.py

# By product ID, JSON output
.\.venv\Scripts\python.exe list_data_product_references.py --product-id <uuid> --json
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--product-id` | No | Data product UUID (interactive picker if omitted) |
| `--json` | No | Output raw JSON |

**Env vars:** SP credentials or `az login` (required).

---

### 10. List Workflow Runs — `list_workflow_runs.py`

List Purview workflows and per-step timestamps for every run.

```powershell
# List all workflows and recent runs
.\.venv\Scripts\python.exe list_workflow_runs.py

# Filter by workflow name, admin view, JSON output
.\.venv\Scripts\python.exe list_workflow_runs.py --workflow-name "approval" --admin --json

# Details for a single run
.\.venv\Scripts\python.exe list_workflow_runs.py --run-id <run-uuid>
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--workflow-name` | No | Filter workflows by name substring |
| `--run-id` | No | Show details for a single run |
| `--max-runs` | No | Max runs per workflow (default: 50) |
| `--admin` | No | Show runs from all users (requires Workflow Admin) |
| `--interactive` | No | Use `az login` / browser auth |
| `--json` | No | JSON output |

**Env vars:** `PURVIEW_ACCOUNT_NAME` (required), SP credentials (optional).

---

### 11. Export Glossary Terms — `export_glossary_terms.py`

Export Unified Catalog glossary terms from governance domain(s) to CSV.

```powershell
# Export from a specific domain
.\.venv\Scripts\python.exe export_glossary_terms.py --domain-name "Finance" --out finance_terms.csv

# Export from all domains
.\.venv\Scripts\python.exe export_glossary_terms.py --all-domains --out all_terms.csv
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--domain-id` | No | Source domain UUID |
| `--domain-name` | No | Filter/select domain by name |
| `--all-domains` | No | Export from every domain |
| `--out` | No | Output CSV path (default: `glossary_export.csv`) |

**CSV columns:** `name`, `acronym`, `description`, `status`, `domain_id`, `domain_name`, `id`

**Env vars:** SP credentials or `az login` (required). `DOMAIN_ID` (optional).

---

### 12. Load Glossary Terms — `load_glossary_terms.py`

Bulk-create glossary terms from CSV, or publish existing Draft terms.

```powershell
# Create terms from CSV
.\.venv\Scripts\python.exe load_glossary_terms.py --csv glossary.csv --domain-name "Finance"

# Publish all Draft terms in a domain
.\.venv\Scripts\python.exe load_glossary_terms.py --domain-name "Finance" --publish

# Publish specific terms
.\.venv\Scripts\python.exe load_glossary_terms.py --domain-id <uuid> --publish --term-name "Revenue" --term-name "EBITDA"

# Dry-run
.\.venv\Scripts\python.exe load_glossary_terms.py --csv terms.csv --domain-name "HR" --dry-run
```

| Argument | Required | Description |
|----------|----------|-------------|
| `--csv` | No | Path to CSV file (default: `glossary.csv`) |
| `--domain-id` | No | Target domain UUID |
| `--domain-name` | No | Pick domain by name |
| `--dry-run` | No | Print payloads without calling API |
| `--publish` | No | Publish Draft terms instead of creating new ones |
| `--term-name` | No | With `--publish`, only publish matching terms (repeatable) |

**CSV format:** Must have headers `name`, `acronym`, `description`, `status`.

**Env vars:** SP credentials or `az login` (required). `DOMAIN_ID`, `GLOSSARY_CSV`, `DOMAIN_NAME_FILTER` (optional).

---

## Purview Permissions

Each script requires specific Microsoft Purview role assignments on the identity (user or service principal) running it. The table below lists the **minimum role** needed.

### Atlas / Data Map scripts

These scripts operate on the legacy Atlas data-plane (`https://<account>.purview.azure.com`).

| Script | Operation | Minimum Role |
|--------|-----------|-------------|
| `purview_asset_tagging.py` | Search assets, write labels | **Data Curator** |
| `purview_business_metadata_tagging.py` | Create/delete type definitions, apply business metadata & labels | **Data Curator** |
| `purview_data_classification.py` | Search assets, apply classifications | **Data Curator** |
| `purview_smart_scan_and_tag.py` | All of the above (classifications + business metadata) | **Data Curator** |

> **Data Reader** is sufficient if you only need `--dry-run` (read-only search). Writes require **Data Curator**.

### Unified Catalog scripts

These scripts use the Unified Catalog data-governance API (`https://api.purview-service.microsoft.com`).

| Script | Operation | Minimum Role |
|--------|-----------|-------------|
| `create_governance_domain.py` | Create governance domains | **Governance Domain Creator** or **Data Governance Administrator** |
| `create_data_product.py` | Create data products, link assets | **Data Product Creator** (on the target domain) or **Data Governance Administrator** |
| `move_data_product.py` | Update data product domain assignment | **Data Product Owner** (on source & target domains) or **Data Governance Administrator** |
| `unlink_data_product.py` | Delete data product relationships | **Data Product Owner** or **Data Governance Administrator** |
| `list_data_product_references.py` | Read relationships, policies, access requests | **Data Reader** |
| `export_glossary_terms.py` | Read glossary terms | **Data Reader** |
| `load_glossary_terms.py` | Create/publish glossary terms | **Glossary Curator** (on the target domain) or **Data Governance Administrator** |

### Workflow scripts

| Script | Operation | Minimum Role |
|--------|-----------|-------------|
| `list_workflow_runs.py` | List own workflow runs | **None** (any authenticated user) |
| `list_workflow_runs.py --admin` | List all users' workflow runs | **Workflow Admin** |

> The `--admin` flag passes `viewMode=admin` to the API. Without the **Workflow Admin** role, the API returns `403 UserDoNotHavePermission`.

### Role assignment

Roles are assigned in the Microsoft Purview governance portal:

- **Data Map roles** (Data Reader, Data Curator): *Data Map → Collections → Role assignments*
- **Data Governance roles** (Governance Domain Creator, Data Product Creator, Glossary Curator, Data Governance Administrator): *Data Catalog → Governance domains → Manage access*
- **Workflow Admin**: *Management → Workflow authoring → Role assignments*

For service principals, grant the same roles to the SP's object ID in each of the above locations.

---

## Authentication

All scripts follow the same dual-auth pattern:

1. **`DefaultAzureCredential`** (preferred) — works with `az login`, managed identity, environment variables, etc.
2. **`ClientSecretCredential`** fallback — used automatically when `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, and `AZURE_CLIENT_SECRET` are all set in `.env`.

### API scopes

| API surface | Token scope | Base URL |
|-------------|------------|----------|
| Atlas / Catalog data-plane | `https://purview.azure.net/.default` | `https://<account>.purview.azure.com` |
| Unified Catalog (preview) | `https://purview.azure.net/.default` | `https://api.purview-service.microsoft.com` |
| Workflow | `https://purview.azure.net/.default` | `https://<account>.purview.azure.com` |

---

## Project Structure

```
├── purview_asset_tagging.py            # Label assets by FQDN/GUID
├── purview_business_metadata_tagging.py # Business metadata type defs + assignment
├── purview_data_classification.py      # Apply classifications to assets
├── purview_smart_scan_and_tag.py       # AI-powered PDF → metadata pipeline
├── create_governance_domain.py         # Create Unified Catalog governance domains
├── create_data_product.py             # Create data products, link assets
├── move_data_product.py               # Move data products between domains
├── unlink_data_product.py             # Remove data product relationships
├── list_data_product_references.py    # Inspect data product references
├── list_workflow_runs.py              # List workflow runs and step details
├── export_glossary_terms.py           # Export glossary terms to CSV
├── load_glossary_terms.py             # Bulk-load/publish glossary terms from CSV
├── glossary.csv                       # Sample glossary terms CSV
├── pyproject.toml                     # Python project config (uv)
├── requirements.txt                   # Pip-compatible dependency list
└── .env                               # Secrets & config (git-ignored)
```

---

## License

Internal tooling — see repository owner for usage terms.
