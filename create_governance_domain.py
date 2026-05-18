#!/usr/bin/env python3
"""
Create a Microsoft Purview Unified Catalog *Governance Domain* (a.k.a.
Business Domain) via the public-preview REST API.

Usage:
    python create_governance_domain.py --name "Finance" \
        --description "Finance governance domain" \
        --type FunctionalUnit

Required env vars (loaded from .env):
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
    (or be logged in via `az login` so DefaultAzureCredential works)

API reference:
    POST https://api.purview-service.microsoft.com/datagovernance/businessdomains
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

# -----------------------------
# Logging helpers
# -----------------------------
def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def info(msg: str) -> None:
    print(f"[{_stamp()}] [INFO] {msg}")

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

VALID_DOMAIN_TYPES = {
    "FunctionalUnit",
    "LineOfBusiness",
    "DataDomain",
    "Regulatory",
    "Project",
}


def get_token() -> str:
    """Acquire a Purview bearer token. Prefer SP creds if present, else DefaultAzureCredential."""
    if AZURE_TENANT_ID and AZURE_CLIENT_ID and AZURE_CLIENT_SECRET:
        cred = ClientSecretCredential(
            tenant_id=AZURE_TENANT_ID,
            client_id=AZURE_CLIENT_ID,
            client_secret=AZURE_CLIENT_SECRET,
        )
    else:
        cred = DefaultAzureCredential(exclude_shared_token_cache_credential=True)
    return cred.get_token(PURVIEW_SCOPE).token


def create_governance_domain(
    name: str,
    description: str,
    domain_type: str = "FunctionalUnit",
    parent_id: str | None = None,
    status: str = "Draft",
) -> dict:
    token = get_token()
    url = f"{API_BASE}/datagovernance/catalog/businessdomains"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    body = {
        "name": name,
        "description": description,
        "type": domain_type,
        "status": status,
    }
    if parent_id:
        body["parentId"] = parent_id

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


def main() -> int:
    # Defaults from .env (CLI flags override)
    env_name = os.getenv("DOMAIN_NAME")
    env_description = os.getenv("DOMAIN_DESCRIPTION", "")
    env_type = os.getenv("DOMAIN_TYPE", "FunctionalUnit")
    env_parent_id = os.getenv("DOMAIN_PARENT_ID")
    env_status = os.getenv("DOMAIN_STATUS", "Draft")

    parser = argparse.ArgumentParser(description="Create a Purview governance (business) domain.")
    parser.add_argument("--name", default=env_name, help="Domain name (env: DOMAIN_NAME)")
    parser.add_argument("--description", default=env_description, help="Domain description (env: DOMAIN_DESCRIPTION)")
    parser.add_argument(
        "--type",
        dest="domain_type",
        default=env_type,
        choices=sorted(VALID_DOMAIN_TYPES),
        help="Domain type (env: DOMAIN_TYPE)",
    )
    parser.add_argument("--parent-id", default=env_parent_id, help="Optional parent domain UUID (env: DOMAIN_PARENT_ID)")
    parser.add_argument(
        "--status",
        default=env_status,
        choices=["Draft", "Published"],
        help="Initial status (env: DOMAIN_STATUS)",
    )
    args = parser.parse_args()

    if not args.name:
        error("Domain name is required. Pass --name or set DOMAIN_NAME in .env")
        return 2

    try:
        result = create_governance_domain(
            name=args.name,
            description=args.description,
            domain_type=args.domain_type,
            parent_id=args.parent_id,
            status=args.status,
        )
    except requests.HTTPError:
        return 1
    except Exception as exc:
        error(f"Unexpected error: {exc}")
        return 1

    info("Created governance domain:")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
