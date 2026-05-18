#!/usr/bin/env python3
"""
Move one or more Microsoft Purview Unified Catalog *Data Products*
from one governance domain to another.

The Update operation is a full-replace PUT — we GET the product first,
mutate the `domain` field, then PUT the whole payload back.

Usage:
    # Interactive: pick source + target domain, move everything
    python move_data_product.py

    # Specific products by id
    python move_data_product.py \
        --target-domain-id <uuid> \
        --product-id <uuid> --product-id <uuid>

    # Move all products from one domain to another (dry run first!)
    python move_data_product.py \
        --source-domain-id <uuid> --target-domain-id <uuid> --dry-run

    # Then for real
    python move_data_product.py \
        --source-domain-id <uuid> --target-domain-id <uuid>

Env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (or use `az login`)

API:
    GET  /datagovernance/catalog/dataProducts?domain={id}
    GET  /datagovernance/catalog/dataProducts/{id}
    PUT  /datagovernance/catalog/dataProducts/{id}
    api-version=2026-03-20-preview
    scope: https://purview.azure.net/.default

Rate limit: 150 PUTs / 20s window — script throttles to stay under it.
"""
import argparse
import json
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

# Stay safely under documented 150 PUTs / 20s.
PUT_DELAY_SECONDS = 0.15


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
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _get_paged(token: str, path: str, params: dict) -> list[dict]:
    items: list[dict] = []
    url = f"{API_BASE}{path}"
    q = {"api-version": API_VERSION, **params}
    while True:
        resp = requests.get(url, headers=_headers(token), params=q, timeout=60)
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


def get_product(token: str, product_id: str) -> dict:
    url = f"{API_BASE}/datagovernance/catalog/dataProducts/{product_id}"
    resp = requests.get(url, headers=_headers(token), params={"api-version": API_VERSION}, timeout=60)
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} GET {url}: {resp.text}")
        resp.raise_for_status()
    return resp.json()


def put_product(token: str, product_id: str, payload: dict) -> dict:
    url = f"{API_BASE}/datagovernance/catalog/dataProducts/{product_id}"
    resp = requests.put(
        url,
        headers=_headers(token),
        params={"api-version": API_VERSION},
        json=payload,
        timeout=60,
    )
    if resp.status_code == 429:
        retry = int(resp.headers.get("Retry-After", "5"))
        warn(f"429 throttled; sleeping {retry}s and retrying once")
        time.sleep(retry)
        resp = requests.put(
            url,
            headers=_headers(token),
            params={"api-version": API_VERSION},
            json=payload,
            timeout=60,
        )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} PUT {url}: {resp.text}")
        resp.raise_for_status()
    return resp.json() if resp.text else {}


def pick_domain(domains: list[dict], name_filter: str | None, prompt_label: str) -> dict | None:
    if name_filter:
        nf = name_filter.lower()
        matches = [d for d in domains if nf in (d.get("name") or "").lower()]
        if len(matches) == 1:
            return matches[0]
        domains = matches or domains
    if not domains:
        return None
    print()
    print(f"Available governance domains ({prompt_label}):")
    for i, d in enumerate(domains, start=1):
        print(f"  [{i}] {d.get('name')}  ({d.get('type')}, {d.get('status')})  id={d.get('id')}")
    print()
    while True:
        choice = input(f"Select {prompt_label} domain [1-{len(domains)}] (or q to quit): ").strip()
        if choice.lower() in {"q", "quit", "exit"}:
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(domains):
            return domains[int(choice) - 1]
        print("  Invalid selection.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Move Purview data products between governance domains.")
    parser.add_argument("--source-domain-id", default=None, help="Source domain UUID (move all products in it unless --product-id given)")
    parser.add_argument("--source-domain-name", default=None, help="Pick source domain by name substring")
    parser.add_argument("--target-domain-id", default=None, help="Target domain UUID")
    parser.add_argument("--target-domain-name", default=None, help="Pick target domain by name substring")
    parser.add_argument("--product-id", action="append", default=[], help="Specific product UUID to move (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be moved; no PUTs")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    args = parser.parse_args()

    try:
        token = get_token()
        domains = list_domains(token)
    except requests.HTTPError:
        return 1

    if not domains:
        error("No governance domains found.")
        return 1

    # Resolve target domain
    target = None
    if args.target_domain_id:
        target = next((d for d in domains if d.get("id") == args.target_domain_id),
                      {"id": args.target_domain_id, "name": args.target_domain_id})
    else:
        target = pick_domain(domains, args.target_domain_name, "TARGET")
        if not target:
            error("No target domain selected; aborting.")
            return 2

    # Determine products to move
    products: list[dict] = []
    if args.product_id:
        info(f"Fetching {len(args.product_id)} product(s) by id...")
        for pid in args.product_id:
            try:
                products.append(get_product(token, pid))
            except requests.HTTPError:
                pass
    else:
        # Need a source domain to enumerate from
        source = None
        if args.source_domain_id:
            source = next((d for d in domains if d.get("id") == args.source_domain_id),
                          {"id": args.source_domain_id, "name": args.source_domain_id})
        else:
            source = pick_domain(domains, args.source_domain_name, "SOURCE")
        if not source:
            error("No source domain selected; aborting.")
            return 2
        if source.get("id") == target.get("id"):
            error("Source and target domains are the same; nothing to do.")
            return 2
        info(f"Listing products in source '{source.get('name')}' ({source.get('id')})...")
        all_products = list_products_in_domain(token, source.get("id"))
        # The list endpoint's `domain` filter isn't always honored — filter client-side.
        products = [p for p in all_products if p.get("domain") == source.get("id")]
        if len(products) != len(all_products):
            warn(
                f"API returned {len(all_products)} product(s); "
                f"{len(products)} actually in source domain after client-side filter."
            )

    if not products:
        warn("No products to move.")
        return 0

    info(f"Will move {len(products)} product(s) -> '{target.get('name')}' ({target.get('id')})")
    for p in products:
        print(f"  - {p.get('name')}  id={p.get('id')}  current_domain={p.get('domain')}")

    if args.dry_run:
        info("Dry run; no changes made.")
        return 0

    if not args.yes:
        try:
            confirm = input(f"Proceed with moving {len(products)} product(s)? [y/N]: ").strip().lower()
        except EOFError:
            confirm = ""
        if confirm not in {"y", "yes"}:
            warn("Aborted by user.")
            return 0

    moved, failed, skipped = 0, 0, 0
    for i, p in enumerate(products, start=1):
        pid = p.get("id")
        pname = p.get("name")
        if p.get("domain") == target.get("id"):
            info(f"[{i}/{len(products)}] '{pname}' already in target domain; skipping.")
            skipped += 1
            continue
        step(f"[{i}/{len(products)}] Moving '{pname}' ({pid}) -> {target.get('id')}")
        try:
            # Round-trip the GET payload to avoid dropping fields the API requires.
            full = get_product(token, pid)
            full["domain"] = target.get("id")
            put_product(token, pid, full)
            moved += 1
            info("  OK")
        except requests.HTTPError:
            failed += 1
        except Exception as exc:
            failed += 1
            error(f"  Unexpected error: {exc}")
        time.sleep(PUT_DELAY_SECONDS)

    info(f"Done. Moved={moved}, Skipped={skipped}, Failed={failed}, Total={len(products)}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
