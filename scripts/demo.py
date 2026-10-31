#!/usr/bin/env python3
"""demo - proves the golden path end to end, on one laptop, with no cloud.

Sequence:
  1  preflight   docker / kind / kubectl / git present, daemon reachable
  2  scaffold    render template.yaml into services/demo-api (scorecard gate on)
  3  cluster     kind cluster named golden-path, .demo/ mounted into the node
  4  argocd      install ArgoCD, wait for repo-server and controller
  5  gitops      build a bare gitops repo, serve it in-cluster, register it
  6  image       docker build the new service and kind load it
  7  deploy      apply the generated Application, wait for Synced/Healthy
  8  verify      /healthz + /metrics over a port-forward, then the scorecard

Usage:
    python scripts/demo.py                # full demo, cleans the cluster up
    python scripts/demo.py --keep         # leave the cluster running
    python scripts/demo.py --skip-cluster # local artifacts only (CI smoke test)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import scorecard  # noqa: E402
import runbook_lint  # noqa: E402

SERVICE = os.environ.get("DEMO_SERVICE", "demo-api")
CLUSTER = "golden-path"
NAMESPACE = "golden-path"
ARGOCD_VERSION = os.environ.get("ARGOCD_VERSION", "v2.12.4")
CLUSTER_MOUNT = "/gp-gitops"
REPO_URL = "git://git-daemon.gitops.svc.cluster.local:9418/gitops.git"
IMAGE_TAG = "0.1.0"
IMAGE = f"golden-path/{SERVICE}:{IMAGE_TAG}"
DEMO_DIR = ROOT / ".demo"

TOTAL_STAGES = 8


class DemoError(RuntimeError):
    pass


class Stage:
    def __init__(self, index: int, title: str) -> None:
        self.index = index
        self.title = title

    def __enter__(self):
        print(f"\n[{self.index}/{TOTAL_STAGES}] {self.title}", flush=True)
        self.started = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        elapsed = time.perf_counter() - self.started
        if exc_type is None:
            print(f"      ok ({elapsed:.1f}s)", flush=True)
        else:
            print(f"      FAILED after {elapsed:.1f}s", flush=True)
        return False


def run(cmd, cwd=None, timeout=900, check=True, quiet=False, input_text=None, env=None):
    cmd = [str(part) for part in cmd]
    if not quiet:
        print("      $ " + " ".join(cmd), flush=True)
    merged = {**os.environ, **(env or {})}
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd or ROOT),
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=merged,
        )
    except subprocess.TimeoutExpired as exc:
        raise DemoError(f"timed out after {timeout}s: {' '.join(cmd)}") from exc
    if check and proc.returncode != 0:
        raise DemoError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"--- stdout ---\n{proc.stdout[-3000:]}\n"
            f"--- stderr ---\n{proc.stderr[-3000:]}"
        )
    return proc


def need(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise DemoError(
            f"{tool} is not on PATH. The demo needs docker, kind, kubectl and git."
        )
    return path


# --------------------------------------------------------------------------- #
# stages
# --------------------------------------------------------------------------- #
def stage_preflight() -> dict:
    for tool in ("docker", "kind", "kubectl", "git"):
        need(tool)
    info = run(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"], check=False)
    if info.returncode != 0:
        raise DemoError(
            "the docker daemon is not reachable; start Docker Desktop (or colima) first"
        )
    return {"docker": info.stdout.strip()}


def stage_scaffold() -> Path:
    service_dir = ROOT / "services" / SERVICE
    run(
        [
            sys.executable,
            ROOT / "tools" / "scaffold.py",
            "new",
            "--name", SERVICE,
            "--out", ROOT / "services",
            "--force",
            "--set", "owner=group:platform",
            "--set", f"namespace={NAMESPACE}",
            "--set", "image_repository=golden-path",
            "--set", f"image_tag={IMAGE_TAG}",
            "--set", "tier=p2",
            "--set", f"gitops_repo_url={REPO_URL}",
            "--set", "gitops_revision=main",
            "--set", "argocd_namespace=argocd",
        ],
        timeout=120,
    )
    return service_dir


def cluster_exists() -> bool:
    proc = run(["kind", "get", "clusters"], check=False, quiet=True)
    return CLUSTER in (proc.stdout or "").split()


def stage_cluster() -> None:
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    if cluster_exists():
        print(f"      reusing kind cluster '{CLUSTER}'", flush=True)
        return
    template = (ROOT / "platform" / "kind" / "cluster.yaml").read_text(encoding="utf-8")
    host_path = str(DEMO_DIR).replace("\\", "/")
    rendered = template.replace("__WORKSPACE_DEMO_DIR__", host_path)
    config = DEMO_DIR / "cluster.yaml"
    config.write_text(rendered, encoding="utf-8")
    run(["kind", "create", "cluster", "--config", config, "--wait", "180s"], timeout=600)


def stage_argocd() -> None:
    run(["kubectl", "create", "namespace", "argocd"], check=False, quiet=True)
    manifest = (
        f"https://raw.githubusercontent.com/argoproj/argo-cd/{ARGOCD_VERSION}/manifests/install.yaml"
    )
    run(
        ["kubectl", "apply", "-n", "argocd", "--server-side", "--force-conflicts", "-f", manifest],
        timeout=900,
    )
    for target in (
        "deploy/argocd-repo-server",
        "deploy/argocd-server",
        "statefulset/argocd-application-controller",
    ):
        run(["kubectl", "-n", "argocd", "rollout", "status", target, "--timeout=600s"], timeout=660)


def stage_gitops(service_dir: Path) -> None:
    work = DEMO_DIR / "gitops"
    bare = DEMO_DIR / "gitops.git"
    reset_dir(work)
    reset_dir(bare)
    shutil.copytree(service_dir / "chart", work / "services" / SERVICE / "chart")

    git_env = {
        "GIT_AUTHOR_NAME": "golden path demo",
        "GIT_AUTHOR_EMAIL": "demo@example.com",
        "GIT_COMMITTER_NAME": "golden path demo",
        "GIT_COMMITTER_EMAIL": "demo@example.com",
    }
    run(["git", "init", "-b", "main", "."], cwd=work, env=git_env)
    run(["git", "add", "-A"], cwd=work, env=git_env)
    run(["git", "commit", "-m", f"deploy {SERVICE} {IMAGE_TAG}"], cwd=work, env=git_env)
    run(["git", "clone", "--bare", work, bare], env=git_env)

    git_image = "golden-path/git-daemon:0.1.0"
    run(["docker", "build", "-t", git_image, ROOT / "platform" / "git-server"], timeout=600)
    run(["kind", "load", "docker-image", "--name", CLUSTER, git_image], timeout=300)

    manifest = (ROOT / "platform" / "argocd" / "git-server.yaml").read_text(encoding="utf-8")
    path = DEMO_DIR / "git-server.yaml"
    path.write_text(manifest.replace("__GIT_HOST_PATH__", CLUSTER_MOUNT), encoding="utf-8")
    run(["kubectl", "apply", "-f", path], timeout=120)
    run(["kubectl", "-n", "gitops", "rollout", "status", "deploy/git-daemon", "--timeout=180s"],
        timeout=240)

    secret = (ROOT / "platform" / "argocd" / "repo-secret.yaml").read_text(encoding="utf-8")
    secret_path = DEMO_DIR / "repo-secret.yaml"
    secret_path.write_text(secret.replace("__REPO_URL__", REPO_URL), encoding="utf-8")
    run(["kubectl", "apply", "-f", secret_path], timeout=60)


def stage_image(service_dir: Path) -> None:
    run(["docker", "build", "-t", IMAGE, service_dir], timeout=900)
    run(["kind", "load", "docker-image", "--name", CLUSTER, IMAGE], timeout=600)


def application_state(name: str) -> str:
    proc = run(
        [
            "kubectl", "-n", "argocd", "get", "application", name,
            "-o", "jsonpath={.status.sync.status} {.status.health.status}",
        ],
        check=False,
        quiet=True,
    )
    return " ".join((proc.stdout or "").split())


def stage_deploy(service_dir: Path) -> float:
    started = time.perf_counter()
    run(["kubectl", "apply", "-f", service_dir / "deploy" / "argocd" / "application.yaml"], timeout=120)

    deadline = time.time() + 600
    last = ""
    while time.time() < deadline:
        state = application_state(SERVICE)
        if state != last:
            print(f"      argocd: {state or 'pending'}", flush=True)
            last = state
        if state == "Synced Healthy":
            break
        time.sleep(5)
    else:
        print(run(["kubectl", "-n", "argocd", "get", "application", SERVICE, "-o", "yaml"],
                  check=False, quiet=True).stdout[-2000:], flush=True)
        print(run(["kubectl", "-n", "argocd", "logs", "deploy/argocd-repo-server", "--tail=40"],
                  check=False, quiet=True).stdout[-2000:], flush=True)
        raise DemoError(
            "ArgoCD did not reach Synced/Healthy in 10 minutes "
            "(check the repo server: kubectl -n argocd logs deploy/argocd-repo-server)"
        )

    run(["kubectl", "-n", NAMESPACE, "rollout", "status", f"deploy/{SERVICE}", "--timeout=300s"],
        timeout=330)
    return time.perf_counter() - started


def reset_dir(path: Path) -> None:
    """rm -rf that also works on Windows: git marks objects read-only, which
    makes shutil.rmtree(ignore_errors=True) silently do nothing."""
    if not path.exists():
        return
    for item in [path, *path.rglob("*")]:
        try:
            os.chmod(item, stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        raise DemoError(f"could not remove {path}; close anything holding it open")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _get(url: str, timeout: float = 3.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def stage_verify() -> dict:
    port = free_port()
    proc = subprocess.Popen(
        [
            "kubectl", "-n", NAMESPACE, "port-forward", f"svc/{SERVICE}",
            f"{port}:8080",
        ],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        health_status = health_body = None
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                health_status, health_body = _get(f"http://127.0.0.1:{port}/healthz")
                break
            except (urllib.error.URLError, ConnectionError, OSError):
                time.sleep(1)
        if health_status is None:
            raise DemoError("port-forward never answered on /healthz")
        if health_status != 200:
            raise DemoError(f"/healthz returned {health_status}: {health_body}")

        ready_status, _ = _get(f"http://127.0.0.1:{port}/readyz")
        _, metrics = _get(f"http://127.0.0.1:{port}/metrics")
        if "golden_path_http_requests_total" not in metrics:
            raise DemoError("/metrics does not expose golden_path_http_requests_total")
        return {
            "healthz": f"{health_status} {health_body.strip()}",
            "readyz": str(ready_status),
            "metrics": "golden_path_http_requests_total present",
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def report() -> str:
    results = [scorecard.evaluate_service(path) for path in scorecard.discover(ROOT / "services")]
    table = scorecard.render_table(results)
    print()
    print(table)

    required = scorecard.failures(results, strict=False)
    if required:
        raise DemoError("required scorecard checks failed:\n  " + "\n  ".join(required))

    runbooks = runbook_lint.discover([])
    problems = {
        str(path): runbook_lint.lint_document(
            path.read_text(encoding="utf-8"),
            path.parent.parent.name if path.parent.name == "docs" else None,
        )
        for path in runbooks
    }
    broken = {name: issues for name, issues in problems.items() if issues}
    if broken:
        raise DemoError(f"runbook lint failed: {json.dumps(broken, indent=2)}")
    print(f"runbook_lint: {len(runbooks)} runbook(s) valid")
    return table


def cleanup(keep: bool) -> None:
    try:
        exists = cluster_exists()
    except (OSError, DemoError):
        return
    if not exists:
        return
    if keep:
        print("\ncluster kept: kind get clusters / kubectl -n golden-path get all")
        return
    print("\nremoving the kind cluster (use --keep to inspect it next time)")
    run(["kind", "delete", "cluster", "--name", CLUSTER], check=False, timeout=300)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="demo", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="leave the kind cluster running")
    parser.add_argument("--skip-cluster", action="store_true",
                        help="scaffold, score and lint only (no docker/kind)")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    proof = {}
    succeeded = False
    try:
        with Stage(1, "preflight"):
            if args.skip_cluster:
                print("      skipped (--skip-cluster)")
            else:
                proof["docker"] = stage_preflight()["docker"]

        with Stage(2, "scaffold a new service from template.yaml"):
            service_dir = stage_scaffold()

        if args.skip_cluster:
            with Stage(3, "scorecard + runbook lint"):
                report()
            succeeded = True
            print(f"\ndemo (local mode) finished in {time.perf_counter() - started:.1f}s")
            return 0

        with Stage(3, "kind cluster"):
            stage_cluster()
        with Stage(4, "ArgoCD"):
            stage_argocd()
        with Stage(5, "gitops repo + in-cluster git server"):
            stage_gitops(service_dir)
        with Stage(6, "build image and load it into kind"):
            stage_image(service_dir)
        with Stage(7, "ArgoCD sync"):
            proof["argocd_sync_seconds"] = f"{stage_deploy(service_dir):.1f}"
        with Stage(8, "runtime check + scorecard"):
            proof.update(stage_verify())
            report()

        elapsed = time.perf_counter() - started
        print("\n" + "=" * 72)
        print("PROOF")
        print("=" * 72)
        print(f"  service            services/{SERVICE} (scaffolded, {len(list(service_dir.rglob('*')))} entries)")
        print(f"  image              {IMAGE} loaded into kind/{CLUSTER}")
        print(f"  argocd sync        {proof['argocd_sync_seconds']}s to Synced/Healthy")
        print(f"  GET /healthz       {proof['healthz']}")
        print(f"  GET /readyz        {proof['readyz']}")
        print(f"  GET /metrics       {proof['metrics']}")
        print(f"  required checks    {len(scorecard.discover(ROOT / 'services'))} service(s), 0 required failures")
        print(f"  total wall clock   {elapsed:.1f}s")
        print("=" * 72)
        succeeded = True
        return 0
    except DemoError as exc:
        print(f"\ndemo failed: {exc}", file=sys.stderr)
        print("hint: rerun with --skip-cluster to check the artifacts only, or --keep "
              "to inspect a partially built cluster.", file=sys.stderr)
        return 1
    finally:
        if not args.skip_cluster:
            # Keep a broken cluster around for debugging; clean up after success.
            cleanup(args.keep or not succeeded)


if __name__ == "__main__":
    raise SystemExit(main())
