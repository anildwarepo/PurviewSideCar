#!/usr/bin/env python3
"""
Tag (label) a Purview asset by its Fabric FQDN.

Usage examples:
    # Look up asset by FQDN, then apply labels
    python purview_asset_tagging.py \
        "https://app.fabric.microsoft.com/groups/b1a1dad3-61f0-4438-be14-1651717fcaf7/lakehouses/ab88234c-5134-4115-8ff3-e780d45740bd/files/newFolder/book_Robert_Frost.csv" \
        --labels Finance PII

    # Use a known GUID directly instead of looking it up
    python purview_asset_tagging.py \
        --guid <asset-guid> \
        --labels Finance PII

Required env vars (via .env or environment):
    PURVIEW_ACCOUNT_NAME   –  e.g. "myaccount" → myaccount.purview.azure.com
    Optional: AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import requests
from dotenv import load_dotenv
from azure.identity import (
    DefaultAzureCredential,
    ClientSecretCredential,
    get_bearer_token_provider,
)

# -----------------------------
# Logging helpers
# -----------------------------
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

# -----------------------------
# Environment & Auth
# -----------------------------
load_dotenv()

AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")
PURVIEW_ACCOUNT_NAME = os.getenv("PURVIEW_ACCOUNT_NAME")

PURVIEW_SCOPE = "https://purview.azure.net/.default"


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
    # last resort – direct AAD call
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
        "resource": scope.split("/.default")[0] if scope.endswith("/.default") else scope,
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


# -----------------------------
# Purview API helpers
# -----------------------------
SEARCH_API = (
    "https://{acct}.purview.azure.com/datamap/api/search/query?api-version=2023-09-01"
)
LABELS_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}/labels"
)
GET_LABELS_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}/labels"
)


def resolve_guid_by_fqdn(
    purview_account: str, fqdn: str, token: str
) -> Optional[str]:
    """
    Search Purview for an asset whose qualifiedName matches the given FQDN.
    Returns the asset GUID or None.
    """
    url = SEARCH_API.format(acct=purview_account)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    # Strategy 1: keyword search using the URL
    body = {
        "keywords": fqdn,
        "limit": 10,
        "offset": 0,
    }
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
                if guid:
                    return guid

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
            return items[0].get("id") or items[0].get("idProperties", {}).get("guid")

    return None


def get_current_labels(
    purview_account: str, guid: str, token: str
) -> Tuple[bool, List[str]]:
    """Return current labels on the asset."""
    url = GET_LABELS_API.format(acct=purview_account, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        return True, resp.json() if isinstance(resp.json(), list) else []
    return False, []


def set_labels(
    purview_account: str, guid: str, labels: List[str], token: str
) -> Tuple[bool, str]:
    """
    PUT labels on the asset (replaces all existing labels).
    PUT {endpoint}/datamap/api/atlas/v2/entity/guid/{guid}/labels
    """
    url = LABELS_API.format(acct=purview_account, guid=guid)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    resp = requests.put(url, headers=headers, json=labels, timeout=30)
    if resp.status_code in (200, 204):
        return True, "Labels applied successfully"
    return False, f"Failed ({resp.status_code}): {resp.text}"


def add_labels(
    purview_account: str, guid: str, labels: List[str], token: str
) -> Tuple[bool, str]:
    """
    POST labels to *append* to the asset (keeps existing labels).
    POST {endpoint}/datamap/api/atlas/v2/entity/guid/{guid}/labels
    """
    url = LABELS_API.format(acct=purview_account, guid=guid)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    resp = requests.post(url, headers=headers, json=labels, timeout=30)
    if resp.status_code in (200, 204):
        return True, "Labels added successfully"
    return False, f"Failed ({resp.status_code}): {resp.text}"


# -----------------------------
# Main workflow
# -----------------------------
def tag_asset(
    fqdn: Optional[str],
    guid: Optional[str],
    labels: List[str],
    append: bool = False,
) -> None:
    if not PURVIEW_ACCOUNT_NAME:
        raise RuntimeError("PURVIEW_ACCOUNT_NAME environment variable is required.")

    step("Authenticating with Azure…")
    cred, fallback = _build_credential()
    token = _get_token(PURVIEW_SCOPE, cred, fallback)
    info("Authentication successful.")

    # Resolve GUID -------------------------------------------------------
    if guid:
        info(f"Using provided GUID: {guid}")
    elif fqdn:
        step(f"Resolving GUID for FQDN:\n  {fqdn}")
        guid = resolve_guid_by_fqdn(PURVIEW_ACCOUNT_NAME, fqdn, token)
        if not guid:
            raise RuntimeError(
                f"Could not find an asset in Purview with qualifiedName matching:\n  {fqdn}"
            )
        info(f"Resolved GUID: {guid}")
    else:
        raise RuntimeError("Either --fqdn or --guid must be provided.")

    # Show current labels ------------------------------------------------
    ok, current = get_current_labels(PURVIEW_ACCOUNT_NAME, guid, token)
    if ok:
        info(f"Current labels on asset: {current}")
    else:
        warn("Could not retrieve current labels (asset may have none).")

    # Apply labels -------------------------------------------------------
    if append:
        step(f"Appending labels {labels} to asset {guid}…")
        success, msg = add_labels(PURVIEW_ACCOUNT_NAME, guid, labels, token)
    else:
        step(f"Setting labels {labels} on asset {guid} (replaces existing)…")
        success, msg = set_labels(PURVIEW_ACCOUNT_NAME, guid, labels, token)

    if success:
        info(msg)
        # Verify
        ok, updated = get_current_labels(PURVIEW_ACCOUNT_NAME, guid, token)
        if ok:
            info(f"Labels after update: {updated}")
    else:
        error(msg)
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="Apply labels/tags to a Purview asset by its Fabric FQDN or GUID."
    )
    parser.add_argument(
        "fqdn",
        nargs="?",
        default=None,
        help="Fabric FQDN (qualifiedName) of the asset, e.g. https://app.fabric.microsoft.com/groups/.../files/file.csv",
    )
    parser.add_argument(
        "--guid",
        default=None,
        help="Asset GUID in Purview (skips FQDN lookup).",
    )
    parser.add_argument(
        "--labels",
        nargs="+",
        required=True,
        help="One or more labels to apply, e.g. --labels Finance PII",
    )
    parser.add_argument(
        "--append",
        action="store_true",
        help="Append labels instead of replacing existing ones (uses POST instead of PUT).",
    )
    args = parser.parse_args()

    if not args.fqdn and not args.guid:
        parser.error("Provide either the FQDN positional argument or --guid.")

    try:
        tag_asset(
            fqdn=args.fqdn,
            guid=args.guid,
            labels=args.labels,
            append=args.append,
        )
    except Exception as e:
        error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
