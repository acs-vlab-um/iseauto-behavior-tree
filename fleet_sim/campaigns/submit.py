"""Submit campaign definitions (campaigns/*.json) to the orchestrator.

    python campaigns/submit.py campaigns/0*.json          # create campaigns, jobs are queued
    python campaigns/submit.py --dry-run campaigns/*.json # only show what would be submitted

Campaigns are queued in the order given (the queue is FIFO). Uses only the standard library.
A campaign whose id already exists is skipped.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = os.environ.get("ORCHESTRATOR_URL", "http://localhost:8000")


def post(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    failed = False
    for path in a.files:
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
        if a.dry_run:
            print(f"{path}: {body['id']} ({body['generator']['type']})")
            continue
        status, resp = post("/campaigns", body)
        if status == 409:
            print(f"{body['id']}: already exists, skipped")
        elif status >= 300:
            print(f"{body['id']}: HTTP {status}: {resp}", file=sys.stderr)
            failed = True
        else:
            print(f"{body['id']}: {resp.get('jobs', resp)} jobs queued")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
