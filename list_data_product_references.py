#!/usr/bin/env python3
"""
List entities referencing a Microsoft Purview Unified Catalog *Data Product*.

Useful before attempting to DELETE a data product, since the API blocks
deletion when references exist.

Usage:
    # Pick product interactively from a domain
    python list_data_product_references.py

    # Specific product
    python list_data_product_references.py --product-id <uuid>

    # JSON output (machine-readable)
    python list_data_product_references.py --product-id <uuid> --json

Env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (or use `az login`)

API:
    GET /datagovernance/catalog/relationships?entityType=DataProduct&entityId={id}
    GET /datagovernance/catalog/dataProducts/{id}/policies        (best-effort)
    GET /datagovernance/catalog/dataProducts/{id}/accessRequests  (best-effort)
    api-version=2026-03-20-preview
    scope: https://purview.azure.net/.default
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from azure.identity import DefaultAzureCredential, ClientSecretCredential


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def info(msg: str) -> None:
    print(f"[{_stamp()}] [INFO] {msg}")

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


def _get_paged(token: str, path: str, params: dict, *, ok_404: bool = False) -> list[dict]:
    items: list[dict] = []
    url = f"{API_BASE}{path}"
    q = {"api-version": API_VERSION, **params}
    while True:
        resp = requests.get(url, headers=_headers(token), params=q, timeout=60)
        if resp.status_code == 404 and ok_404:
            return items
        if resp.status_code >= 400:
            error(f"HTTP {resp.status_code} GET {url}: {resp.text}")
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return items + data
        items.extend(data.get("value", []))
        nxt = data.get("nextLink") or data.get("@odata.nextLink")
        if not nxt:
            return items
        url, q = nxt, {}


def list_domains(token: str) -> list[dict]:
    return _get_paged(token, "/datagovernance/catalog/businessdomains", {})


def list_products_in_domain(token: str, domain_id: str) -> list[dict]:
    return _get_paged(token, "/datagovernance/catalog/dataProducts", {"domainId": domain_id})


def list_relationships_for_product(token: str, product_id: str) -> list[dict]:
    return _get_paged(
        token,
        "/datagovernance/catalog/relationships",
        {"entityType": "DataProduct", "entityId": product_id},
    )


def list_product_policies(token: str, product_id: str) -> list[dict]:
    return _get_paged(
        token,
        f"/datagovernance/catalog/dataProducts/{product_id}/policies",
        {},
        ok_404=True,
    )


def list_product_access_requests(token: str, product_id: str) -> list[dict]:
    return _get_paged(
        token,
        f"/datagovernance/catalog/dataProducts/{product_id}/accessRequests",
        {},
        ok_404=True,
    )


def pick_domain(domains: list[dict]) -> dict | None:
    if not domains:
        return None
    print("\nAvailable governance domains:")
    for i, d in enumerate(domains, start=1):
        print(f"  [{i}] {d.get('name')}  id={d.get('id')}")
    while True:
        c = input(f"\nSelect domain [1-{len(domains)}] (q to quit): ").strip()
        if c.lower() in {"q", "quit", "exit"}:
            return None
        if c.isdigit() and 1 <= int(c) <= len(domains):
            return domains[int(c) - 1]


def pick_product(products: list[dict]) -> dict | None:
    if not products:
        return None
    print("\nData products in domain:")
    for i, p in enumerate(products, start=1):
        print(f"  [{i}] {p.get('name')}  ({p.get('status')})  id={p.get('id')}")
    while True:
        c = input(f"\nSelect product [1-{len(products)}] (q to quit): ").strip()
        if c.lower() in {"q", "quit", "exit"}:
            return None
        if c.isdigit() and 1 <= int(c) <= len(products):
            return products[int(c) - 1]


def summarize(rels: list[dict], policies: list[dict], requests_: list[dict]) -> None:
    by_type: dict[str, list[dict]] = {}
    for r in rels:
        by_type.setdefault(r.get("relationshipType", "Unknown"), []).append(r)

    total = len(rels) + len(policies) + len(requests_)
    print()
    print(f"=== Data product references ===  (total={total})")

    if not by_type:
        print("Relationships: none")
    else:
        for rtype, items in sorted(by_type.items()):
            print(f"\nRelationships [{rtype}]: {len(items)}")
            for r in items:
                props = r.get("properties") or {}
                # Most common reference fields
                ref = (
                    props.get("assetId")
                    or props.get("termId")
                    or props.get("criticalDataElementId")
                    or props.get("okrId")
                    or props.get("targetId")
                    or "?"
                )
                print(f"  - relationship_id={r.get('id')}  -> {ref}")

    print(f"\nAccess policies: {len(policies)}")
    for p in policies:
        print(f"  - id={p.get('id')}  name={p.get('name')}  type={p.get('type')}")

    print(f"\nAccess requests: {len(requests_)}")
    for a in requests_:
        print(f"  - id={a.get('id')}  status={a.get('status')}  requestor={a.get('requestor')}")

    print()
    if total == 0:
        info("No references found — product should be deletable.")
    else:
        warn(f"{total} reference(s) must be removed before DELETE will succeed.")


def main() -> int:
    parser = argparse.ArgumentParser(description="List entities referencing a Purview data product.")
    parser.add_argument("--product-id", default=None, help="Data product UUID")
    parser.add_argument("--json", action="store_true", help="Emit raw JSON instead of summary")
    args = parser.parse_args()

    try:
        token = get_token()

        product_id = args.product_id
        if not product_id:
            domains = list_domains(token)
            d = pick_domain(domains)
            if not d:
                return 2
            products = list_products_in_domain(token, d.get("id"))
            # Server-side `domain` filter isn't always honored; filter strictly client-side.
            has_domain_field = any("domain" in p for p in products)
            if has_domain_field:
                filtered = [p for p in products if p.get("domain") == d.get("id")]
            else:
                # API didn't populate `domain` at all — fall back to as-returned.
                warn("List response has no `domain` field on items; cannot client-side filter. Showing all.")
                filtered = products
            if not filtered:
                error(f"No data products found in domain '{d.get('name')}'.")
                return 2
            p = pick_product(filtered)
            if not p:
                return 2
            product_id = p.get("id")
            info(f"Selected product '{p.get('name')}' (id={product_id})")

        rels = list_relationships_for_product(token, product_id)
        policies = list_product_policies(token, product_id)
        access_requests = list_product_access_requests(token, product_id)
    except requests.HTTPError:
        return 1

    if args.json:
        print(json.dumps(
            {
                "productId": product_id,
                "relationships": rels,
                "policies": policies,
                "accessRequests": access_requests,
            },
            indent=2,
        ))
    else:
        summarize(rels, policies, access_requests)
    return 0


if __name__ == "__main__":
    sys.exit(main())
