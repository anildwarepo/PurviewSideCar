#!/usr/bin/env python3
"""
Smart Scan & Tag — AI-powered document analysis → Purview metadata & classification pipeline.

Workflow:
  1. Extract text from a local PDF (PyPDF2)
  2. Analyze with Azure AI Language:
     a) PII entity detection
     b) Sentiment analysis
     c) Key phrase extraction
  3. Analyze with Azure OpenAI (GPT):
     a) Document type, summary, problem type, is_problem_resolved
     (falls back to keyword heuristics if no OpenAI deployment is found)
  4. Apply business-metadata tags to the Purview asset
  5. Apply Purview classifications derived from PII detection

Usage:
    python purview_smart_scan_and_tag.py
    python purview_smart_scan_and_tag.py --dry-run
    python purview_smart_scan_and_tag.py --pdf "path/to/file.pdf" --fqdn "https://..."

Required env vars (via .env):
    PURVIEW_ACCOUNT_NAME, AZURE_LANGUAGE_ENDPOINT, AZURE_LANGUAGE_API_KEY
    Optional: AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
    Optional: AZURE_OPENAI_DEPLOYMENT  (auto-discovered if blank)
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv
from azure.identity import (
    DefaultAzureCredential,
    ClientSecretCredential,
    get_bearer_token_provider,
)

try:
    from PyPDF2 import PdfReader
except ImportError:
    PdfReader = None

try:
    from openai import AzureOpenAI
except ImportError:
    AzureOpenAI = None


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
# Environment & Config
# ──────────────────────────────────────────────
load_dotenv()

AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")
PURVIEW_ACCOUNT_NAME = os.getenv("PURVIEW_ACCOUNT_NAME")

LANGUAGE_ENDPOINT = os.getenv("AZURE_LANGUAGE_ENDPOINT", "").rstrip("/")
LANGUAGE_API_KEY = os.getenv("AZURE_LANGUAGE_API_KEY", "")
LANGUAGE_API_VERSION = "2025-05-15-preview"

OPENAI_DEPLOYMENT = os.getenv("AZURE_OPENAI_DEPLOYMENT", "")

PURVIEW_SCOPE = "https://purview.azure.net/.default"

# ──────────────────────────────────────────────
# Defaults
# ──────────────────────────────────────────────
DEFAULT_PDF = str(
    Path(__file__).resolve().parent
    / "cohesity_data_files"
    / "Industry - Customer Support  - Transcript 1.pdf"
)
DEFAULT_FQDN = (
    "https://app.fabric.microsoft.com/groups/b1a1dad3-61f0-4438-be14-1651717fcaf7/lakehouses/9a3bd714-c0d9-4002-af31-09181b23f10d/files/Cross Industry Data Assets/Industry - Customer Support  - Transcript 1.pdf"
)

# ──────────────────────────────────────────────
# Existing Business Metadata typedef schemas
# (already created in Purview by purview_business_metadata_tagging.py)
# ──────────────────────────────────────────────
EXISTING_BM_TYPEDEFS: Dict[str, Dict[str, Any]] = {
    "CustomerSupport_Call_Metadata": {
        "keywords": ["transcript", "call", "agent:", "customer:", "representative", "support"],
        "attributes": {
            "Intent": "string",
            "Sentiment": "string",
            "Resolution_Outcome": "string",
            "Escalation_Level": "string",
            "Contact_Channel": "string",
            "Call_Duration": "string",
            "First_Call_Resolution": "boolean",
            "Transfer_Occurred": "boolean",
            "Follow_Up_Required": "boolean",
        },
    }
    
}

# Azure PII category → Purview built-in classification typeName
# See: https://learn.microsoft.com/en-us/purview/supported-classifications
PII_TO_PURVIEW_CLASSIFICATION: Dict[str, Optional[str]] = {
    "Email": "MICROSOFT.PERSONAL.EMAIL",
    "PhoneNumber": "MICROSOFT.PERSONAL.US.PHONE_NUMBER",
    "USSocialSecurityNumber": "MICROSOFT.GOVERNMENT.US.SOCIAL_SECURITY_NUMBER",
    "CreditCardNumber": "MICROSOFT.FINANCIAL.CREDIT_CARD_NUMBER",
    "IPAddress": "MICROSOFT.PERSONAL.IPADDRESS",
    "Person": "MICROSOFT.PERSONAL.NAME",
    "PersonType": "MICROSOFT.PERSONAL.NAME",
    "Address": None,  # US_PHYSICAL_ADDRESS not a valid Purview classification
    "InternationalBankingAccountNumber": "MICROSOFT.FINANCIAL.SWIFT_CODE",
    "ABARoutingNumber": "MICROSOFT.FINANCIAL.ABA_ROUTING_NUMBER",
    "USBankAccountNumber": "MICROSOFT.FINANCIAL.US.BANK_ACCOUNT_NUMBER",
    "USDriversLicenseNumber": "MICROSOFT.GOVERNMENT.US.DRIVERS_LICENSE_NUMBER",
    "USPassportNumber": "MICROSOFT.GOVERNMENT.US.PASSPORT_NUMBER",
    "BankAccountNumber": "MICROSOFT.FINANCIAL.US.BANK_ACCOUNT_NUMBER",
    # Categories to skip (not PII classifications in Purview)
    "DateTime": None,
    "Quantity": None,
    "Organization": None,
}

# ──────────────────────────────────────────────
# Purview API endpoints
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
BIZ_META_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/entity/guid/{guid}"
    "/businessmetadata/{bmName}?isOverwrite=true&api-version=2023-09-01"
)
TYPEDEFS_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/types/typedefs"
)
TYPEDEF_BY_NAME_API = (
    "https://{acct}.purview.azure.com/datamap/api/atlas/v2/types/typedef/name/{name}"
)


# ════════════════════════════════════════════════
#  STEP 1 — PDF TEXT EXTRACTION
# ════════════════════════════════════════════════
def extract_pdf_text(pdf_path: str) -> str:
    """Extract all text from a PDF using PyPDF2."""
    if PdfReader is None:
        raise ImportError("PyPDF2 is required.  Install with: pip install PyPDF2")
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    reader = PdfReader(str(path))
    pages: List[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        pages.append(text)
    full_text = "\n\n".join(pages)
    if not full_text.strip():
        raise ValueError(
            f"No text extracted from PDF (may be image-based): {pdf_path}"
        )
    return full_text


# ════════════════════════════════════════════════
#  STEP 2a — PII DETECTION  (Azure AI Language)
# ════════════════════════════════════════════════
def _chunk_text(text: str, max_chars: int = 5000) -> List[str]:
    """Split text into chunks that fit Azure API character limits."""
    return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]


def detect_pii(text: str) -> List[Dict]:
    """
    Call Azure AI Language PII detection.
    Returns list of dicts with: category, subcategory, text, offset, length, confidence.
    """
    url = f"{LANGUAGE_ENDPOINT}/language/:analyze-text?api-version={LANGUAGE_API_VERSION}"
    headers = {
        "Ocp-Apim-Subscription-Key": LANGUAGE_API_KEY,
        "Content-Type": "application/json",
    }
    all_entities: List[Dict] = []
    chunks = _chunk_text(text)

    for ci, chunk in enumerate(chunks):
        body = {
            "kind": "PiiEntityRecognition",
            "parameters": {"modelVersion": "latest"},
            "analysisInput": {
                "documents": [{"id": "1", "language": "en", "text": chunk}]
            },
        }
        resp = requests.post(url, headers=headers, json=body, timeout=60)
        resp.raise_for_status()
        result = resp.json()

        for e in result["results"]["documents"][0]["entities"]:
            all_entities.append(
                {
                    "category": e["category"],
                    "subcategory": e.get("subcategory", ""),
                    "text": e["text"],
                    "offset": e["offset"] + (ci * 5000),
                    "length": e["length"],
                    "confidence": e["confidenceScore"],
                }
            )
    return all_entities


# ════════════════════════════════════════════════
#  STEP 2b — SENTIMENT ANALYSIS  (Azure AI Language)
# ════════════════════════════════════════════════
def analyze_sentiment(text: str) -> Dict:
    """Return {sentiment, positive, negative, neutral}."""
    url = f"{LANGUAGE_ENDPOINT}/language/:analyze-text?api-version={LANGUAGE_API_VERSION}"
    headers = {
        "Ocp-Apim-Subscription-Key": LANGUAGE_API_KEY,
        "Content-Type": "application/json",
    }
    snippet = text[:5000]
    body = {
        "kind": "SentimentAnalysis",
        "parameters": {"modelVersion": "latest"},
        "analysisInput": {
            "documents": [{"id": "1", "language": "en", "text": snippet}]
        },
    }
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    resp.raise_for_status()
    doc = resp.json()["results"]["documents"][0]
    scores = doc["confidenceScores"]
    return {
        "sentiment": doc["sentiment"],
        "positive": scores["positive"],
        "negative": scores["negative"],
        "neutral": scores["neutral"],
    }


# ════════════════════════════════════════════════
#  STEP 2c — KEY PHRASE EXTRACTION  (Azure AI Language)
# ════════════════════════════════════════════════
def extract_key_phrases(text: str) -> List[str]:
    url = f"{LANGUAGE_ENDPOINT}/language/:analyze-text?api-version={LANGUAGE_API_VERSION}"
    headers = {
        "Ocp-Apim-Subscription-Key": LANGUAGE_API_KEY,
        "Content-Type": "application/json",
    }
    snippet = text[:5000]
    body = {
        "kind": "KeyPhraseExtraction",
        "parameters": {"modelVersion": "latest"},
        "analysisInput": {
            "documents": [{"id": "1", "language": "en", "text": snippet}]
        },
    }
    resp = requests.post(url, headers=headers, json=body, timeout=60)
    resp.raise_for_status()
    return resp.json()["results"]["documents"][0].get("keyPhrases", [])


# ════════════════════════════════════════════════
#  STEP 2d — AI DOCUMENT ANALYSIS  (Azure OpenAI)
# ════════════════════════════════════════════════
def _discover_openai_deployment() -> Optional[str]:
    """Auto-discover a GPT chat deployment on the Azure AI Services endpoint."""
    if OPENAI_DEPLOYMENT:
        return OPENAI_DEPLOYMENT
    url = f"{LANGUAGE_ENDPOINT}/openai/deployments?api-version=2024-10-21"
    headers = {"api-key": LANGUAGE_API_KEY}
    try:
        resp = requests.get(url, headers=headers, timeout=30)
        if resp.status_code == 200:
            for d in resp.json().get("data", []):
                model = d.get("model", "").lower()
                dep_id = d.get("id", "")
                if "gpt" in model:
                    info(
                        f"  Auto-discovered OpenAI deployment: {dep_id} "
                        f"(model: {d.get('model')})"
                    )
                    return dep_id
    except Exception:
        pass
    return None


def _build_analysis_prompt(text: str) -> str:
    return (
        "Analyze the following document text and return a JSON object with these fields:\n"
        '- "document_type": a short label (e.g. "Customer Support Transcript", '
        '"Clinical Notes", "KYC Application", "Government Policy Record")\n'
        '- "summary": a 1-2 sentence summary of the document content\n'
        '- "problem_type": the main issue or topic discussed '
        '(e.g. "Billing Dispute", "Account Access", "Loan Application"). '
        'Use "N/A" if not applicable.\n'
        '- "is_problem_resolved": "Yes", "No", or "N/A"\n\n'
        f"Document text:\n---\n{text}\n---\n\n"
        "Respond with only the JSON object, no extra text."
    )


def _parse_openai_json(raw: str) -> Dict:
    """Strip markdown fences and parse JSON."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def _analyze_with_openai_sdk(text: str, deployment: str) -> Dict:
    """Use the openai Python SDK (Azure wrapper)."""
    client = AzureOpenAI(
        azure_endpoint=LANGUAGE_ENDPOINT,
        api_key=LANGUAGE_API_KEY,
        api_version="2024-10-21",
    )
    prompt = _build_analysis_prompt(text[:8000])
    response = client.chat.completions.create(
        model=deployment,
        messages=[
            {
                "role": "system",
                "content": "You are a document analysis assistant. Respond ONLY with valid JSON.",
            },
            {"role": "user", "content": prompt},
        ],
        temperature=0.1,
        max_tokens=500,
    )
    return _parse_openai_json(response.choices[0].message.content or "")


def _analyze_with_openai_rest(text: str, deployment: str) -> Dict:
    """Direct REST call to Azure OpenAI chat completions."""
    url = (
        f"{LANGUAGE_ENDPOINT}/openai/deployments/{deployment}"
        "/chat/completions?api-version=2024-10-21"
    )
    headers = {"api-key": LANGUAGE_API_KEY, "Content-Type": "application/json"}
    prompt = _build_analysis_prompt(text[:8000])
    body = {
        "messages": [
            {
                "role": "system",
                "content": "You are a document analysis assistant. Respond ONLY with valid JSON.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 500,
    }
    resp = requests.post(url, headers=headers, json=body, timeout=120)
    resp.raise_for_status()
    return _parse_openai_json(
        resp.json()["choices"][0]["message"]["content"]
    )


def _analyze_heuristic(text: str) -> Dict:
    """Keyword-based fallback when Azure OpenAI is not available."""
    lower = text.lower()

    # Document type
    if any(
        kw in lower
        for kw in ["transcript", "call", "agent:", "customer:", "representative"]
    ):
        doc_type = "Customer Support Transcript"
    elif any(kw in lower for kw in ["clinical", "patient", "diagnosis", "medication"]):
        doc_type = "Healthcare Clinical Notes"
    elif any(
        kw in lower for kw in ["loan", "kyc", "mortgage", "applicant", "credit score"]
    ):
        doc_type = "Finance KYC Document"
    elif any(
        kw in lower for kw in ["policy", "government", "regulation", "ministry"]
    ):
        doc_type = "Government Policy Record"
    else:
        doc_type = "General Document"

    # Problem type
    if any(kw in lower for kw in ["billing", "charge", "invoice", "payment"]):
        problem = "Billing Issue"
    elif any(kw in lower for kw in ["account", "login", "access", "password"]):
        problem = "Account Access"
    elif any(kw in lower for kw in ["technical", "error", "bug", "crash"]):
        problem = "Technical Issue"
    elif any(kw in lower for kw in ["refund", "return", "cancel"]):
        problem = "Refund/Cancellation"
    else:
        problem = "General Inquiry"

    # Resolution
    if any(
        kw in lower
        for kw in ["resolved", "fixed", "completed", "thank you for your help"]
    ):
        resolved = "Yes"
    elif any(kw in lower for kw in ["escalat", "unresolved", "pending", "follow up"]):
        resolved = "No"
    else:
        resolved = "N/A"

    # Summary (first ~200 chars)
    summary = text[:200].replace("\n", " ").strip()
    if len(text) > 200:
        summary += "..."

    return {
        "document_type": doc_type,
        "summary": summary,
        "problem_type": problem,
        "is_problem_resolved": resolved,
    }


def analyze_document_with_ai(text: str) -> Dict:
    """
    Use Azure OpenAI for document type / summary / problem / resolution.
    Falls back to heuristics if no deployment is available.
    """
    deployment = _discover_openai_deployment()

    if deployment and AzureOpenAI:
        try:
            return _analyze_with_openai_sdk(text, deployment)
        except Exception as e:
            warn(f"OpenAI SDK analysis failed ({e}), trying REST…")

    if deployment:
        try:
            return _analyze_with_openai_rest(text, deployment)
        except Exception as e:
            warn(f"OpenAI REST analysis failed ({e}), falling back to heuristics…")
    else:
        info("  No OpenAI deployment found — using heuristic analysis.")

    return _analyze_heuristic(text)


# ════════════════════════════════════════════════
#  STEP 3 — MAP PII → PURVIEW CLASSIFICATIONS
# ════════════════════════════════════════════════
def map_pii_to_classifications(pii_entities: List[Dict]) -> List[str]:
    """Deduplicate PII categories and map to Purview classification typeNames."""
    seen: set = set()
    classifications: List[str] = []
    for e in pii_entities:
        cat = e["category"]
        if cat in seen:
            continue
        seen.add(cat)
        purview_cls = PII_TO_PURVIEW_CLASSIFICATION.get(cat)
        if purview_cls:
            classifications.append(purview_cls)
    return sorted(set(classifications))


# ════════════════════════════════════════════════
#  STEP 4 — DETECT TYPEDEF & BUILD BUSINESS METADATA TAGS
# ════════════════════════════════════════════════
def detect_bm_typedef(text: str) -> Tuple[str, Dict[str, str]]:
    """Match document text to an existing business metadata typedef by keywords.
    Returns (typedef_name, attribute_schema)."""
    lower = text.lower()
    best_name = ""
    best_score = 0
    for bm_name, cfg in EXISTING_BM_TYPEDEFS.items():
        score = sum(1 for kw in cfg["keywords"] if kw in lower)
        if score > best_score:
            best_score = score
            best_name = bm_name
    if best_name:
        return best_name, EXISTING_BM_TYPEDEFS[best_name]["attributes"]
    # Fallback to the first one
    first = next(iter(EXISTING_BM_TYPEDEFS))
    return first, EXISTING_BM_TYPEDEFS[first]["attributes"]


def build_metadata_tags(
    pii_entities: List[Dict],
    sentiment: Dict,
    ai_analysis: Dict,
    key_phrases: List[str],
    bm_name: str,
    attr_schema: Dict[str, str],
) -> Dict[str, Any]:
    """Map AI analysis results into the existing typedef's attribute schema."""
    pii_cats = sorted(set(e["category"] for e in pii_entities))
    sentiment_label = sentiment.get("sentiment", "unknown")
    problem_type = ai_analysis.get("problem_type", "N/A")
    doc_type = ai_analysis.get("document_type", "Unknown")
    is_resolved = ai_analysis.get("is_problem_resolved", "N/A")
    summary = ai_analysis.get("summary", "")[:500]

    # Build a pool of AI-derived values keyed by likely attribute names
    ai_pool: Dict[str, Any] = {
        # Customer Support attributes
        "Intent": problem_type,
        "Sentiment": sentiment_label,
        "Resolution_Outcome": (
            "Issue Resolved" if is_resolved == "Yes"
            else "Issue Unresolved" if is_resolved == "No"
            else "N/A"
        ),
        "Escalation_Level": "N/A",
        "Contact_Channel": "Phone",
        "Call_Duration": "N/A",
        "First_Call_Resolution": is_resolved == "Yes",
        "Transfer_Occurred": False,
        "Follow_Up_Required": is_resolved != "Yes",
        # Banking attributes
        "Document_Type": doc_type,
        "Applicant_Type": "N/A",
        "Risk_Category": "N/A",
        "Credit_Score_Band": "N/A",
        "Loan_Status": "N/A",
        "KYC_Status": "N/A",
        "Property_Type": "N/A",
        "Interest_Type": "N/A",
        "Employment_Type": "N/A",
        "Sanctions_Check_Status": "N/A",
        "Repayment_Mode": "N/A",
        "Debt_to_Income_Band": "N/A",
        # Healthcare attributes
        "Department": "N/A",
        "Primary_Diagnosis": "N/A",
        "Secondary_Conditions": "N/A",
        "Risk_Level": "N/A",
        "Admission_Status": "N/A",
        "Discharge_Status": "N/A",
        "Medication_Class": "N/A",
        "Insurance_Type": "N/A",
        # Public Sector attributes
        "Budget_Category": "N/A",
        "Governance_Level": "N/A",
        "Regulatory_Framework": "N/A",
        "Mitigation_Strategy": "N/A",
        "KPI_Present": False,
        "Audit_Requirement": "N/A",
        "Public_Consultation_Included": False,
        "Procurement_Activity": "N/A",
        "Implementation_Status": "N/A",
    }

    # Only include attributes that exist in the target typedef schema
    tags: Dict[str, Any] = {}
    for attr_name, attr_type in attr_schema.items():
        value = ai_pool.get(attr_name)
        if value is None:
            value = False if attr_type == "boolean" else "N/A"
        if attr_type == "boolean":
            tags[attr_name] = bool(value)
        else:
            tags[attr_name] = str(value)
    return tags


# ════════════════════════════════════════════════
#  AUTH  (same pattern as other scripts)
# ════════════════════════════════════════════════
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


# ════════════════════════════════════════════════
#  PURVIEW — RESOLVE GUID
# ════════════════════════════════════════════════
def resolve_guid_by_fqdn(
    acct: str, fqdn: str, token: str
) -> Optional[Dict[str, str]]:
    """Search Purview for asset by qualifiedName (3 strategies)."""
    url = SEARCH_API.format(acct=acct)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    filename = fqdn.rstrip("/").rsplit("/", 1)[-1]

    strategies = [
        ("keyword", {"keywords": fqdn, "limit": 10, "offset": 0}),
        (
            "filter",
            {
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
            },
        ),
        ("filename", {"keywords": filename, "limit": 10, "offset": 0}),
    ]

    for name, body in strategies:
        resp = requests.post(url, headers=headers, json=body, timeout=60)
        if resp.status_code != 200:
            continue
        for item in resp.json().get("value", []):
            qn = (
                item.get("qualifiedName")
                or item.get("idProperties", {}).get("qualifiedName")
                or ""
            )
            if qn == fqdn or fqdn in qn:
                guid = item.get("id") or item.get("idProperties", {}).get("guid")
                etype = item.get("entityType") or item.get("objectType") or ""
                if guid:
                    return {
                        "guid": guid,
                        "qualifiedName": qn,
                        "typeName": etype,
                    }
    return None


# ════════════════════════════════════════════════
#  PURVIEW — ENTITY DETAILS
# ════════════════════════════════════════════════
def get_entity_details(acct: str, guid: str, token: str) -> Optional[Dict]:
    url = ENTITY_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        data = resp.json()
        return data.get("entity", data)
    return None


# ════════════════════════════════════════════════
#  PURVIEW — ENSURE TYPEDEF EXISTS
# ════════════════════════════════════════════════
def _build_typedef_payload(
    bm_name: str, attr_schema: Dict[str, str], description: str = ""
) -> Dict:
    """Build the POST body for creating a business metadata typedef."""
    attr_defs = []
    for attr_name, attr_type in attr_schema.items():
        ad: Dict[str, Any] = {
            "name": attr_name,
            "typeName": attr_type,
            "isOptional": True,
        }
        if attr_type == "string":
            ad["options"] = {"maxStrLength": "500"}
        attr_defs.append(ad)

    return {
        "businessMetadataDefs": [
            {
                "category": "BUSINESS_METADATA",
                "name": bm_name,
                "description": description or f"Business metadata for {bm_name}",
                "attributeDefs": attr_defs,
                "options": {
                    "applicableEntityTypes": json.dumps([
                        "Referenceable",
                        "fabric_lakehouse_path",
                        "azure_datalake_gen2_path",
                        "azure_datalake_gen2_resource_set",
                    ]),
                },
            }
        ]
    }


def ensure_typedef_exists(
    acct: str, bm_name: str, attr_schema: Dict[str, str], token: str
) -> bool:
    """Ensure the business metadata typedef exists with correct applicableEntityTypes.
    Deletes and recreates if the typedef exists but is misconfigured.
    Returns True if the typedef is available after this call."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    check_url = TYPEDEF_BY_NAME_API.format(acct=acct, name=bm_name)
    create_url = TYPEDEFS_API.format(acct=acct)

    # ── Check current state ──
    needs_create = False
    resp = requests.get(check_url, headers=headers, timeout=30)
    if resp.status_code == 200:
        try:
            body = resp.json()
            if body is not None:
                # Typedef exists — check applicableEntityTypes
                options = body.get("options") or {}
                applicable_raw = options.get("applicableEntityTypes", "")
                try:
                    applicable = json.loads(applicable_raw) if applicable_raw else []
                except (json.JSONDecodeError, TypeError):
                    applicable = []
                if "fabric_lakehouse_path" in applicable:
                    attr_defs = body.get("attributeDefs") or []
                    info(
                        f"  Typedef '{bm_name}' exists and is valid "
                        f"({len(attr_defs)} attributes, applicable to fabric_lakehouse_path)"
                    )
                    return True
                else:
                    info(
                        f"  Typedef '{bm_name}' exists but missing 'fabric_lakehouse_path' "
                        f"in applicableEntityTypes ({applicable}). Will delete and recreate."
                    )
                    # Delete the misconfigured typedef
                    r = requests.delete(check_url, headers=headers, timeout=60)
                    if r.status_code in (200, 204):
                        info(f"  Deleted existing typedef: {bm_name}")
                    else:
                        warn(f"  Could not delete {bm_name} ({r.status_code}): {r.text[:150]}")
                    info("  Waiting 5s for deletion to propagate…")
                    time.sleep(5)
                    needs_create = True
            else:
                # 200 with null body — doesn't actually exist but may be cached
                info(f"  Typedef '{bm_name}' returned null from GET — will create")
                needs_create = True
        except Exception:
            needs_create = True
    else:
        info(f"  Typedef '{bm_name}' not found (HTTP {resp.status_code}) — will create")
        needs_create = True

    if not needs_create:
        return True

    # ── Create typedef ──
    payload = _build_typedef_payload(bm_name, attr_schema)
    info(f"  Creating typedef '{bm_name}' with {len(attr_schema)} attributes…")
    resp = requests.post(create_url, headers=headers, json=payload, timeout=60)

    if resp.status_code == 409:
        # Already exists (race or stale cache) — delete and retry
        info(f"  409 Conflict — typedef exists. Deleting and recreating…")
        r = requests.delete(check_url, headers=headers, timeout=60)
        if r.status_code in (200, 204):
            info(f"  Deleted: {bm_name}")
        else:
            warn(f"  Delete returned {r.status_code}: {r.text[:150]}")
        info("  Waiting 5s for deletion to propagate…")
        time.sleep(5)
        resp = requests.post(create_url, headers=headers, json=payload, timeout=60)

    if resp.status_code in (200, 201):
        info(f"  ✓ Typedef '{bm_name}' created successfully")
        try:
            created = resp.json()
            for bmd in created.get("businessMetadataDefs", []):
                opts = bmd.get("options", {})
                info(f"    applicableEntityTypes: {opts.get('applicableEntityTypes', 'N/A')}")
                info(f"    attributeDefs count: {len(bmd.get('attributeDefs', []))}")
        except Exception:
            pass
    else:
        error(f"  ✗ Failed to create typedef ({resp.status_code}): {resp.text[:200]}")
        return False

    # Wait for propagation (Purview needs time to register new typedefs)
    #info("  Waiting 30s for typedef propagation…")
    #time.sleep(30)

    


# ════════════════════════════════════════════════
#  PURVIEW — APPLY BUSINESS METADATA
# ════════════════════════════════════════════════
def apply_business_metadata(
    acct: str,
    guid: str,
    bm_name: str,
    tags: Dict[str, str],
    token: str,
    max_retries: int = 5,
) -> Tuple[bool, str]:
    """POST /entity/guid/{guid}/businessmetadata/{bmName} with flat payload."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    api_tags = {k: str(v) for k, v in tags.items()}
    url = BIZ_META_API.format(acct=acct, guid=guid, bmName=bm_name)

    last_status = 0
    last_text = ""

    for attempt in range(1, max_retries + 1):
        # Approach 1 — named businessmetadata endpoint (correct API)
        resp = requests.post(url, headers=headers, json=api_tags, timeout=30)
        last_status = resp.status_code
        last_text = resp.text[:200]

        if resp.status_code in (200, 204):
            return True, f"Business metadata applied (POST /businessmetadata, attempt {attempt})"

        if resp.status_code == 404 and attempt < max_retries:
            wait = 15
            info(
                f"  Attempt {attempt}/{max_retries} returned 404. "
                f"Retrying in {wait}s…"
            )
            time.sleep(wait)
            continue

        info(f"  BM API returned {resp.status_code}: {resp.text[:200]}")
        break

    # Approach 2 — entity update with businessAttributes (fallback)
    info("  Trying entity update fallback…")
    entity = get_entity_details(acct, guid, token)
    if not entity:
        return False, f"Could not fetch entity details for {guid}"

    entity_url = ENTITY_BULK_API.format(acct=acct)
    entity_payload = {
        "entity": {
            "guid": guid,
            "typeName": entity.get("typeName", ""),
            "attributes": {
                "qualifiedName": entity.get("attributes", {}).get(
                    "qualifiedName", ""
                ),
            },
            "businessAttributes": {bm_name: api_tags},
        }
    }
    resp2 = requests.post(
        entity_url, headers=headers, json=entity_payload, timeout=30
    )
    if resp2.status_code in (200, 201, 204):
        return True, "Business metadata applied via entity update"

    return False, (
        f"All approaches failed. "
        f"BM API ({last_status}): {last_text}  |  "
        f"Entity ({resp2.status_code}): {resp2.text[:150]}"
    )


# ════════════════════════════════════════════════
#  PURVIEW — APPLY CLASSIFICATIONS
# ════════════════════════════════════════════════
def get_classifications(acct: str, guid: str, token: str) -> List[Dict]:
    url = CLASSIFICATIONS_API.format(acct=acct, guid=guid)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        data = resp.json()
        return data.get("list", data.get("classifications", []))
    return []


def apply_classifications(
    acct: str,
    guid: str,
    classification_names: List[str],
    token: str,
) -> List[Tuple[str, bool, str]]:
    """Apply multiple classifications, skipping those already present."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    existing = get_classifications(acct, guid, token)
    existing_names = {c.get("typeName", "") for c in existing}

    results: List[Tuple[str, bool, str]] = []
    for cls_name in classification_names:
        if cls_name in existing_names:
            results.append((cls_name, True, "already present"))
            continue

        # Approach 1 — POST /classifications
        url = CLASSIFICATIONS_API.format(acct=acct, guid=guid)
        resp = requests.post(
            url, headers=headers, json=[{"typeName": cls_name}], timeout=30
        )
        if resp.status_code in (200, 204):
            results.append((cls_name, True, "applied"))
            continue
        if resp.status_code == 409:
            results.append((cls_name, True, "already exists (409)"))
            continue

        # Approach 2 — entity update with classifications array
        entity = get_entity_details(acct, guid, token)
        if entity:
            entity_url = ENTITY_BULK_API.format(acct=acct)
            entity_payload = {
                "entity": {
                    "guid": guid,
                    "typeName": entity.get("typeName", ""),
                    "attributes": {
                        "qualifiedName": entity.get("attributes", {}).get(
                            "qualifiedName", ""
                        ),
                    },
                    "classifications": [{"typeName": cls_name}],
                }
            }
            resp2 = requests.post(
                entity_url, headers=headers, json=entity_payload, timeout=30
            )
            if resp2.status_code in (200, 201, 204):
                results.append((cls_name, True, "applied via entity update"))
                continue
            results.append(
                (
                    cls_name,
                    False,
                    f"failed ({resp.status_code}, entity: {resp2.status_code})",
                )
            )
        else:
            results.append((cls_name, False, f"failed ({resp.status_code})"))

    return results


# ════════════════════════════════════════════════
#  MAIN ORCHESTRATOR
# ════════════════════════════════════════════════
def run(
    pdf_path: str,
    fqdn: str,
    guid: Optional[str],
    dry_run: bool,
    bm_name_override: Optional[str],
) -> None:
    if not PURVIEW_ACCOUNT_NAME:
        raise RuntimeError("PURVIEW_ACCOUNT_NAME environment variable is required.")
    if not LANGUAGE_ENDPOINT or not LANGUAGE_API_KEY:
        raise RuntimeError(
            "AZURE_LANGUAGE_ENDPOINT and AZURE_LANGUAGE_API_KEY are required."
        )

    acct = PURVIEW_ACCOUNT_NAME

    # ── 1. Extract PDF text ─────────────────────
    step(f"Step 1 — Extracting text from PDF: {pdf_path}")
    text = extract_pdf_text(pdf_path)
    info(f"  Extracted {len(text):,} characters from {Path(pdf_path).name}")

    # ── 2a. PII detection ───────────────────────
    step("Step 2a — Detecting PII entities…")
    pii_entities = detect_pii(text)
    pii_categories = sorted(set(e["category"] for e in pii_entities))
    info(
        f"  Found {len(pii_entities)} PII entities across "
        f"{len(pii_categories)} categories: {pii_categories}"
    )
    for e in pii_entities[:10]:
        info(
            f"    [{e['category']}] \"{e['text'][:40]}\" "
            f"(confidence: {e['confidence']:.2f})"
        )
    if len(pii_entities) > 10:
        info(f"    … and {len(pii_entities) - 10} more")

    # ── 2b. Sentiment analysis ──────────────────
    step("Step 2b — Analyzing sentiment…")
    sentiment = analyze_sentiment(text)
    info(
        f"  Sentiment: {sentiment['sentiment']} "
        f"(positive={sentiment['positive']:.2f}, "
        f"negative={sentiment['negative']:.2f}, "
        f"neutral={sentiment['neutral']:.2f})"
    )

    # ── 2c. Key phrase extraction ───────────────
    step("Step 2c — Extracting key phrases…")
    key_phrases = extract_key_phrases(text)
    info(f"  Found {len(key_phrases)} key phrases: {key_phrases[:10]}")

    # ── 2d. AI document analysis ────────────────
    step("Step 2d — AI document analysis (type, summary, problem, resolution)…")
    ai_analysis = analyze_document_with_ai(text)
    info(f"  Document type:       {ai_analysis.get('document_type', 'N/A')}")
    summary_preview = ai_analysis.get("summary", "N/A")[:100]
    info(f"  Summary:             {summary_preview}…")
    info(f"  Problem type:        {ai_analysis.get('problem_type', 'N/A')}")
    info(f"  Is problem resolved: {ai_analysis.get('is_problem_resolved', 'N/A')}")

    # ── 3. Map PII → classifications ────────────
    step("Step 3 — Mapping PII categories to Purview classifications…")
    classifications = map_pii_to_classifications(pii_entities)
    info(f"  Classifications to apply ({len(classifications)}): {classifications}")

    # ── 4. Detect existing typedef & build tags ─
    step("Step 4 — Matching to existing business metadata typedef…")
    detected_bm, attr_schema = detect_bm_typedef(text)
    bm_name = bm_name_override or detected_bm
    info(f"  Matched typedef: {bm_name} ({len(attr_schema)} attributes)")
    tags = build_metadata_tags(pii_entities, sentiment, ai_analysis, key_phrases, bm_name, attr_schema)
    for k, v in tags.items():
        display_v = v[:80] + "…" if len(str(v)) > 80 else v
        info(f"    {k}: {display_v}")

    if dry_run:
        info("[DRY RUN] Would apply the above tags and classifications. Exiting.")
        return

    # ── Authenticate to Purview ─────────────────
    step("Authenticating to Purview…")
    cred, fallback = _build_credential()
    token = _get_token(PURVIEW_SCOPE, cred, fallback)
    info("Authentication successful.")

    # ── Resolve asset GUID ──────────────────────
    if not guid:
        step(f"Resolving asset GUID for FQDN:\n  {fqdn}")
        result = resolve_guid_by_fqdn(acct, fqdn, token)
        if not result:
            raise RuntimeError(f"Could not find asset in Purview: {fqdn}")
        guid = result["guid"]
        info(f"  GUID: {guid}")
        info(f"  Type: {result.get('typeName', 'N/A')}")
    else:
        info(f"Using provided GUID: {guid}")

    # Fetch entity details
    entity = get_entity_details(acct, guid, token)
    if entity:
        info(f"  Entity type:  {entity.get('typeName', 'N/A')}")
        info(
            f"  Display name: "
            f"{entity.get('attributes', {}).get('name', 'N/A')}"
        )

    # ── 4b. Ensure typedef exists in Purview ───
    step(f"Step 4b — Ensuring typedef '{bm_name}' exists in Purview…")
    typedef_ok = ensure_typedef_exists(acct, bm_name, attr_schema, token)
    if not typedef_ok:
        error(f"  Could not ensure typedef '{bm_name}'. Business metadata will likely fail.")

    # ── 5. Apply business metadata ──────────────
    step(f"Step 5 — Applying business metadata '{bm_name}' to asset {guid}…")
    ok, msg = apply_business_metadata(acct, guid, bm_name, tags, token)
    if ok:
        info(f"  ✓ {msg}")
    else:
        error(f"  ✗ {msg}")

    # ── 6. Apply classifications ────────────────
    step(
        f"Step 6 — Applying {len(classifications)} classification(s) "
        f"to asset {guid}…"
    )
    cls_results = apply_classifications(acct, guid, classifications, token)
    for cls_name, ok, msg in cls_results:
        prefix = "✓" if ok else "✗"
        info(f"    {prefix} {cls_name}: {msg}")

    # ── Summary ─────────────────────────────────
    step("═══ SCAN & TAG COMPLETE ═══")
    info(f"  PDF analyzed:       {Path(pdf_path).name}")
    info(f"  Asset GUID:         {guid}")
    info(f"  Document type:      {ai_analysis.get('document_type', 'N/A')}")
    info(f"  Sentiment:          {sentiment['sentiment']}")
    info(f"  PII entities found: {len(pii_entities)}")
    info(f"  Classifications:    {len(classifications)} applied")
    info(f"  Business metadata:  {len(tags)} attributes under '{bm_name}'")


# ════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════
def main():
    parser = argparse.ArgumentParser(
        description=(
            "Smart Scan & Tag — AI-powered PDF analysis → "
            "Purview metadata & classification pipeline."
        )
    )
    parser.add_argument(
        "--pdf",
        default=DEFAULT_PDF,
        help=f"Path to the local PDF file. Default: {DEFAULT_PDF}",
    )
    parser.add_argument(
        "--fqdn",
        default=DEFAULT_FQDN,
        help="Purview asset qualifiedName (FQDN).",
    )
    parser.add_argument(
        "--guid",
        default=None,
        help="Asset GUID (skips FQDN lookup).",
    )
    parser.add_argument(
        "--bm-name",
        default=None,
        help="Override business metadata typedef name (auto-detected if omitted).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Analyze the document but don't write to Purview.",
    )
    args = parser.parse_args()

    try:
        run(
            pdf_path=args.pdf,
            fqdn=args.fqdn,
            guid=args.guid,
            dry_run=args.dry_run,
            bm_name_override=args.bm_name,
        )
    except Exception as e:
        error(str(e))
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
