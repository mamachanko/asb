"""Find a successful PR check that recorded the exact Git tree under test."""

import json
import os
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def merged_pr(get, landed_sha):
    pull_requests = get(f"commits/{landed_sha}/pulls")
    return next(
        (
            pr
            for pr in pull_requests
            if pr["merged_at"]
            and pr["merge_commit_sha"] == landed_sha
            and pr["base"]["ref"] == "main"
        ),
        None,
    )


def find_successful_pr_run(get, pull_request, tree):
    if pull_request is None:
        return None

    expected_step = f"Validated PR #{pull_request['number']} Git tree {tree}"
    query = {
        "event": "pull_request",
        "head_sha": pull_request["head"]["sha"],
        "status": "success",
        "per_page": 10,
    }
    runs = get("actions/workflows/ci.yml/runs", query)["workflow_runs"]
    for run in runs:
        if (
            run.get("event") != "pull_request"
            or run.get("head_sha") != query["head_sha"]
            or run.get("conclusion") != "success"
        ):
            continue
        run_id, attempt = run["id"], run["run_attempt"]
        jobs = get(f"actions/runs/{run_id}/attempts/{attempt}/jobs")["jobs"]
        for job in jobs:
            if job["name"] != "Required checks" or job["conclusion"] != "success":
                continue
            if any(
                step["name"] == expected_step and step["conclusion"] == "success"
                for step in job["steps"]
            ):
                return run_id
    return None


def github_get(path, params=None):
    repo_url = f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}"
    url = f"{repo_url}/{path}"
    if params:
        url += f"?{urlencode(params)}"
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
        },
    )
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def prior_run(get, event, sha, tree):
    if "pull_request" in event:
        if event["action"] != "edited" or "base" in event.get("changes", {}):
            return None
        pr = event["pull_request"]
    else:
        pr = merged_pr(get, sha)
    return find_successful_pr_run(get, pr, tree)


def main(tree):
    try:
        with open(os.environ["GITHUB_EVENT_PATH"]) as payload:
            event = json.load(payload)
        run_id = prior_run(github_get, event, os.environ["GITHUB_SHA"], tree)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not verify prior PR checks. Running full CI. {error}")
        return 1
    if run_id is None:
        print("No successful PR check recorded this Git tree. Running full CI.")
        return 1
    print(f"PR CI run {run_id} validated this Git tree.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
