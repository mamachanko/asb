import runpy
from pathlib import Path

import pytest

prior_run = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts" / "main_ci_coverage.py")
)["prior_run"]

LANDED = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
PR = {
    "number": 19,
    "merged_at": "2026-12-13T10:00:00Z",
    "merge_commit_sha": LANDED,
    "base": {"ref": "main"},
    "head": {"sha": HEAD},
}


MARKER = f"Validated PR #19 Git tree {TREE}"
SUCCESS = {"event": "pull_request", "head_sha": HEAD, "conclusion": "success"}


@pytest.mark.parametrize("event", [{}, {"action": "edited", "pull_request": PR}])
@pytest.mark.parametrize(
    "job, result, step, marker, expected",
    [
        ("Required checks", "success", "success", MARKER, 70),
        (
            "Required checks",
            "success",
            "success",
            f"Validated PR #19 Git tree {HEAD}",
            None,
        ),
        (
            "Required checks",
            "success",
            "success",
            f"Validated PR #91 Git tree {TREE}",
            None,
        ),
        ("Required checks", "success", "skipped", MARKER, None),
        ("Required checks", "cancelled", "success", MARKER, None),
        ("Other", "success", "success", MARKER, None),
    ],
)
def test_only_full_success_for_this_pr_and_tree_counts(
    event, job, result, step, marker, expected
):
    def get(path, params=None):
        if path == f"commits/{LANDED}/pulls":
            assert not event
            return [PR]
        if path == "actions/workflows/ci.yml/runs":
            assert params["head_sha"] == HEAD
            assert params["event"] == "pull_request"
            assert params["status"] == "success"
            return {
                "workflow_runs": [
                    {"id": 71, "run_attempt": 1, **SUCCESS},
                    {"id": 70, "run_attempt": 2, **SUCCESS},
                ]
            }
        if path == "actions/runs/71/attempts/1/jobs":
            return {
                "jobs": [
                    {"name": "Required checks", "conclusion": "success", "steps": []}
                ]
            }
        assert path == "actions/runs/70/attempts/2/jobs"
        return {
            "jobs": [
                {
                    "name": job,
                    "conclusion": result,
                    "steps": [{"name": marker, "conclusion": step}],
                }
            ]
        }

    assert prior_run(get, event, LANDED, TREE) == expected


@pytest.mark.parametrize(
    "prs",
    [
        [],
        [dict(PR, merged_at=None)],
        [dict(PR, merge_commit_sha=HEAD)],
        [dict(PR, base={"ref": "other"})],
    ],
)
def test_push_without_matching_merge_runs_full_ci(prs):
    def get(path):
        assert path == f"commits/{LANDED}/pulls"
        return prs

    assert prior_run(get, {}, LANDED, TREE) is None


@pytest.mark.parametrize("action", ["opened", "synchronize", "reopened", "edited"])
def test_new_code_and_retargeting_always_run_full_ci(action):
    event = {"action": action, "pull_request": PR}
    if action == "edited":
        event["changes"] = {"base": {"ref": {"from": "other"}}}
    assert prior_run(pytest.fail, event, LANDED, TREE) is None


@pytest.mark.parametrize(
    "run",
    [
        dict(SUCCESS, event="push"),
        dict(SUCCESS, head_sha=LANDED),
        dict(SUCCESS, conclusion="failure"),
        dict(SUCCESS, conclusion=None),
        {},
    ],
)
def test_unverified_runs_never_supply_evidence(run):
    def get(path, params=None):
        assert path == "actions/workflows/ci.yml/runs"
        return {"workflow_runs": [{"id": 70, "run_attempt": 1, **run}]}

    event = {"action": "edited", "pull_request": PR}
    assert prior_run(get, event, LANDED, TREE) is None
