#!/usr/bin/env python3
"""
Create a Microsoft Purview Unified Catalog *Data Product* under a
governance domain.

Usage:
    # Interactive (prompts for domain), uses defaults from .env
    python create_data_product.py --name "Customer 360"

    # Fully scripted
    python create_data_product.py \
        --name "Customer 360" \
        --description "Unified customer view" \
        --type Dataset \
        --domain-id <uuid> \
        --status Draft \
        --owner-object-id <aad-object-id>

Env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (or use `az login`)
    DOMAIN_ID                – default governance domain UUID
    DATA_PRODUCT_NAME        – default name
    DATA_PRODUCT_DESCRIPTION – default description
    DATA_PRODUCT_TYPE        – default product type (e.g. Dataset)
    DATA_PRODUCT_STATUS      – Draft | Published
    DATA_PRODUCT_OWNER_ID    – Entra ID object ID of an owner

API:
    POST https://api.purview-service.microsoft.com/datagovernance/catalog/dataProducts
    api-version=2026-03-20-preview
    scope: https://purview.azure.net/.default
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from azure.identity import DefaultAzureCredential, ClientSecretCredential


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def info(msg: str) -> None:
    print(f"[{_stamp()}] [INFO] {msg}")

def error(msg: str) -> None:
    print(f"[{_stamp()}] [ERROR] {msg}")


load_dotenv()

AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")

PURVIEW_SCOPE = "https://purview.azure.net/.default"
API_BASE = "https://api.purview-service.microsoft.com"
API_VERSION = "2026-03-20-preview"
PURVIEW_ACCOUNT_NAME = os.getenv("PURVIEW_ACCOUNT_NAME")
ATLAS_BASE = (
    f"https://{PURVIEW_ACCOUNT_NAME}.purview.azure.com" if PURVIEW_ACCOUNT_NAME else None
)

# Common UC data-product types (validated server-side; this is just a guard rail).
VALID_TYPES = {
    "Dataset",
    "MasterDataAndReference",
    "ReferenceData",
    "OperationalReporting",
    "AdvancedAnalytical",
    "SelfServiceAnalytical",
    "Discovery",
    "Other",
}
VALID_STATUS = {"Draft", "Published", "Expired"}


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


def _strip_quotes(s: str) -> str:
    s = (s or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in {'"', "'"}:
        return s[1:-1].strip()
    return s


def resolve_default_owner_object_id() -> str | None:
    """Best-effort: ask `az` for the signed-in user/SP object id."""
    az = shutil.which("az")
    if not az:
        return None
    try:
        out = subprocess.run(
            [az, "ad", "signed-in-user", "show", "--query", "id", "-o", "tsv"],
            capture_output=True, text=True, timeout=20, check=False,
        )
        oid = out.stdout.strip()
        if oid:
            return oid
    except Exception:
        pass
    # Fallback: service principal object id from the configured client id.
    if AZURE_CLIENT_ID:
        try:
            out = subprocess.run(
                [az, "ad", "sp", "show", "--id", AZURE_CLIENT_ID, "--query", "id", "-o", "tsv"],
                capture_output=True, text=True, timeout=20, check=False,
            )
            oid = out.stdout.strip()
            if oid:
                return oid
        except Exception:
            pass
    return None


def list_domains(token: str) -> list[dict]:
    url = f"{API_BASE}/datagovernance/catalog/businessdomains"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    items: list[dict] = []
    params = {"api-version": API_VERSION}
    while True:
        resp = requests.get(url, headers=headers, params=params, timeout=60)
        if resp.status_code >= 400:
            error(f"HTTP {resp.status_code} listing domains: {resp.text}")
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return items + data
        items.extend(data.get("value", []))
        nxt = data.get("nextLink") or data.get("@odata.nextLink")
        if not nxt:
            return items
        url, params = nxt, {}


def pick_domain_interactive(domains: list[dict], name_filter: str | None) -> str | None:
    if name_filter:
        nf = name_filter.lower()
        matches = [d for d in domains if nf in (d.get("name") or "").lower()]
        if len(matches) == 1:
            d = matches[0]
            info(f"Matched domain '{d.get('name')}' (id={d.get('id')})")
            return d.get("id")
        domains = matches or domains
    if not domains:
        return None
    print()
    print("Available governance domains:")
    for i, d in enumerate(domains, start=1):
        print(f"  [{i}] {d.get('name')}  ({d.get('type')}, {d.get('status')})  id={d.get('id')}")
    print()
    while True:
        choice = input(f"Select domain [1-{len(domains)}] (or q to quit): ").strip()
        if choice.lower() in {"q", "quit", "exit"}:
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(domains):
            d = domains[int(choice) - 1]
            info(f"Selected '{d.get('name')}' (id={d.get('id')})")
            return d.get("id")
        print("  Invalid selection.")


def create_data_product(
    token: str,
    name: str,
    description: str,
    domain_id: str,
    product_type: str,
    status: str,
    owner_object_id: str | None,
    business_use: str | None,
    update_frequency: str | None,
    endorsed: bool,
) -> dict:
    url = f"{API_BASE}/datagovernance/catalog/dataProducts"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    body: dict = {
        "name": name,
        "description": description,
        "domain": domain_id,
        "type": product_type,
        "status": status,
        "endorsed": endorsed,
    }
    if business_use:
        body["businessUse"] = business_use
    if update_frequency:
        body["updateFrequency"] = update_frequency
    # API requires contacts.owner — always include it (empty list if no id).
    body["contacts"] = {
        "owner": [{"id": owner_object_id, "description": "Owner"}] if owner_object_id else []
    }

    info(f"POST {url}")
    info(f"Payload: {json.dumps(body)}")
    resp = requests.post(
        url,
        headers=headers,
        params={"api-version": API_VERSION},
        json=body,
        timeout=60,
    )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code}: {resp.text}")
        resp.raise_for_status()
    return resp.json()


def resolve_asset_guid_by_fqdn(token: str, fqdn: str) -> str | None:
    """Look up an Atlas asset GUID from a qualifiedName via /catalog/api/search/query."""
    if not ATLAS_BASE:
        error("PURVIEW_ACCOUNT_NAME not set; cannot resolve asset FQDN.")
        return None
    url = f"{ATLAS_BASE}/catalog/api/search/query"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    body = {
        "keywords": fqdn,
        "limit": 5,
        "filter": {"attributeName": "qualifiedName", "operator": "eq", "attributeValue": fqdn},
    }
    resp = requests.post(
        url,
        headers=headers,
        params={"api-version": "2023-09-01"},
        json=body,
        timeout=60,
    )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} resolving '{fqdn}': {resp.text}")
        return None
    for item in resp.json().get("value", []):
        if item.get("qualifiedName") == fqdn:
            return item.get("id")
    # fall back to first hit if no exact match
    hits = resp.json().get("value", [])
    return hits[0].get("id") if hits else None


def link_asset_to_data_product(
    token: str, data_product_id: str, asset_guid: str
) -> dict:
    """Create a DataProduct → DataAsset relationship in Unified Catalog."""
    url = f"{API_BASE}/datagovernance/catalog/relationships"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    body = {
        "entityType": "DataProduct",
        "entityId": data_product_id,
        "relationshipType": "Asset",
        "properties": {
            "assetId": asset_guid,
        },
    }
    info(f"POST {url}  (link asset {asset_guid})")
    resp = requests.post(
        url,
        headers=headers,
        params={"api-version": API_VERSION},
        json=body,
        timeout=60,
    )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} linking asset {asset_guid}: {resp.text}")
        resp.raise_for_status()
    return resp.json() if resp.text else {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a Purview Unified Catalog data product.")
    parser.add_argument("--name", default=os.getenv("DATA_PRODUCT_NAME"), help="Data product name (env: DATA_PRODUCT_NAME)")
    parser.add_argument("--description", default=os.getenv("DATA_PRODUCT_DESCRIPTION", ""), help="Description (env: DATA_PRODUCT_DESCRIPTION)")
    parser.add_argument(
        "--type",
        dest="product_type",
        default=os.getenv("DATA_PRODUCT_TYPE", "Dataset"),
        help=f"Data product type. Common: {sorted(VALID_TYPES)} (env: DATA_PRODUCT_TYPE)",
    )
    parser.add_argument(
        "--status",
        default=os.getenv("DATA_PRODUCT_STATUS", "Draft"),
        choices=sorted(VALID_STATUS),
        help="Initial status (env: DATA_PRODUCT_STATUS)",
    )
    parser.add_argument("--domain-id", default=os.getenv("DOMAIN_ID"), help="Target governance domain UUID (env: DOMAIN_ID)")
    parser.add_argument("--domain-name", default=None, help="Pick domain by name substring (case-insensitive)")
    parser.add_argument("--owner-object-id", default=os.getenv("DATA_PRODUCT_OWNER_ID"), help="Entra object ID of an owner contact")
    parser.add_argument("--business-use", default=None, help="Business use statement")
    parser.add_argument("--update-frequency", default=None, help="e.g. Daily, Weekly, Monthly")
    parser.add_argument("--endorsed", action="store_true", help="Mark product as endorsed")
    parser.add_argument(
        "--asset",
        action="append",
        default=[],
        help="Asset qualifiedName/FQDN to link (repeatable). Resolved via Atlas search.",
    )
    parser.add_argument(
        "--assets-file",
        default=None,
        help="Path to a text file with one asset FQDN per line (# comments allowed)",
    )
    args = parser.parse_args()

    if not args.name:
        try:
            args.name = _strip_quotes(input("Data product name: "))
        except EOFError:
            args.name = ""
    if not args.name:
        error("Data product name is required. Pass --name or set DATA_PRODUCT_NAME in .env")
        return 2
    if not args.description:
        try:
            args.description = _strip_quotes(input("Description (optional): "))
        except EOFError:
            args.description = ""
    if args.product_type not in VALID_TYPES:
        info(f"Note: '{args.product_type}' is not in known types {sorted(VALID_TYPES)} — sending as-is.")

    # Resolve an owner object id if not supplied; the API requires contacts.owner.
    if not args.owner_object_id:
        args.owner_object_id = resolve_default_owner_object_id()
        if args.owner_object_id:
            info(f"Using default owner object id: {args.owner_object_id}")
        else:
            error(
                "Could not resolve a default owner. Pass --owner-object-id <aad-object-id> "
                "or set DATA_PRODUCT_OWNER_ID in .env (the API requires contacts.owner)."
            )
            return 2

    try:
        token = get_token()

        if not args.domain_id:
            info("No --domain-id provided; listing governance domains...")
            domains = list_domains(token)
            args.domain_id = pick_domain_interactive(domains, args.domain_name)
            if not args.domain_id:
                error("No domain selected; aborting.")
                return 2

        result = create_data_product(
            token=token,
            name=args.name,
            description=args.description,
            domain_id=args.domain_id,
            product_type=args.product_type,
            status=args.status,
            owner_object_id=args.owner_object_id,
            business_use=args.business_use,
            update_frequency=args.update_frequency,
            endorsed=args.endorsed,
        )
    except requests.HTTPError:
        return 1
    except Exception as exc:
        error(f"Unexpected error: {exc}")
        return 1

    info("Created data product:")
    print(json.dumps(result, indent=2))

    # Collect asset FQDNs from CLI + file
    asset_fqdns: list[str] = list(args.asset)
    if args.assets_file:
        try:
            with open(args.assets_file, encoding="utf-8") as f:
                asset_fqdns.extend(
                    line.strip() for line in f if line.strip() and not line.startswith("#")
                )
        except OSError as exc:
            error(f"Could not read --assets-file: {exc}")
            return 1

    if not asset_fqdns:
        return 0

    dp_id = result.get("id")
    if not dp_id:
        error("Created product has no id; cannot link assets.")
        return 1

    info(f"Linking {len(asset_fqdns)} asset(s) to data product {dp_id}")
    linked, failed = 0, 0
    for fqdn in asset_fqdns:
        guid = resolve_asset_guid_by_fqdn(token, fqdn)
        if not guid:
            error(f"  Could not resolve asset FQDN '{fqdn}'")
            failed += 1
            continue
        try:
            link_asset_to_data_product(token, dp_id, guid)
            info(f"  Linked '{fqdn}' -> {guid}")
            linked += 1
        except requests.HTTPError:
            failed += 1

    info(f"Asset linking done. Linked={linked}, Failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
