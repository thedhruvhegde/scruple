"""The API deploy workflow (.github/workflows/api-deploy.yml): manual only, actions pinned
to SHAs, least privilege, the image pushed to GHCR, a deploy only when the Render hook
secret is set (a clear error otherwise), and the smoke test run after the deploy. Its
gate scripts are run here with bash, offline."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ENGINE = REPO / "engine"
WORKFLOW = REPO / ".github" / "workflows" / "api-deploy.yml"


@pytest.fixture(scope="module")
def wf() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    return data


def _on(wf: dict[str, Any]) -> dict[str, Any]:
    raw: dict[Any, Any] = wf
    on = raw.get("on", raw.get(True))  # PyYAML reads a bare `on` key as True
    assert isinstance(on, dict)
    return on


def _steps(wf: dict[str, Any], job: str) -> list[dict[str, Any]]:
    steps = wf["jobs"][job]["steps"]
    assert isinstance(steps, list)
    return steps


def _step(wf: dict[str, Any], job: str, name: str) -> dict[str, Any]:
    return next(s for s in _steps(wf, job) if s.get("name") == name)


def test_manual_only(wf: dict[str, Any]) -> None:
    on = _on(wf)
    assert set(on) == {"workflow_dispatch"}
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["deploy"]["type"] == "boolean" and inputs["deploy"]["default"] is True
    assert inputs["api_url"]["default"] == "https://api.scrumple.org"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_every_action_is_pinned_to_a_commit_sha(wf: dict[str, Any]) -> None:
    uses = [s["uses"] for job in wf["jobs"] for s in _steps(wf, job) if "uses" in s]
    assert uses, "no actions at all?"
    for u in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}", u), u
    raw = WORKFLOW.read_text()
    assert all(re.search(rf"{re.escape(u)} # v\d", raw) for u in uses)  # tag kept for readers


def test_least_privilege(wf: dict[str, Any]) -> None:
    assert wf["permissions"] == {"contents": "read"}
    assert wf["jobs"]["image"]["permissions"] == {"contents": "read", "packages": "write"}
    assert "permissions" not in wf["jobs"]["deploy"]  # inherits read only
    for job in wf["jobs"]:
        for s in _steps(wf, job):
            if s.get("uses", "").startswith("actions/checkout@"):
                assert s["with"]["persist-credentials"] is False


def test_jobs_run_in_order_and_deploy_is_optional(wf: dict[str, Any]) -> None:
    jobs = wf["jobs"]
    assert jobs["image"]["needs"] == "check" and jobs["deploy"]["needs"] == "image"
    assert jobs["deploy"]["if"] == "${{ inputs.deploy }}"
    assert jobs["deploy"]["environment"]["name"] == "production"


def test_check_job_runs_tests_that_exist(wf: dict[str, Any]) -> None:
    run = _step(wf, "check", "Deploy-facing tests")["run"]
    files = re.findall(r"tests/\S+\.py", run)
    assert "tests/test_api_deploy_workflow.py" in files
    for f in files:
        assert (ENGINE / f).is_file(), f


def test_image_is_built_from_the_engine_dockerfile_and_pushed_to_ghcr(wf: dict[str, Any]) -> None:
    assert wf["env"]["IMAGE"] == "ghcr.io/${{ github.repository_owner }}/scruple-engine"
    build = _step(wf, "image", "Build")
    assert build["working-directory"] == "engine" and (ENGINE / "Dockerfile").is_file()
    assert "BUILD_COMMIT=${GITHUB_SHA}" in build["run"]
    push = _step(wf, "image", "Push")["run"]
    assert 'docker push "${IMAGE}:api-${GITHUB_SHA}"' in push
    assert "RepoDigests" in push and "ref=" in push
    login = _step(wf, "image", "Log in to GHCR")
    assert "--password-stdin" in login["run"] and "secrets.GITHUB_TOKEN" in login["env"]["TOKEN"]
    probe = _step(wf, "image", "Container answers /healthz before it is pushed")["run"]
    assert "--read-only" in probe and "/healthz" in probe and "/readyz" in probe


def _bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-e", "-c", script],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_without_the_hook_secret_the_deploy_stops_with_a_clear_error(wf: dict[str, Any]) -> None:
    gate = _step(wf, "deploy", "Deploy hook configured?")
    assert gate["env"]["HOOK"] == "${{ secrets.RENDER_DEPLOY_HOOK_URL }}"
    out = _bash(gate["run"], {"HOOK": "", "REF": "ghcr.io/o/scruple-engine@sha256:abc"})
    assert out.returncode == 1
    assert "::error" in out.stdout and "RENDER_DEPLOY_HOOK_URL is not set" in out.stdout
    assert "ghcr.io/o/scruple-engine@sha256:abc" in out.stdout  # says what was pushed
    ok = _bash(gate["run"], {"HOOK": "https://api.render.com/deploy/srv-x?key=y", "REF": "r"})
    assert ok.returncode == 0 and "srv-x" not in ok.stdout  # never echoes the hook


def test_deploy_hook_gets_the_pushed_digest_url_encoded(wf: dict[str, Any]) -> None:
    run = _step(wf, "deploy", "Ask Render to run this image")["run"]
    assert "imgURL=" in run and "urllib.parse.quote" in run
    assert (
        "needs.image.outputs.ref"
        in _step(wf, "deploy", "Ask Render to run this image")["env"]["REF"]
    )
    assert 'echo "$HOOK"' not in WORKFLOW.read_text() and "echo $HOOK" not in WORKFLOW.read_text()


def test_waits_for_this_commit_then_smoke_tests(wf: dict[str, Any]) -> None:
    names = [s.get("name") for s in _steps(wf, "deploy")]
    assert names.index("Wait for the new version") < names.index("Smoke test")
    smoke = _step(wf, "deploy", "Smoke test")
    assert smoke["env"]["SCRUMPLE_ADMIN_KEY"] == "${{ secrets.SCRUMPLE_SMOKE_ADMIN_KEY }}"
    assert "engine/scripts/smoke_api.py" in smoke["run"]
    assert (ENGINE / "scripts" / "smoke_api.py").is_file()
    assert '--expect-commit "$GITHUB_SHA"' in smoke["run"]
    assert "/version" in _step(wf, "deploy", "Wait for the new version")["run"]


def test_secrets_are_only_read_through_env(wf: dict[str, Any]) -> None:
    for job in wf["jobs"]:
        for s in _steps(wf, job):
            assert "secrets." not in s.get("run", ""), s.get("name")
