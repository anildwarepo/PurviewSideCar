#!/usr/bin/env python3
"""
Unlink (DELETE) all relationships from a Microsoft Purview Unified Catalog
*Data Product* so it can subsequently be deleted.

Does NOT delete the data product itself. Does NOT touch access policies or
access requests (handle those in the portal).

Usage:
    # Dry run first
    python unlink_data_product.py --product-id <uuid> --dry-run

    # Actually unlink
    python unlink_data_product.py --product-id <uuid> --yes

    # Limit to a specific relationship type
    python unlink_data_product.py --product-id <uuid> --type Asset --yes

Env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (or use `az login`)

API:
    GET    /datagovernance/catalog/relationships?entityType=DataProduct&entityId={id}
    DELETE /datagovernance/catalog/relationships/{relationshipId}
    api-version=2026-03-20-preview
    scope: https://purview.azure.net/.default
"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from azure.identity import DefaultAzureCredential, ClientSecretCredential


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def info(msg: str) -> None:
    print(f"[{_stamp()}] [INFO] {msg}")

def step(msg: str) -> None:
    print(f"[{_stamp()}] [STEP] {msg}")

def warn(msg: str) -> None:
    print(f"[{_stamp()}] [WARN] {msg}")

def error(msg: str) -> None:
    print(f"[{_stamp()}] [ERROR] {msg}")


load_dotenv()

AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")

PURVIEW_SCOPE = "https://purview.azure.net/.default"
API_BASE = "https://api.purview-service.microsoft.com"
API_VERSION = "2026-03-20-preview"

DELETE_DELAY_SECONDS = 0.15  # ~6.6 req/s


def get_token() -> str:
    if AZURE_TENANT_ID and AZURE_CLIENT_ID and AZURE_CLIENT_SECRET:
        cred = ClientSecretCredential(
            tenant_id=AZURE_TENANT_ID,
            client_id=AZURE_CLIENT_ID,
            client_secret=AZURE_CLIENT_SECRET,
        )
    else:
        cred = DefaultAzureCredential(exclude_shared_token_cache_credential=True)
    return cred.get_token(PURVIEW_SCOPE).token


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def list_relationships_for_product(token: str, product_id: str) -> list[dict]:
    items: list[dict] = []
    url = f"{API_BASE}/datagovernance/catalog/relationships"
    q = {
        "api-version": API_VERSION,
        "entityType": "DataProduct",
        "entityId": product_id,
    }
    while True:
        resp = requests.get(url, headers=_headers(token), params=q, timeout=60)
        if resp.status_code >= 400:
            error(f"HTTP {resp.status_code} listing relationships: {resp.text}")
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return items + data
        items.extend(data.get("value", []))
        nxt = data.get("nextLink") or data.get("@odata.nextLink")
        if not nxt:
            return items
        url, q = nxt, {}


def delete_relationship(token: str, relationship_id: str) -> None:
    url = f"{API_BASE}/datagovernance/catalog/relationships/{relationship_id}"
    resp = requests.delete(
        url,
        headers=_headers(token),
        params={"api-version": API_VERSION},
        timeout=60,
    )
    if resp.status_code == 429:
        retry = int(resp.headers.get("Retry-After", "5"))
        warn(f"429 throttled deleting {relationship_id}; sleeping {retry}s and retrying")
        time.sleep(retry)
        resp = requests.delete(
            url,
            headers=_headers(token),
            params={"api-version": API_VERSION},
            timeout=60,
        )
    if resp.status_code not in (200, 202, 204):
        error(f"HTTP {resp.status_code} deleting {relationship_id}: {resp.text}")
        resp.raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(description="Unlink all relationships from a Purview data product.")
    parser.add_argument("--product-id", required=True, help="Data product UUID")
    parser.add_argument("--type", dest="filter_type", default=None,
                        help="Only unlink this relationshipType (e.g. Asset, Term, CriticalDataElement)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be deleted; no DELETEs")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    args = parser.parse_args()

    try:
        token = get_token()
        rels = list_relationships_for_product(token, args.product_id)
    except requests.HTTPError:
        return 1

    if args.filter_type:
        rels = [r for r in rels if r.get("relationshipType") == args.filter_type]

    if not rels:
        info("No matching relationships to unlink.")
        return 0

    by_type: dict[str, int] = {}
    for r in rels:
        by_type[r.get("relationshipType", "Unknown")] = by_type.get(r.get("relationshipType", "Unknown"), 0) + 1

    info(f"Found {len(rels)} relationship(s) to unlink:")
    for t, n in sorted(by_type.items()):
        print(f"  - {t}: {n}")

    if args.dry_run:
        for r in rels:
            props = r.get("properties") or {}
            ref = (props.get("assetId") or props.get("termId") or props.get("criticalDataElementId")
                   or props.get("okrId") or props.get("targetId") or "?")
            print(f"  WOULD DELETE relationship_id={r.get('id')}  type={r.get('relationshipType')}  -> {ref}")
        info("Dry run; no changes made.")
        return 0

    if not args.yes:
        try:
            confirm = input(f"Proceed with unlinking {len(rels)} relationship(s)? [y/N]: ").strip().lower()
        except EOFError:
            confirm = ""
        if confirm not in {"y", "yes"}:
            warn("Aborted by user.")
            return 0

    deleted, failed = 0, 0
    for i, r in enumerate(rels, start=1):
        rid = r.get("id")
        rtype = r.get("relationshipType")
        step(f"[{i}/{len(rels)}] DELETE {rtype} relationship {rid}")
        try:
            delete_relationship(token, rid)
            deleted += 1
            info("  OK")
        except requests.HTTPError:
            failed += 1
        except Exception as exc:
            failed += 1
            error(f"  Unexpected error: {exc}")
        time.sleep(DELETE_DELAY_SECONDS)

    info(f"Done. Deleted={deleted}, Failed={failed}, Total={len(rels)}")
    if failed == 0 and deleted == len(rels):
        info("All relationships removed; the data product should now be deletable.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
