#!/usr/bin/env python3
"""
Bulk-load Unified Catalog glossary *terms* under a governance domain
from a CSV file.

CSV columns (header row required):
    name, acronym, description, status

Usage:
    # Use DOMAIN_ID from .env (or pass --domain-id)
    python load_glossary_terms.py --csv glossary.csv

    # Dry run (no writes)
    python load_glossary_terms.py --csv glossary.csv --dry-run

    # Publish all Draft terms in the domain
    python load_glossary_terms.py --publish

    # Publish specific terms by name
    python load_glossary_terms.py --publish --term-name "Revenue" --term-name "Margin"

Env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (or use `az login`)
    DOMAIN_ID         – target governance domain UUID (overridable via --domain-id)
    GLOSSARY_CSV      – default CSV path (overridable via --csv)

API:
    POST https://api.purview-service.microsoft.com/datagovernance/catalog/terms
    GET  https://api.purview-service.microsoft.com/datagovernance/catalog/terms?domainId=<uuid>
    PUT  https://api.purview-service.microsoft.com/datagovernance/catalog/terms/<id>
    api-version=2026-03-20-preview
    scope: https://purview.azure.net/.default
"""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from azure.identity import DefaultAzureCredential, ClientSecretCredential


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
# Config
# -----------------------------
load_dotenv()

AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")

PURVIEW_SCOPE = "https://purview.azure.net/.default"
API_BASE = "https://api.purview-service.microsoft.com"
API_VERSION = "2026-03-20-preview"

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


def list_domains(token: str) -> list[dict]:
    url = f"{API_BASE}/datagovernance/catalog/businessdomains"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    resp = requests.get(
        url,
        headers=headers,
        params={"api-version": API_VERSION},
        timeout=60,
    )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} listing domains: {resp.text}")
        resp.raise_for_status()
    data = resp.json()
    return data.get("value", data) if isinstance(data, dict) else data


def pick_domain_interactive(token: str, name_filter: str | None = None) -> str | None:
    domains = list_domains(token)
    if name_filter:
        nf = name_filter.lower()
        matches = [d for d in domains if nf in (d.get("name") or "").lower()]
        if len(matches) == 1:
            d = matches[0]
            info(f"Matched domain '{d.get('name')}' (id={d.get('id')})")
            return d.get("id")
        domains = matches or domains
    if not domains:
        error("No governance domains found in this account.")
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


def get_domain(token: str, domain_id: str) -> dict:
    """GET a single governance domain by id."""
    url = f"{API_BASE}/datagovernance/catalog/businessdomains/{domain_id}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    resp = requests.get(
        url, headers=headers, params={"api-version": API_VERSION}, timeout=60,
    )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} getting domain {domain_id}: {resp.text}")
        resp.raise_for_status()
    return resp.json()


def list_terms(token: str, domain_id: str) -> list[dict]:
    """List all terms in a governance domain (handles pagination)."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    url = f"{API_BASE}/datagovernance/catalog/terms"
    params = {"api-version": API_VERSION, "domainId": domain_id}
    items: list[dict] = []
    while True:
        resp = requests.get(url, headers=headers, params=params, timeout=60)
        if resp.status_code >= 400:
            error(f"HTTP {resp.status_code} listing terms: {resp.text}")
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            items.extend(data)
            return items
        items.extend(data.get("value", []))
        next_link = data.get("nextLink") or data.get("@odata.nextLink")
        if not next_link:
            return items
        url = next_link
        params = {}


def get_term(token: str, term_id: str) -> dict:
    """GET a single term by id."""
    url = f"{API_BASE}/datagovernance/catalog/terms/{term_id}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    resp = requests.get(
        url, headers=headers, params={"api-version": API_VERSION}, timeout=60,
    )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} getting term {term_id}: {resp.text}")
        resp.raise_for_status()
    return resp.json()


def publish_term(token: str, term: dict) -> dict:
    """PUT a term with status=Published (GET-mutate-PUT)."""
    term_id = term["id"]
    url = f"{API_BASE}/datagovernance/catalog/terms/{term_id}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {**term, "status": "Published"}
    resp = requests.put(
        url, headers=headers, params={"api-version": API_VERSION},
        json=payload, timeout=60,
    )
    if resp.status_code == 429:
        retry = int(resp.headers.get("Retry-After", "5"))
        warn(f"429 throttled on '{term.get('name')}', sleeping {retry}s and retrying once")
        time.sleep(retry)
        resp = requests.put(
            url, headers=headers, params={"api-version": API_VERSION},
            json=payload, timeout=60,
        )
    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} publishing '{term.get('name')}': {resp.text}")
        resp.raise_for_status()
    return resp.json()


def create_term(token: str, domain_id: str, row: dict) -> dict:
    url = f"{API_BASE}/datagovernance/catalog/terms"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    body = {
        "name": row["name"].strip(),
        "description": (row.get("description") or "").strip(),
        "status": (row.get("status") or "Draft").strip() or "Draft",
        "domain": domain_id,
    }
    acronym = (row.get("acronym") or "").strip()
    if acronym:
        body["acronyms"] = [acronym]

    if body["status"] not in VALID_STATUS:
        warn(f"Invalid status '{body['status']}' for term '{body['name']}', defaulting to Draft")
        body["status"] = "Draft"

    resp = requests.post(
        url,
        headers=headers,
        params={"api-version": API_VERSION},
        json=body,
        timeout=60,
    )

    # Simple 429 backoff
    if resp.status_code == 429:
        retry = int(resp.headers.get("Retry-After", "5"))
        warn(f"429 throttled on '{body['name']}', sleeping {retry}s and retrying once")
        time.sleep(retry)
        resp = requests.post(
            url,
            headers=headers,
            params={"api-version": API_VERSION},
            json=body,
            timeout=60,
        )

    if resp.status_code >= 400:
        error(f"HTTP {resp.status_code} creating '{body['name']}': {resp.text}")
        resp.raise_for_status()
    return resp.json()


def load_rows(csv_path: str) -> list[dict]:
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = [r for r in reader if r.get("name", "").strip()]
    if not rows:
        raise ValueError(f"No usable rows in {csv_path}")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Bulk-load glossary terms from CSV into a Purview governance domain.")
    parser.add_argument("--csv", default=os.getenv("GLOSSARY_CSV", "glossary.csv"), help="Path to CSV file (env: GLOSSARY_CSV)")
    parser.add_argument("--domain-id", default=os.getenv("DOMAIN_ID"), help="Target governance domain UUID (env: DOMAIN_ID)")
    parser.add_argument("--domain-name", default=os.getenv("DOMAIN_NAME_FILTER"), help="Pick domain by name (case-insensitive substring); prompts if multiple match")
    parser.add_argument("--dry-run", action="store_true", help="Print payloads without calling the API")
    parser.add_argument("--publish", action="store_true", help="Publish Draft terms in the domain instead of creating new ones")
    parser.add_argument("--term-name", action="append", dest="term_names", metavar="NAME",
                        help="With --publish, only publish terms matching this name (repeatable)")
    args = parser.parse_args()

    token = get_token()

    # Resolve domain: prefer --domain-id, else look up by name, else interactive picker.
    if not args.domain_id:
        info("No --domain-id provided; listing governance domains...")
        try:
            args.domain_id = pick_domain_interactive(token, args.domain_name)
        except requests.HTTPError:
            return 1
        if not args.domain_id:
            error("No domain selected; aborting.")
            return 2

    # ---- Publish mode ----
    if args.publish:
        try:
            domain = get_domain(token, args.domain_id)
        except requests.HTTPError:
            return 1
        domain_status = domain.get("status", "")
        domain_name = domain.get("name", args.domain_id)
        if domain_status != "Published":
            warn(f"Domain '{domain_name}' has status '{domain_status}'. "
                 f"Terms cannot be published in an unpublished domain.")
            return 1

        info(f"Listing terms in domain {args.domain_id}...")
        try:
            all_terms = list_terms(token, args.domain_id)
        except requests.HTTPError:
            return 1
        drafts = [t for t in all_terms if t.get("status") == "Draft"]
        if args.term_names:
            name_set = {n.lower() for n in args.term_names}
            drafts = [t for t in drafts if (t.get("name") or "").lower() in name_set]
        if not drafts:
            info("No Draft terms to publish.")
            return 0
        info(f"Found {len(drafts)} Draft term(s) to publish.")
        if args.dry_run:
            for t in drafts:
                print(json.dumps({"id": t.get("id"), "name": t.get("name"), "status": "Published"}, indent=2))
            info("Dry run complete; no API calls made.")
            return 0
        published, failed = 0, 0
        for i, t in enumerate(drafts, start=1):
            step(f"[{i}/{len(drafts)}] Publishing term: {t.get('name')}")
            try:
                result = publish_term(token, t)
                published += 1
                info(f"  -> id={result.get('id')} status={result.get('status')}")
            except requests.HTTPError:
                failed += 1
            except Exception as exc:
                failed += 1
                error(f"  Unexpected error: {exc}")
        info(f"Done. Published={published}, Failed={failed}, Total={len(drafts)}")
        return 0 if failed == 0 else 1

    # ---- Create mode (default) ----
    if not os.path.isfile(args.csv):
        error(f"CSV file not found: {args.csv}")
        return 2

    try:
        rows = load_rows(args.csv)
    except Exception as exc:
        error(str(exc))
        return 1

    info(f"Loaded {len(rows)} rows from {args.csv}")

    if args.dry_run:
        for r in rows:
            print(json.dumps({**r, "domain": args.domain_id}, indent=2))
        info("Dry run complete; no API calls made.")
        return 0
    created, failed = 0, 0
    for i, row in enumerate(rows, start=1):
        step(f"[{i}/{len(rows)}] Creating term: {row['name']}")
        try:
            result = create_term(token, args.domain_id, row)
            created += 1
            info(f"  -> id={result.get('id')} status={result.get('status')}")
        except requests.HTTPError:
            failed += 1
        except Exception as exc:
            failed += 1
            error(f"  Unexpected error: {exc}")

    info(f"Done. Created={created}, Failed={failed}, Total={len(rows)}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
