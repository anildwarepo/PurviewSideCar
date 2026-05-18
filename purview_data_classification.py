#!/usr/bin/env python3
"""
Apply a data classification to a Purview asset using the REST API.

Workflow:
  1. Authenticate to Microsoft Purview
  2. Resolve the asset GUID via its qualifiedName (FQDN)
  3. Apply the chosen classification (default: MICROSOFT.PERSONAL.EMAIL)

Usage:
    # Apply email classification to the ADLS Gen2 PDF asset
    python purview_data_classification.py

    # Apply a custom classification
    python purview_data_classification.py --classification "MICROSOFT.PERSONAL.IPADDRESS"

    # Use a known GUID directly
    python purview_data_classification.py --guid <asset-guid>

    # Dry-run (resolve GUID and show what would be applied)
    python purview_data_classification.py --dry-run

Required env vars (via .env or environment):
    PURVIEW_ACCOUNT_NAME   – e.g. "myaccount" → myaccount.purview.azure.com
    Optional: AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv
from azure.identity import (
    DefaultAzureCredential,
    ClientSecretCredential,
    get_bearer_token_provider,
)

# ──────────────────────────────────────────────
# Logging helpers
# ──────────────────────────────────────────────
def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def info(msg: str) -> None:
    print(f"[{_stamp()}] [INFO]  {msg}")

def step(msg: str) -> None:
    print(f"[{_stamp()}] [STEP]  {msg}")

def warn(msg: str) -> None:
    print(f"[{_stamp()}] [WARN]  {msg}")

def error(msg: str) -> None:
    print(f"[{_stamp()}] [ERROR] {msg}")

# ──────────────────────────────────────────────
# Environment & Auth
# ──────────────────────────────────────────────
load_dotenv()

AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")
PURVIEW_ACCOUNT_NAME = os.getenv("PURVIEW_ACCOUNT_NAME")

PURVIEW_SCOPE = "https://purview.azure.net/.default"

# ──────────────────────────────────────────────
# Target asset and classification
# ──────────────────────────────────────────────
DEFAULT_FQDN = (
    "https://anildwafabricadlsgen2.dfs.core.windows.net/"
    "cohesityaidatalake/"
    "Industry - Customer Support  - Transcript 1.pdf"
)

# Built-in Purview classification for Email addresses
DEFAULT_CLASSIFICATION = "MICROSOFT.PERSONAL.EMAIL"

# ──────────────────────────────────────────────
# API endpoints
# ──────────────────────────────────────────────
SEARCH_API = (
    "https://{acct}.purview.azure.com/datamap/api/search/query"
    "?api-version=2023-09-01"
)
ENTITY_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}"
)
ENTITY_BULK_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity"
    "?api-version=2023-09-01"
)
CLASSIFICATIONS_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}"
    "/classifications?api-version=2023-09-01"
)
SINGLE_CLASSIFICATION_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}"
    "/classification/{classificationName}?api-version=2023-09-01"
)


# ──────────────────────────────────────────────
# Auth helpers
# ──────────────────────────────────────────────
def _build_credential():
    """
    Prefer DefaultAzureCredential (supports az login, managed identity, env, etc).
    Fallback to ClientSecretCredential if env vars are present.
    """
    return (
        DefaultAzureCredential(exclude_shared_token_cache_credential=True),
        ClientSecretCredential(
            tenant_id=AZURE_TENANT_ID,
            client_id=AZURE_CLIENT_ID,
            client_secret=AZURE_CLIENT_SECRET,
        )
        if AZURE_TENANT_ID and AZURE_CLIENT_ID and AZURE_CLIENT_SECRET
        else None,
    )


def _get_token(scope: str, primary, fallback) -> str:
    try:
        provider = get_bearer_token_provider(primary, scope)
        return provider()
    except Exception:
        if fallback:
            try:
                provider = get_bearer_token_provider(fallback, scope)
                return provider()
            except Exception:
                pass
    if AZURE_TENANT_ID and AZURE_CLIENT_ID and AZURE_CLIENT_SECRET:
        return _client_credentials_token(
            AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET, scope
        )
    raise RuntimeError("Unable to acquire access token for scope: " + scope)


def _client_credentials_token(
    tenant_id: str, client_id: str, client_secret: str, scope: str
) -> str:
    url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/token"
    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "scope": scope,
        "grant_type": "client_credentials",
        "resource": (
            scope.split("/.default")[0] if scope.endswith("/.default") else scope
        ),
    }
    resp = requests.post(
        url,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    resp.raise_for_status()
    tok = resp.json().get("access_token")
    if not tok:
        raise RuntimeError("Token response missing access_token")
    return tok


# ──────────────────────────────────────────────
# Purview search — resolve GUID by qualifiedName
# ──────────────────────────────────────────────
def resolve_guid_by_fqdn(acct: str, fqdn: str, token: str) -> Optional[Dict]:
    """
    Search Purview for an asset whose qualifiedName matches the given FQDN.
    Returns a dict with 'guid', 'qualifiedName', 'typeName' or None.
    """
    url = SEARCH_API.format(acct=acct)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    # Strategy 1: keyword search using the URL
    body = {"keywords": fqdn, "limit": 10, "offset": 0}
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    if resp.status_code == 200:
        for item in resp.json().get("value", []):
            qn = (
                item.get("qualifiedName")
                or item.get("idProperties", {}).get("qualifiedName")
                or ""
            )
            if qn == fqdn or fqdn in qn:
                guid = item.get("id") or item.get("idProperties", {}).get("guid")
                entity_type = item.get("entityType") or item.get("objectType") or ""
                if guid:
                    return {
                        "guid": guid,
                        "qualifiedName": qn,
                        "typeName": entity_type,
                    }

    # Strategy 2: filter by qualifiedName exact match
    body = {
        "keywords": None,
        "limit": 1,
        "offset": 0,
        "filter": {
            "and": [
                {
                    "attributeName": "qualifiedName",
                    "operator": "eq",
                    "attributeValue": fqdn,
                }
            ]
        },
    }
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    if resp.status_code == 200:
        items = resp.json().get("value", [])
        if items:
            item = items[0]
            guid = item.get("id") or item.get("idProperties", {}).get("guid")
            qn = (
                item.get("qualifiedName")
                or item.get("idProperties", {}).get("qualifiedName")
                or ""
            )
            entity_type = item.get("entityType") or item.get("objectType") or ""
            return {"guid": guid, "qualifiedName": qn, "typeName": entity_type}

    # Strategy 3: search by filename only (ADLS paths can be tricky)
    filename = fqdn.rstrip("/").rsplit("/", 1)[-1]
    body = {"keywords": filename, "limit": 10, "offset": 0}
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    if resp.status_code == 200:
        for item in resp.json().get("value", []):
            qn = (
                item.get("qualifiedName")
                or item.get("idProperties", {}).get("qualifiedName")
                or ""
            )
            if fqdn in qn or qn == fqdn:
                guid = item.get("id") or item.get("idProperties", {}).get("guid")
                entity_type = item.get("entityType") or item.get("objectType") or ""
                if guid:
                    return {
                        "guid": guid,
                        "qualifiedName": qn,
                        "typeName": entity_type,
                    }

    return None


# ──────────────────────────────────────────────
# Get entity details
# ──────────────────────────────────────────────
def get_entity_details(acct: str, guid: str, token: str) -> Optional[Dict]:
    """Fetch full entity details from Purview."""
    url = ENTITY_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        data = resp.json()
        return data.get("entity", data)
    return None


# ──────────────────────────────────────────────
# Get existing classifications on the asset
# ──────────────────────────────────────────────
def get_classifications(acct: str, guid: str, token: str) -> List[Dict]:
    """Return the list of classifications currently on the asset."""
    url = CLASSIFICATIONS_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        data = resp.json()
        return data.get("list", data.get("classifications", []))
    return []


# ──────────────────────────────────────────────
# Apply classification
# ──────────────────────────────────────────────
def apply_classification(
    acct: str,
    guid: str,
    classification_name: str,
    token: str,
) -> Tuple[bool, str]:
    """
    Apply a classification to the asset.

    Uses POST /entity/guid/{guid}/classifications to add the classification.
    If the classification already exists, tries PUT to update it.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    classification_payload = [
        {
            "typeName": classification_name,
        }
    ]

    # --- Approach 1: POST /entity/guid/{guid}/classifications ---
    url = CLASSIFICATIONS_API.format(acct=acct, guid=guid)
    info(f"  Trying: POST /entity/guid/{guid}/classifications")
    resp = requests.post(url, headers=headers, json=classification_payload, timeout=30)

    if resp.status_code in (200, 204):
        return True, f"Classification '{classification_name}' applied successfully (POST)"

    # 409 Conflict = classification already exists
    if resp.status_code == 409:
        info(f"  Classification already exists, trying PUT to update…")
        put_url = SINGLE_CLASSIFICATION_API.format(
            acct=acct, guid=guid, classificationName=classification_name
        )
        put_payload = {"typeName": classification_name}
        resp2 = requests.put(put_url, headers=headers, json=put_payload, timeout=30)
        if resp2.status_code in (200, 204):
            return True, f"Classification '{classification_name}' already present (confirmed)"
        return False, (
            f"Classification exists but PUT failed ({resp2.status_code}): {resp2.text}"
        )

    info(f"  POST returned {resp.status_code}: {resp.text[:300]}")

    # --- Approach 2: Entity create/update with classifications ---
    info(f"  Trying: POST /entity (with classifications array)")
    entity_details = get_entity_details(acct, guid, token)
    if not entity_details:
        return False, f"Could not fetch entity details for GUID {guid}"

    qualified_name = entity_details.get("attributes", {}).get("qualifiedName", "")
    actual_type = entity_details.get("typeName", "")

    entity_url = ENTITY_BULK_API.format(acct=acct)
    entity_payload = {
        "entity": {
            "guid": guid,
            "typeName": actual_type,
            "attributes": {
                "qualifiedName": qualified_name,
            },
            "classifications": [
                {"typeName": classification_name}
            ],
        }
    }
    resp2 = requests.post(entity_url, headers=headers, json=entity_payload, timeout=30)
    if resp2.status_code in (200, 201, 204):
        return True, (
            f"Classification '{classification_name}' applied via entity update"
        )
    info(f"  Entity update returned {resp2.status_code}: {resp2.text[:300]}")

    return False, (
        f"All approaches failed. "
        f"POST classifications ({resp.status_code}): {resp.text[:200]}  |  "
        f"Entity update ({resp2.status_code}): {resp2.text[:200]}"
    )


# ──────────────────────────────────────────────
# Main workflow
# ──────────────────────────────────────────────
def classify_asset(
    fqdn: Optional[str],
    guid: Optional[str],
    classification: str,
    dry_run: bool = False,
) -> None:
    if not PURVIEW_ACCOUNT_NAME:
        raise RuntimeError("PURVIEW_ACCOUNT_NAME environment variable is required.")

    acct = PURVIEW_ACCOUNT_NAME

    # ── Authenticate ──
    step("Authenticating with Azure…")
    cred, fallback = _build_credential()
    token = _get_token(PURVIEW_SCOPE, cred, fallback)
    info("Authentication successful.")

    # ── Resolve GUID ──
    entity_type = ""
    qualified_name = ""

    if guid:
        info(f"Using provided GUID: {guid}")
    elif fqdn:
        step(f"Resolving asset GUID for FQDN:\n  {fqdn}")
        result = resolve_guid_by_fqdn(acct, fqdn, token)
        if not result:
            raise RuntimeError(
                f"Could not find an asset in Purview with qualifiedName matching:\n  {fqdn}"
            )
        guid = result["guid"]
        entity_type = result.get("typeName", "")
        qualified_name = result.get("qualifiedName", "")
        info(f"Resolved GUID: {guid}")
        info(f"  qualifiedName: {qualified_name}")
        info(f"  typeName:      {entity_type}")
    else:
        raise RuntimeError("Either --fqdn or --guid must be provided.")

    # ── Fetch entity details ──
    step(f"Fetching entity details for GUID {guid}…")
    entity = get_entity_details(acct, guid, token)
    if entity:
        actual_type = entity.get("typeName", entity_type)
        actual_qn = entity.get("attributes", {}).get("qualifiedName", qualified_name)
        info(f"  Entity type:       {actual_type}")
        info(f"  Qualified name:    {actual_qn}")
        info(f"  Display name:      {entity.get('attributes', {}).get('name', 'N/A')}")
    else:
        warn("Could not fetch entity details.")

    # ── Show existing classifications ──
    step("Checking existing classifications…")
    existing = get_classifications(acct, guid, token)
    classification_already_applied = False
    if existing:
        names = [c.get("typeName", "unknown") for c in existing]
        info(f"  Current classifications: {names}")
        if classification in names:
            info(
                f"  Classification '{classification}' is already applied to this asset."
            )
            classification_already_applied = True
    else:
        info("  No existing classifications found.")

    # ── Dry-run check ──
    if dry_run:
        info(f"[DRY RUN] Would apply classification '{classification}' to GUID {guid}")
        return

    # ── Apply classification ──
    if classification_already_applied:
        info(f"Classification '{classification}' already present — skipping.")
    else:
        step(f"Applying classification '{classification}' to asset {guid}…")
        success, msg = apply_classification(acct, guid, classification, token)

        if success:
            info(f"✓ {msg}")

            # Verify
            step("Verifying classification was applied…")
            updated = get_classifications(acct, guid, token)
            if updated:
                names = [c.get("typeName", "unknown") for c in updated]
                info(f"  Classifications after update: {names}")
                if classification in names:
                    info("  ✓ Verification passed.")
                else:
                    warn(
                        f"  Classification '{classification}' not yet visible "
                        "(may need a few seconds to propagate)."
                    )
            else:
                warn("  Could not verify (classifications endpoint returned empty).")
        else:
            error(f"✗ {msg}")
            sys.exit(1)


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Apply a data classification to a Purview asset via REST API."
    )
    parser.add_argument(
        "fqdn",
        nargs="?",
        default=DEFAULT_FQDN,
        help=(
            "Fully-qualified domain name (qualifiedName) of the asset. "
            f"Defaults to: {DEFAULT_FQDN}"
        ),
    )
    parser.add_argument(
        "--guid",
        default=None,
        help="Asset GUID in Purview (skips FQDN lookup).",
    )
    parser.add_argument(
        "--classification",
        default=DEFAULT_CLASSIFICATION,
        help=(
            "Classification typeName to apply. "
            f"Defaults to '{DEFAULT_CLASSIFICATION}'. "
            "Common built-in classifications:\n"
            "  MICROSOFT.PERSONAL.EMAIL\n"
            "  MICROSOFT.PERSONAL.IPADDRESS\n"
            "  MICROSOFT.PERSONAL.PHONE.US\n"
            "  MICROSOFT.PERSONAL.NAME\n"
            "  MICROSOFT.FINANCIAL.CREDIT_CARD_NUMBER\n"
            "  MICROSOFT.GOVERNMENT.US.SOCIAL_SECURITY_NUMBER"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve GUID and show what would be applied, but don't write.",
    )
    args = parser.parse_args()

    if not args.fqdn and not args.guid:
        parser.error("Provide either the FQDN positional argument or --guid.")

    try:
        classify_asset(
            fqdn=args.fqdn,
            guid=args.guid,
            classification=args.classification,
            dry_run=args.dry_run,
        )
    except Exception as e:
        error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
