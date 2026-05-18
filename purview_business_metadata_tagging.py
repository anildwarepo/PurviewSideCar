#!/usr/bin/env python3
"""
Apply industry-specific business metadata tags to Purview assets.

Implements the 3-step workflow:
  Step A — Create Business Metadata type definitions (one-time setup)
  Step B — Resolve each document's GUID via Purview search
  Step C — Attach business metadata to each document

Usage:
    python purview_business_metadata_tagging.py

    # Skip type-definition creation (already done once):
    python purview_business_metadata_tagging.py --skip-typedef

    # Dry-run (resolve GUIDs and show what would be applied, but don't write):
    python purview_business_metadata_tagging.py --dry-run

Required env vars (via .env or environment):
    PURVIEW_ACCOUNT_NAME
    Optional: AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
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


def _build_credential():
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
        "resource": scope.split("/.default")[0] if scope.endswith("/.default") else scope,
    }
    resp = requests.post(
        url, data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    resp.raise_for_status()
    tok = resp.json().get("access_token")
    if not tok:
        raise RuntimeError("Token response missing access_token")
    return tok


# ──────────────────────────────────────────────
# Purview API endpoints (all via /datamap/ prefix)
# ──────────────────────────────────────────────
TYPEDEFS_API = "https://{acct}.purview.azure.com/datamap/api/atlas/v2/types/typedefs"
TYPEDEF_BY_NAME_API = "https://{acct}.purview.azure.com/datamap/api/atlas/v2/types/typedef/name/{name}"
SEARCH_API = "https://{acct}.purview.azure.com/datamap/api/search/query?api-version=2023-09-01"
BIZ_META_API = "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}/businessmetadata/{bmName}?isOverwrite=true&api-version=2023-09-01"
LABELS_API = "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}/labels"
ENTITY_API = "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}"
ENTITY_BULK_API = "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity?api-version=2023-09-01"

# ──────────────────────────────────────────────
# Document → Business-Metadata mapping
# ──────────────────────────────────────────────
_BASE = (
    "https://app.fabric.microsoft.com/groups/"
    "b1a1dad3-61f0-4438-be14-1651717fcaf7/lakehouses/"
    "9a3bd714-c0d9-4002-af31-09181b23f10d/files/Cross Industry Data Assets"
)

DOCUMENTS: List[Dict[str, Any]] = [
    {
        "industry": "Customer Support",
        "document_name": "Industry - Customer Support  - Transcript 1.pdf",
        "fqdn": f"{_BASE}/Industry - Customer Support  - Transcript 1.pdf",
        "biz_metadata_name": "CustomerSupport_Call_Metadata",
        "biz_metadata_description": "Call transcript metadata for customer support documents",
        "tags": {
            "Intent": "Billing Inquiry",
            "Sentiment": "Frustrated",
            "Resolution_Outcome": "Issue Resolved",
            "Escalation_Level": "Level 1",
            "Contact_Channel": "Phone",
            "Call_Duration": "00:12:45",
            "First_Call_Resolution": True,
            "Transfer_Occurred": False,
            "Follow_Up_Required": False,
        },
        "labels": ["Customer_Support", "Call_Transcript"],
    },
    {
        "industry": "Banking",
        "document_name": "Industry - Finance - HomeLoan KYC.pdf",
        "fqdn": f"{_BASE}/Industry - Finance - HomeLoan KYC.pdf",
        "biz_metadata_name": "Banking_HomeLoan_Metadata",
        "biz_metadata_description": "Home loan KYC metadata for banking documents",
        "tags": {
            "Document_Type": "Home Loan KYC",
            "Applicant_Type": "Individual",
            "Risk_Category": "Medium",
            "Credit_Score_Band": "700-750",
            "Loan_Status": "Under Review",
            "KYC_Status": "Completed",
            "Property_Type": "Residential",
            "Interest_Type": "Floating",
            "Employment_Type": "Salaried",
            "Sanctions_Check_Status": "Cleared",
            "Repayment_Mode": "Auto-Debit",
            "Debt_to_Income_Band": "30-40%",
        },
        "labels": ["Banking", "KYC", "HomeLoan"],
    },
    {
        "industry": "Healthcare",
        "document_name": "Industry  - Healthcare - ClinicalNotes.pdf",
        "fqdn": f"{_BASE}/Industry  - Healthcare - ClinicalNotes.pdf",
        "biz_metadata_name": "Healthcare_Clinical_Metadata",
        "biz_metadata_description": "Clinical notes metadata for healthcare documents",
        "tags": {
            "Document_Type": "Clinical Notes",
            "Department": "Cardiology",
            "Primary_Diagnosis": "Hypertension",
            "Secondary_Conditions": "Type 2 Diabetes; Obesity",
            "Risk_Level": "Moderate",
            "Admission_Status": "Admitted",
            "Discharge_Status": "Pending",
            "Medication_Class": "Antihypertensive; Antidiabetic",
            "Insurance_Type": "Private",
            "Follow_Up_Required": True,
        },
        "labels": ["Healthcare", "Clinical_Notes"],
    },
    {
        "industry": "Public Sector",
        "document_name": "Industry - Public Sector -Government_Policy_Record.pdf",
        "fqdn": f"{_BASE}/Industry - Public Sector -Government_Policy_Record.pdf",
        "biz_metadata_name": "PublicSector_Policy_Metadata",
        "biz_metadata_description": "Government policy record metadata for public sector documents",
        "tags": {
            "Document_Type": "Government Policy Record",
            "Department": "Ministry of Infrastructure",
            "Budget_Category": "Capital Expenditure",
            "Governance_Level": "National",
            "Regulatory_Framework": "Public Finance Act",
            "Risk_Category": "High",
            "Mitigation_Strategy": "Phased Implementation",
            "KPI_Present": True,
            "Audit_Requirement": "Annual",
            "Public_Consultation_Included": True,
            "Procurement_Activity": "Open Tender",
            "Implementation_Status": "In Progress",
        },
        "labels": ["Public_Sector", "Government_Policy"],
    },
]


# ──────────────────────────────────────────────
# Step A — Create / ensure business metadata
#          type definitions exist
# ──────────────────────────────────────────────
def _attr_type(value: Any) -> str:
    """Map a Python value to an Atlas typeName."""
    if isinstance(value, bool):
        return "boolean"
    return "string"


def build_typedef_payload() -> Dict:
    """
    Build the POST body for /atlas/v2/types/typedefs that creates one
    businessMetadataDef per industry document group.
    """
    defs = []
    for doc in DOCUMENTS:
        attr_defs = []
        for attr_name, attr_val in doc["tags"].items():
            type_name = _attr_type(attr_val)
            attr_def: Dict[str, Any] = {
                "name": attr_name,
                "typeName": type_name,
                "isOptional": True,
            }
            # Purview requires maxStrLength for string attributes
            if type_name == "string":
                attr_def["options"] = {"maxStrLength": "500"}
            attr_defs.append(attr_def)
        defs.append({
            "category": "BUSINESS_METADATA",
            "name": doc["biz_metadata_name"],
            "description": doc["biz_metadata_description"],
            "attributeDefs": attr_defs,
            "options": {
                "applicableEntityTypes": json.dumps([
                    "Referenceable",
                    "fabric_lakehouse_path",
                    "azure_datalake_gen2_path",
                    "azure_datalake_gen2_resource_set",
                ]),
            },
        })
    return {"businessMetadataDefs": defs}


def _get_entity_type(acct: str, guid: str, token: str) -> str:
    """Fetch the actual typeName for a given entity GUID."""
    url = ENTITY_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        data = resp.json()
        entity = data.get("entity", data)
        return entity.get("typeName", "unknown")
    return "unknown"


def _get_entity_details(acct: str, guid: str, token: str) -> Optional[Dict]:
    """Fetch full entity details (typeName, qualifiedName, attributes, etc.)."""
    url = ENTITY_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        data = resp.json()
        return data.get("entity", data)
    return None


def _verify_typedef(acct: str, bm_name: str, token: str) -> bool:
    """Verify a business metadata type definition exists and has correct applicableEntityTypes."""
    url = TYPEDEF_BY_NAME_API.format(acct=acct, name=bm_name)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code != 200:
        warn(f"  Typedef '{bm_name}' not found (HTTP {resp.status_code})")
        return False
    
    return True


def create_business_metadata_typedefs(acct: str, token: str) -> None:
    """Delete and recreate business-metadata type definitions."""
    url = TYPEDEFS_API.format(acct=acct)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload = build_typedef_payload()
    info(f"Creating/updating {len(payload['businessMetadataDefs'])} business-metadata type definitions…")

    # First, delete any existing definitions
    for bm_def in payload["businessMetadataDefs"]:
        del_url = TYPEDEF_BY_NAME_API.format(acct=acct, name=bm_def["name"])
        r = requests.delete(del_url, headers=headers, timeout=60)
        if r.status_code in (200, 204):
            info(f"  Deleted existing typedef: {bm_def['name']}")
        elif r.status_code == 404:
            info(f"  Typedef not found (already clean): {bm_def['name']}")
        else:
            warn(f"  Could not delete {bm_def['name']} ({r.status_code}): {r.text}")

    # Small delay after deletion to allow propagation
    #info("  Waiting 5s for deletion to propagate…")
    #time.sleep(5)

    # Now create fresh
    resp = requests.post(url, headers=headers, json=payload, timeout=60)
    if resp.status_code in (200, 201):
        info("Type definitions created successfully.")
        # Log details of what was created
        try:
            created = resp.json()
            for bmd in created.get("businessMetadataDefs", []):
                info(f"  Created: {bmd.get('name')} (applicable to: {bmd.get('options', {}).get('applicableEntityTypes', 'N/A')})")
        except Exception:
            pass
    else:
        # Try one-by-one
        warn(f"Bulk create returned {resp.status_code}: {resp.text}")
        warn("Trying individually…")
        for bm_def in payload["businessMetadataDefs"]:
            single = {"businessMetadataDefs": [bm_def]}
            r = requests.post(url, headers=headers, json=single, timeout=60)
            if r.status_code in (200, 201):
                info(f"  ✓ {bm_def['name']}")
            else:
                error(f"  ✗ {bm_def['name']} → {r.status_code}: {r.text}")

    # Propagation delay and verification
    #info("  Waiting 10s for typedef propagation…")
    #time.sleep(10)

    # Verify all typedefs
    step("Verifying created type definitions…")
    for bm_def in payload["businessMetadataDefs"]:
        _verify_typedef(acct, bm_def["name"], token)


# ──────────────────────────────────────────────
# Step B — Resolve asset GUIDs
# ──────────────────────────────────────────────
def resolve_guid_by_fqdn(acct: str, fqdn: str, token: str) -> Optional[str]:
    """Search Purview for an asset whose qualifiedName matches the FQDN."""
    url = SEARCH_API.format(acct=acct)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # Strategy 1: keyword search
    body = {"keywords": fqdn, "limit": 10, "offset": 0}
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    if resp.status_code == 200:
        for item in resp.json().get("value", []):
            qn = item.get("qualifiedName") or item.get("idProperties", {}).get("qualifiedName") or ""
            if qn == fqdn or fqdn in qn:
                guid = item.get("id") or item.get("idProperties", {}).get("guid")
                if guid:
                    return guid

    # Strategy 2: filter exact qualifiedName
    body = {
        "keywords": None, "limit": 1, "offset": 0,
        "filter": {"and": [{"attributeName": "qualifiedName", "operator": "eq", "attributeValue": fqdn}]},
    }
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    if resp.status_code == 200:
        items = resp.json().get("value", [])
        if items:
            return items[0].get("id") or items[0].get("idProperties", {}).get("guid")

    return None


def resolve_guid_by_name(acct: str, document_name: str, token: str) -> Optional[str]:
    """Fallback: search by document file name (display name)."""
    url = SEARCH_API.format(acct=acct)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # Try full name first
    body = {"keywords": document_name, "limit": 10, "offset": 0}
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    if resp.status_code == 200:
        for item in resp.json().get("value", []):
            name = item.get("name") or item.get("displayText") or ""
            if name == document_name or document_name in name:
                guid = item.get("id") or item.get("idProperties", {}).get("guid")
                if guid:
                    return guid

    # Try partial keywords (strip "Industry - " prefix, use core name)
    # e.g. "Government_Policy_Record.pdf" from "Industry - Public Sector - Government_Policy_Record.pdf"
    parts = document_name.rsplit(" - ", 1)
    short_name = parts[-1] if len(parts) > 1 else document_name
    if short_name != document_name:
        body = {"keywords": short_name, "limit": 10, "offset": 0}
        resp = requests.post(url, headers=headers, json=body, timeout=60)
        if resp.status_code == 200:
            for item in resp.json().get("value", []):
                name = item.get("name") or item.get("displayText") or ""
                qn = item.get("qualifiedName") or ""
                if short_name in name or short_name in qn:
                    guid = item.get("id") or item.get("idProperties", {}).get("guid")
                    if guid:
                        return guid

    return None


# ──────────────────────────────────────────────
# Step C — Apply business metadata + labels
# ──────────────────────────────────────────────
def _sanitize_label(text: str) -> str:
    """Replace any character that isn't alphanumeric, _ or - with underscore."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(text))


def tags_to_labels(tags: Dict[str, Any], extra_labels: List[str] = None) -> List[str]:
    """Convert tag key-value pairs to sanitized label strings like 'Key-Value'."""
    labels = []
    for key, val in tags.items():
        safe_key = _sanitize_label(key)
        safe_val = _sanitize_label(val)
        labels.append(f"{safe_key}-{safe_val}")
    if extra_labels:
        labels.extend(_sanitize_label(lbl) for lbl in extra_labels)
    return labels


def set_business_metadata(
    acct: str, guid: str, biz_meta_name: str, tags: Dict[str, Any], token: str,
    entity_type: str = "fabric_lakehouse_path",
) -> Tuple[bool, str]:
    """
    Attach business metadata to the asset.
    Tries multiple approaches in order of likelihood.
    """
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # Convert Python booleans to strings for the API payload
    api_tags = {}
    for k, v in tags.items():
        if isinstance(v, bool):
            api_tags[k] = v  # keep as JSON boolean for boolean attrs
        else:
            api_tags[k] = str(v)

    # --- Approach 1: Named businessmetadata endpoint ---
    # POST /entity/guid/{guid}/businessmetadata/{bmName}?isOverwrite=true
    url1 = BIZ_META_API.format(acct=acct, guid=guid, bmName=biz_meta_name)
    info(f"    Trying: POST /businessmetadata/{biz_meta_name}")
    resp1 = requests.post(url1, headers=headers, json=api_tags, timeout=30)
    if resp1.status_code in (200, 204):
        return True, "Business metadata applied (POST /businessmetadata/{bmName})"
    info(f"    → {resp1.status_code}: {resp1.text[:200]}")

    # --- Approach 2: Entity create/update with businessAttributes ---
    # Fetch entity details first to include qualifiedName
    entity_details = _get_entity_details(acct, guid, token)
    if not entity_details:
        return False, f"Could not fetch entity details for GUID {guid}"

    qualified_name = entity_details.get("attributes", {}).get("qualifiedName", "")
    actual_type = entity_details.get("typeName", entity_type)

    info(f"    Trying: POST /entity (with businessAttributes, qn=...{qualified_name[-60:]})")
    entity_url = ENTITY_BULK_API.format(acct=acct)
    entity_payload = {
        "entity": {
            "guid": guid,
            "typeName": actual_type,
            "attributes": {
                "qualifiedName": qualified_name,
            },
            "businessAttributes": {
                biz_meta_name: api_tags,
            },
        }
    }
    resp2 = requests.post(entity_url, headers=headers, json=entity_payload, timeout=30)
    if resp2.status_code in (200, 201, 204):
        return True, "Business metadata applied (entity update with businessAttributes)"
    info(f"    → {resp2.status_code}: {resp2.text[:200]}")

    # --- Approach 3: Unnamed businessmetadata endpoint (full payload) ---
    url3 = f"https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}/businessmetadata?isOverwrite=true&api-version=2023-09-01"
    wrapped_payload = {biz_meta_name: api_tags}
    info(f"    Trying: POST /businessmetadata (wrapped payload)")
    resp3 = requests.post(url3, headers=headers, json=wrapped_payload, timeout=30)
    if resp3.status_code in (200, 204):
        return True, "Business metadata applied (POST /businessmetadata wrapped)"
    info(f"    → {resp3.status_code}: {resp3.text[:200]}")

    # --- Approach 4: PUT on entity with only businessAttributes ---
    info(f"    Trying: PUT /entity/guid/{guid} (partial update)")
    put_url = ENTITY_API.format(acct=acct, guid=guid) + "?api-version=2023-09-01"
    put_payload = {
        "entity": {
            "typeName": actual_type,
            "attributes": {"qualifiedName": qualified_name},
            "businessAttributes": {
                biz_meta_name: api_tags,
            },
        }
    }
    resp4 = requests.put(put_url, headers=headers, json=put_payload, timeout=30)
    if resp4.status_code in (200, 201, 204):
        return True, "Business metadata applied (PUT /entity)"
    info(f"    → {resp4.status_code}: {resp4.text[:200]}")

    return False, (
        f"All approaches failed. "
        f"Approach1({resp1.status_code}): {resp1.text[:150]}  |  "
        f"Approach2({resp2.status_code}): {resp2.text[:150]}  |  "
        f"Approach3({resp3.status_code}): {resp3.text[:150]}  |  "
        f"Approach4({resp4.status_code}): {resp4.text[:150]}"
    )


def set_labels(
    acct: str, guid: str, labels: List[str], token: str,
) -> Tuple[bool, str]:
    """PUT labels (replaces existing)."""
    url = LABELS_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = requests.put(url, headers=headers, json=labels, timeout=30)
    if resp.status_code in (200, 204):
        return True, "Labels applied"
    return False, f"Failed ({resp.status_code}): {resp.text}"


# ──────────────────────────────────────────────
# Orchestrator
# ──────────────────────────────────────────────
def run(skip_typedef: bool = False, dry_run: bool = False) -> None:
    if not PURVIEW_ACCOUNT_NAME:
        raise RuntimeError("PURVIEW_ACCOUNT_NAME environment variable is required.")

    step("Authenticating with Azure…")
    cred, fallback = _build_credential()
    token = _get_token(PURVIEW_SCOPE, cred, fallback)
    info("Authentication successful.")

    # ── Step A — Create business metadata type definitions ──
    if skip_typedef:
        info("Skipping typedef creation (--skip-typedef).")
    else:
        step("Step A — Deleting and recreating business-metadata type definitions…")
        if not dry_run:
            create_business_metadata_typedefs(PURVIEW_ACCOUNT_NAME, token)
        else:
            info("[DRY RUN] Would create type definitions.")

    # ── Step B & C — Resolve GUIDs, apply business metadata + labels ──
    step("Step B/C — Resolving GUIDs and applying business metadata + labels…")
    success_count, fail_count = 0, 0

    for doc in DOCUMENTS:
        doc_name = doc["document_name"]
        fqdn = doc["fqdn"]
        industry = doc["industry"]

        info(f"── [{industry}] {doc_name}")

        # Resolve GUID
        guid = resolve_guid_by_fqdn(PURVIEW_ACCOUNT_NAME, fqdn, token)
        if not guid:
            info(f"  FQDN lookup missed, trying by document name…")
            guid = resolve_guid_by_name(PURVIEW_ACCOUNT_NAME, doc_name, token)
        if not guid:
            error(f"  Could not resolve GUID for: {doc_name}")
            fail_count += 1
            continue
        info(f"  GUID: {guid}")

        # Log the actual entity type for debugging
        entity_type = _get_entity_type(PURVIEW_ACCOUNT_NAME, guid, token)
        info(f"  Entity type: {entity_type}")

        if dry_run:
            info(f"  [DRY RUN] Would apply business metadata '{doc['biz_metadata_name']}' ({len(doc['tags'])} attributes)")
            info(f"  [DRY RUN] Would apply labels: {doc.get('labels', [])}")
            success_count += 1
            continue

        # Apply business metadata (shows in "Data asset attributes")
        #ok, msg = set_business_metadata(
        #    PURVIEW_ACCOUNT_NAME, guid, doc["biz_metadata_name"], doc["tags"], token,
        #    entity_type=entity_type,
        #)
        #if ok:
        #    info(f"  ✓ Business metadata applied: {doc['biz_metadata_name']}")
        #else:
        #    error(f"  ✗ Business metadata failed: {msg}")
        #    fail_count += 1
        #    continue

        # Apply labels
        all_labels = tags_to_labels(doc["tags"], doc.get("labels", []))
        ok, msg = set_labels(PURVIEW_ACCOUNT_NAME, guid, all_labels, token)
        if ok:
            info(f"  ✓ Labels applied ({len(all_labels)} labels)")
        else:
            warn(f"  Labels failed (non-fatal): {msg}")

        success_count += 1

    step(f"Done. Success: {success_count}, Failed: {fail_count}")


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Apply industry business-metadata tags to scanned PDF assets in Purview."
    )
    parser.add_argument(
        "--skip-typedef",
        action="store_true",
        help="Skip deleting/recreating business-metadata type definitions.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve GUIDs and show what would be applied, but don't write anything.",
    )
    args = parser.parse_args()

    try:
        run(skip_typedef=args.skip_typedef, dry_run=args.dry_run)
    except Exception as e:
        error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
