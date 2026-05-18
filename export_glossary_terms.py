#!/usr/bin/env python3
"""
Export Unified Catalog glossary *terms* from a governance domain to CSV.

Usage:
    # Pick domain interactively, write glossary_export.csv
    python export_glossary_terms.py

    # Specific domain by id
    python export_glossary_terms.py --domain-id <uuid> --out terms.csv

    # All domains in the account
    python export_glossary_terms.py --all-domains --out all_terms.csv

CSV columns: name, acronym, description, status, domain_id, domain_name, id

Env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (or use `az login`)

API:
    GET https://api.purview-service.microsoft.com/datagovernance/catalog/terms
    GET https://api.purview-service.microsoft.com/datagovernance/catalog/businessdomains
    api-version=2026-03-20-preview
    scope: https://purview.azure.net/.default
"""
import argparse
import csv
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


def _get_paged(token: str, path: str, params: dict) -> list[dict]:
    """GET a UC endpoint and follow `nextLink`/`@odata.nextLink` pagination."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    url = f"{API_BASE}{path}"
    q = {"api-version": API_VERSION, **params}
    items: list[dict] = []
    while True:
        resp = requests.get(url, headers=headers, params=q, timeout=60)
        if resp.status_code >= 400:
            error(f"HTTP {resp.status_code} GET {url}: {resp.text}")
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            items.extend(data)
            return items
        items.extend(data.get("value", []))
        next_link = data.get("nextLink") or data.get("@odata.nextLink")
        if not next_link:
            return items
        # Follow nextLink as absolute URL; clear params (they're embedded).
        url = next_link
        q = {}


def list_domains(token: str) -> list[dict]:
    return _get_paged(token, "/datagovernance/catalog/businessdomains", {})


def list_terms(token: str, domain_id: str) -> list[dict]:
    return _get_paged(token, "/datagovernance/catalog/terms", {"domainId": domain_id})


def pick_domain_interactive(domains: list[dict], name_filter: str | None) -> dict | None:
    if name_filter:
        nf = name_filter.lower()
        matches = [d for d in domains if nf in (d.get("name") or "").lower()]
        if len(matches) == 1:
            return matches[0]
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
            return domains[int(choice) - 1]
        print("  Invalid selection.")


def term_to_row(term: dict, domain_name: str) -> dict:
    acronyms = term.get("acronyms") or []
    return {
        "name": term.get("name", ""),
        "acronym": ";".join(acronyms),
        "description": term.get("description", ""),
        "status": term.get("status", ""),
        "domain_id": term.get("domain", ""),
        "domain_name": domain_name,
        "id": term.get("id", ""),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Purview Unified Catalog glossary terms to CSV.")
    parser.add_argument("--domain-id", default=os.getenv("DOMAIN_ID"), help="Source domain UUID (env: DOMAIN_ID)")
    parser.add_argument("--domain-name", default=None, help="Filter/select domain by name (substring, case-insensitive)")
    parser.add_argument("--all-domains", action="store_true", help="Export terms from every governance domain")
    parser.add_argument("--out", default="glossary_export.csv", help="Output CSV path")
    args = parser.parse_args()

    try:
        token = get_token()
        all_domains = list_domains(token)
    except requests.HTTPError:
        return 1

    if not all_domains:
        error("No governance domains found in this account.")
        return 1

    targets: list[dict] = []
    if args.all_domains:
        targets = all_domains
    elif args.domain_id:
        targets = [d for d in all_domains if d.get("id") == args.domain_id]
        if not targets:
            # fall back to a synthetic record so we still query it
            targets = [{"id": args.domain_id, "name": args.domain_id}]
    else:
        picked = pick_domain_interactive(all_domains, args.domain_name)
        if not picked:
            error("No domain selected; aborting.")
            return 2
        targets = [picked]

    fieldnames = ["name", "acronym", "description", "status", "domain_id", "domain_name", "id"]
    total = 0
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for d in targets:
            did, dname = d.get("id"), d.get("name") or ""
            info(f"Listing terms in domain '{dname}' ({did})...")
            try:
                terms = list_terms(token, did)
            except requests.HTTPError:
                warn(f"  Skipping '{dname}' due to error.")
                continue
            for t in terms:
                writer.writerow(term_to_row(t, dname))
            info(f"  -> {len(terms)} terms")
            total += len(terms)

    info(f"Wrote {total} terms to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
