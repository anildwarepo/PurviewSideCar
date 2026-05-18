#!/usr/bin/env python3
"""
List all Microsoft Purview workflows and retrieve per-step timestamps
for every workflow run.

Usage:
    # List all workflows and their recent runs with step timestamps
    python list_workflow_runs.py

    # Filter to a specific workflow by name
    python list_workflow_runs.py --workflow-name "Data Access Request Workflow"

    # Filter to a specific workflow run
    python list_workflow_runs.py --run-id 7637f7e6-74bd-4a74-a3a5-b231d7421033

    # List ALL runs across all users (requires Workflow Admin role)
    python list_workflow_runs.py --admin

    # Limit how many runs per workflow (default: 50)
    python list_workflow_runs.py --max-runs 10

    # Output as JSON
    python list_workflow_runs.py --json

Required env vars (via .env or environment):
    PURVIEW_ACCOUNT_NAME   –  e.g. "myaccount" → myaccount.purview.azure.com
    Optional: AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET

Notes:
    By default the workflow runs API only returns runs belonging to the
    authenticated caller. To see runs from all users pass --admin (the
    identity must have the Workflow Admin role in Microsoft Purview).
    When using a service principal, make sure it is either the workflow
    requestor or has Workflow Admin permissions.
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
API_VERSION = "2023-10-01-preview"


def get_token(prefer_interactive: bool = False) -> str:
    """Acquire a Purview bearer token.

    When prefer_interactive is True (or SP env vars are absent), use
    DefaultAzureCredential which picks up az login / managed identity.
    Otherwise use ClientSecretCredential from .env.
    """
    if not prefer_interactive and AZURE_TENANT_ID and AZURE_CLIENT_ID and AZURE_CLIENT_SECRET:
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


def _base_url() -> str:
    return f"https://{PURVIEW_ACCOUNT_NAME}.purview.azure.com/workflow"


# -----------------------------
# API helpers
# -----------------------------
def list_workflows(token: str) -> list:
    """List all workflow definitions."""
    url = f"{_base_url()}/workflows?api-version={API_VERSION}"
    results = []
    while url:
        resp = requests.get(url, headers=_headers(token), timeout=60)
        if resp.status_code >= 400:
            error(f"List workflows failed: {resp.status_code} {resp.text}")
            resp.raise_for_status()
        body = resp.json()
        results.extend(body.get("value", []))
        url = body.get("nextLink")
    return results


def list_workflow_runs(
    token: str,
    workflow_id: str = None,
    max_runs: int = 50,
    admin: bool = False,
) -> list:
    """List workflow runs, optionally filtered by workflow ID.

    By default returns only runs owned by the authenticated caller.
    Pass admin=True to use viewMode=admin (requires Workflow Admin role).
    """
    url = f"{_base_url()}/workflowruns?api-version={API_VERSION}&maxpagesize={max_runs}"
    if admin:
        url += "&viewMode=admin"
    if workflow_id:
        url += f"&workflowId={workflow_id}"
    results = []
    while url and len(results) < max_runs:
        resp = requests.get(url, headers=_headers(token), timeout=60)
        if resp.status_code == 403:
            body = resp.json() if resp.text else {}
            code = body.get("error", {}).get("code", "")
            if "UserDoNotHavePermission" in code:
                error(
                    "The authenticated identity does not have permission to "
                    "list all workflow runs. Assign the Workflow Admin role "
                    "in Microsoft Purview, or authenticate as the workflow "
                    "requestor (e.g. via 'az login')."
                )
            else:
                error(f"List runs failed: {resp.status_code} {resp.text}")
            resp.raise_for_status()
        if resp.status_code >= 400:
            error(f"List runs failed: {resp.status_code} {resp.text}")
            resp.raise_for_status()
        body = resp.json()
        results.extend(body.get("value", []))
        url = body.get("nextLink")
    return results[:max_runs]


def get_workflow_run(token: str, run_id: str) -> dict:
    """Get a single workflow run by ID."""
    url = f"{_base_url()}/workflowruns/{run_id}?api-version={API_VERSION}"
    resp = requests.get(url, headers=_headers(token), timeout=60)
    if resp.status_code == 403:
        body = resp.json() if resp.text else {}
        code = body.get("error", {}).get("code", "")
        if "UserIsNotRequestor" in code:
            error(
                f"The authenticated identity is not the requestor of run "
                f"{run_id}. Authenticate as the original requestor (e.g. "
                f"via 'az login'), or use --admin with Workflow Admin role."
            )
        else:
            error(f"Get run {run_id} failed: {resp.status_code} {resp.text}")
        resp.raise_for_status()
    if resp.status_code == 404:
        body = resp.json() if resp.text else {}
        code = body.get("error", {}).get("code", "")
        if "WorkflowRunNotFound" in code:
            error(
                f"Run {run_id} not found. Make sure this is a workflow "
                f"*run* ID, not a workflow *definition* ID. Use "
                f"'--workflow-name' to list runs for a workflow."
            )
        else:
            error(f"Get run {run_id} failed: {resp.status_code} {resp.text}")
        resp.raise_for_status()
    if resp.status_code >= 400:
        error(f"Get run {run_id} failed: {resp.status_code} {resp.text}")
        resp.raise_for_status()
    return resp.json()


def list_workflow_tasks(token: str, run_id: str, admin: bool = False) -> list:
    """List all tasks (steps) for a workflow run with their timestamps."""
    url = f"{_base_url()}/workflowtasks?workflowRunId={run_id}&api-version={API_VERSION}"
    if admin:
        url += "&viewMode=admin"
    results = []
    while url:
        resp = requests.get(url, headers=_headers(token), timeout=60)
        if resp.status_code == 400:
            body = resp.json() if resp.text else {}
            code = body.get("error", {}).get("code", "")
            msg = body.get("error", {}).get("message", "")
            if "UsersNotFound" in code:
                warn(
                    f"Cannot retrieve task details for run {run_id}: "
                    f"the SP is not recognised as a Purview user. "
                    f"Run-level timestamps are still shown."
                )
                return results
            warn(f"List tasks for run {run_id}: {resp.status_code} {msg}")
            return results
        if resp.status_code >= 400:
            error(f"List tasks for run {run_id} failed: {resp.status_code} {resp.text}")
            resp.raise_for_status()
        body = resp.json()
        results.extend(body.get("value", []))
        url = body.get("nextLink")
    return results


# -----------------------------
# Display helpers
# -----------------------------
def _fmt_ts(ts: str | None) -> str:
    """Format an ISO timestamp for display, or return '-' if absent."""
    if not ts:
        return "-"
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, AttributeError):
        return ts


def _duration(start: str | None, end: str | None) -> str:
    """Compute human-readable duration between two ISO timestamps."""
    if not start or not end:
        return "-"
    try:
        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
        delta = e - s
        total_secs = int(delta.total_seconds())
        if total_secs < 60:
            return f"{total_secs}s"
        mins, secs = divmod(total_secs, 60)
        if mins < 60:
            return f"{mins}m {secs}s"
        hours, mins = divmod(mins, 60)
        return f"{hours}h {mins}m {secs}s"
    except (ValueError, AttributeError):
        return "-"


def print_run_details(run: dict, tasks: list, indent: str = "  ") -> None:
    """Print a workflow run and its step timestamps."""
    run_id = run.get("id", "unknown")
    status = run.get("status", "unknown")
    start = run.get("startTime")
    end = run.get("endTime")
    requestor = run.get("requestor", "unknown")

    print(f"\n{indent}Run ID:    {run_id}")
    print(f"{indent}Status:    {status}")
    print(f"{indent}Requestor: {requestor}")
    print(f"{indent}Started:   {_fmt_ts(start)}")
    print(f"{indent}Ended:     {_fmt_ts(end)}")
    print(f"{indent}Duration:  {_duration(start, end)}")

    if tasks:
        print(f"{indent}Steps:")
        # Sort by creation time
        sorted_tasks = sorted(tasks, key=lambda t: t.get("createdTime", ""))
        for i, task in enumerate(sorted_tasks, 1):
            title = task.get("title", task.get("type", "unknown"))
            t_status = task.get("status", "unknown")
            created = task.get("createdTime")
            completed = task.get("completedTime")
            updated = task.get("lastUpdateTime")
            print(f"{indent}  {i}. {title}")
            print(f"{indent}       Status:    {t_status}")
            print(f"{indent}       Created:   {_fmt_ts(created)}")
            print(f"{indent}       Updated:   {_fmt_ts(updated)}")
            print(f"{indent}       Completed: {_fmt_ts(completed)}")
            print(f"{indent}       Duration:  {_duration(created, completed)}")
    else:
        print(f"{indent}  (no task details available)")


def build_json_output(workflows: list, runs_by_workflow: dict, tasks_by_run: dict) -> list:
    """Build a JSON-serialisable summary."""
    output = []
    for wf in workflows:
        wf_id = wf.get("id")
        wf_entry = {
            "workflowId": wf_id,
            "workflowName": wf.get("name", "unknown"),
            "description": wf.get("description", ""),
            "runs": [],
        }
        for run in runs_by_workflow.get(wf_id, []):
            run_id = run.get("id")
            run_entry = {
                "runId": run_id,
                "status": run.get("status"),
                "requestor": run.get("requestor"),
                "startTime": run.get("startTime"),
                "endTime": run.get("endTime"),
                "steps": [],
            }
            for task in sorted(
                tasks_by_run.get(run_id, []),
                key=lambda t: t.get("createdTime", ""),
            ):
                run_entry["steps"].append({
                    "title": task.get("title", task.get("type", "unknown")),
                    "type": task.get("type"),
                    "status": task.get("status"),
                    "createdTime": task.get("createdTime"),
                    "lastUpdateTime": task.get("lastUpdateTime"),
                    "completedTime": task.get("completedTime"),
                })
            wf_entry["runs"].append(run_entry)
        output.append(wf_entry)
    return output


# -----------------------------
# Main
# -----------------------------
def main() -> int:
    parser = argparse.ArgumentParser(
        description="List Purview workflows and per-step timestamps for each run.",
    )
    parser.add_argument(
        "--workflow-name",
        help="Filter to workflows whose name contains this string (case-insensitive).",
    )
    parser.add_argument(
        "--run-id",
        help="Show details for a single workflow run ID.",
    )
    parser.add_argument(
        "--max-runs",
        type=int,
        default=50,
        help="Maximum number of runs to retrieve per workflow (default: 50).",
    )
    parser.add_argument(
        "--admin",
        action="store_true",
        help="Use admin view to list runs from all users (requires Workflow Admin role).",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Authenticate via az login / browser instead of service principal from .env.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output results as JSON.",
    )
    args = parser.parse_args()

    if not PURVIEW_ACCOUNT_NAME:
        error("PURVIEW_ACCOUNT_NAME is not set in .env or environment.")
        return 1

    # Authenticate
    use_interactive = args.interactive or args.admin
    step(f"Acquiring access token ({'interactive/az login' if use_interactive else 'service principal'}) …")
    try:
        token = get_token(prefer_interactive=use_interactive)
    except Exception as exc:
        error(f"Authentication failed: {exc}")
        return 1
    info("Token acquired.")

    # --- Single run mode ---
    if args.run_id:
        step(f"Fetching workflow run {args.run_id} …")
        run = get_workflow_run(token, args.run_id)
        tasks = list_workflow_tasks(token, args.run_id, admin=args.admin)
        if args.json_output:
            print(json.dumps({"run": run, "tasks": tasks}, indent=2, default=str))
        else:
            print_run_details(run, tasks, indent="")
        return 0

    # --- Full listing mode ---
    step("Listing workflows …")
    workflows = list_workflows(token)
    info(f"Found {len(workflows)} workflow(s).")

    if args.workflow_name:
        name_filter = args.workflow_name.lower()
        workflows = [w for w in workflows if name_filter in w.get("name", "").lower()]
        info(f"Filtered to {len(workflows)} workflow(s) matching '{args.workflow_name}'.")

    if not workflows:
        warn("No workflows found.")
        return 0

    runs_by_workflow: dict[str, list] = {}
    tasks_by_run: dict[str, list] = {}

    for wf in workflows:
        wf_id = wf.get("id")
        wf_name = wf.get("name", "unknown")
        step(f"Fetching runs for workflow '{wf_name}' ({wf_id}) …")
        runs = list_workflow_runs(
            token, workflow_id=wf_id, max_runs=args.max_runs, admin=args.admin,
        )
        runs_by_workflow[wf_id] = runs
        info(f"  {len(runs)} run(s) found.")
        if len(runs) == 0 and not args.admin:
            warn(
                "  No runs returned. The API only shows runs for the "
                "authenticated caller. Try --admin or authenticate as "
                "the workflow requestor via 'az login'."
            )

        for run in runs:
            run_id = run.get("id")
            tasks = list_workflow_tasks(token, run_id, admin=args.admin)
            tasks_by_run[run_id] = tasks

    # Output
    if args.json_output:
        output = build_json_output(workflows, runs_by_workflow, tasks_by_run)
        print(json.dumps(output, indent=2, default=str))
    else:
        for wf in workflows:
            wf_id = wf.get("id")
            wf_name = wf.get("name", "unknown")
            wf_desc = wf.get("description", "")
            print(f"\n{'='*72}")
            print(f"Workflow: {wf_name}")
            print(f"ID:       {wf_id}")
            if wf_desc:
                print(f"Desc:     {wf_desc}")

            runs = runs_by_workflow.get(wf_id, [])
            if not runs:
                print("  (no runs)")
                continue

            for run in runs:
                run_id = run.get("id")
                tasks = tasks_by_run.get(run_id, [])
                print_run_details(run, tasks)

    info("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
