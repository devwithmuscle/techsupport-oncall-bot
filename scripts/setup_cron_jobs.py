#!/usr/bin/env python3
"""
Creates the two cron-job.org jobs that punctually trigger this bot.

GitHub's own `schedule` trigger is best-effort and can fire hours late or
not at all (see README). These jobs call GitHub's workflow_dispatch API
instead, which runs essentially immediately.

Usage:

    export CRONJOB_API_KEY=...   # cron-job.org -> Settings -> API
    export GITHUB_PAT=...        # fine-grained PAT, Actions: read & write

    python3 scripts/setup_cron_jobs.py --dry-run   # inspect first
    python3 scripts/setup_cron_jobs.py             # actually create them

Safe to re-run: it lists existing jobs first and skips any whose title
already exists, so you can't accidentally end up with duplicate triggers
posting twice.

Note the request body deliberately sends no "inputs", so the workflow's
`force` input stays false and each run still respects the due and
duplicate checks. Never add force here - it would repost every trigger.
"""
import argparse
import json
import os
import sys
import time

import requests

API = "https://api.cron-job.org"
REPO = "devwithmuscle/techsupport-oncall-bot"
TIMEZONE = "Asia/Beirut"

MONDAY, FRIDAY = 1, 5
EVERY = [-1]
POST = 1

JOBS = [
    {
        "title": "oncall-bot: weekly on-call post (Mon 07:00)",
        "workflow": "oncall.yml",
        "wday": MONDAY,
        "hour": 7,
    },
    {
        "title": "oncall-bot: upcoming on-call reminder DM (Fri 08:00)",
        "workflow": "oncall-reminder.yml",
        "wday": FRIDAY,
        "hour": 8,
    },
]


def build_payload(spec, github_pat):
    return {
        "job": {
            "url": f"https://api.github.com/repos/{REPO}/actions/workflows/{spec['workflow']}/dispatches",
            "title": spec["title"],
            "enabled": True,
            "saveResponses": True,
            "requestMethod": POST,
            "requestTimeout": 30,
            "schedule": {
                "timezone": TIMEZONE,
                "expiresAt": 0,
                "hours": [spec["hour"]],
                "minutes": [0],
                "mdays": EVERY,
                "months": EVERY,
                "wdays": [spec["wday"]],
            },
            "extendedData": {
                "headers": {
                    "Authorization": f"Bearer {github_pat}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "cron-job.org",
                },
                # No "inputs" - see module docstring.
                "body": json.dumps({"ref": "main"}),
            },
        }
    }


def existing_titles(api_key):
    resp = requests.get(
        f"{API}/jobs",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    if resp.status_code != 200:
        sys.exit(f"Could not list existing jobs ({resp.status_code}): {resp.text}")
    return {job.get("title") for job in resp.json().get("jobs", [])}


def create(api_key, payload, attempts=5):
    """
    Creates one job, retrying on 429. cron-job.org rate-limits back-to-back
    creates, so creating both jobs in one run reliably rate-limited the
    second one - retrying with a widening delay is enough to get through.
    """
    delay = 15
    for attempt in range(1, attempts + 1):
        resp = requests.put(
            f"{API}/jobs",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=30,
        )
        if resp.status_code in (200, 201):
            return resp.json().get("jobId")
        if resp.status_code == 429 and attempt < attempts:
            wait = int(resp.headers.get("Retry-After", delay))
            print(f"  rate limited (429), retrying in {wait}s "
                  f"[attempt {attempt}/{attempts}]")
            time.sleep(wait)
            delay *= 2
            continue
        sys.exit(f"Failed to create job ({resp.status_code}): {resp.text}")
    sys.exit("Gave up after repeated rate limiting - re-run in a few minutes "
             "(already-created jobs are skipped automatically).")


def redact(payload):
    """Same payload with the GitHub token masked, for printing."""
    shown = json.loads(json.dumps(payload))
    headers = shown["job"]["extendedData"]["headers"]
    headers["Authorization"] = "Bearer <GITHUB_PAT>"
    return shown


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be created (token redacted) without calling the API",
    )
    args = parser.parse_args()

    github_pat = os.environ.get("GITHUB_PAT")
    if not github_pat:
        sys.exit("GITHUB_PAT is not set. See the module docstring.")

    if args.dry_run:
        for spec in JOBS:
            print(json.dumps(redact(build_payload(spec, github_pat)), indent=2))
        print("\nDry run - nothing was created.")
        return

    api_key = os.environ.get("CRONJOB_API_KEY")
    if not api_key:
        sys.exit("CRONJOB_API_KEY is not set. See the module docstring.")

    already = existing_titles(api_key)
    created_any = False
    for spec in JOBS:
        if spec["title"] in already:
            print(f"SKIP (already exists): {spec['title']}")
            continue
        # Space out creates - cron-job.org rate-limits them, and hitting the
        # limit is slower to recover from than just pausing between jobs.
        if created_any:
            time.sleep(15)
        job_id = create(api_key, build_payload(spec, github_pat))
        print(f"CREATED jobId={job_id}: {spec['title']}")
        created_any = True

    print(
        "\nDone. Verify in the Actions tab that a run with event "
        "'workflow_dispatch' appears at the next scheduled time."
    )


if __name__ == "__main__":
    main()
