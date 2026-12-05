"""Swappable Remediation port adapters: Simulated & GitOps Branch Commit (Section 19)."""

from __future__ import annotations

import asyncio
import difflib
import fcntl
import hashlib
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.domain.ports import Remediation

ALLOWED_MANIFEST_PREFIXES: tuple[str, ...] = ("infra/mesh/", "infra/services/")
ALLOWED_MANIFEST_SUFFIXES: tuple[str, ...] = (".yaml", ".yml")

_KIND_DIR_MAP: dict[str, tuple[str, str]] = {
    "destinationrule": ("infra/mesh", "destinationrules"),
    "virtualservice": ("infra/mesh", "virtualservices"),
    "service": ("infra/services", "services"),
    "deployment": ("infra/services", "deployments"),
}


def _resolve_allowlisted_path(repo_root: Path, target: str, params: dict[str, Any]) -> tuple[str, Path]:
    """Resolve target manifest path and enforce strict allowlist + path-traversal boundary."""
    git_repo = str(params.get("git_repo") or "").strip().strip("/")
    git_path = str(params.get("git_path") or "").strip().lstrip("/")

    if git_path:
        rel_path = git_path if git_path.startswith("infra/") else f"{git_repo}/{git_path}".lstrip("/")
    else:
        parts = target.split("/", 1)
        if len(parts) != 2:
            raise ValueError(f"Cannot derive manifest path from target {target!r} without git_path.")
        kind_key = parts[0].strip().lower()
        obj_name = parts[1].strip()
        if kind_key not in _KIND_DIR_MAP:
            raise ValueError(f"Unsupported mesh object kind {parts[0]!r} for GitOps patching.")
        base_repo, subdir = _KIND_DIR_MAP[kind_key]
        rel_path = f"{base_repo}/{subdir}/{obj_name}.yaml"

    norm_rel = Path(rel_path).as_posix()
    if not norm_rel.startswith(ALLOWED_MANIFEST_PREFIXES):
        raise ValueError(
            f"Refused: '{norm_rel}' is outside allowlisted GitOps directories {ALLOWED_MANIFEST_PREFIXES}."
        )
    if Path(norm_rel).suffix.lower() not in ALLOWED_MANIFEST_SUFFIXES:
        raise ValueError(f"Refused: '{norm_rel}' must be a YAML manifest ({ALLOWED_MANIFEST_SUFFIXES}).")

    resolved_root = repo_root.resolve()
    resolved_file = (resolved_root / norm_rel).resolve()
    allowed_infra = (resolved_root / "infra").resolve()
    if not resolved_file.is_relative_to(allowed_infra):
        raise ValueError(f"Refused: path traversal detected for '{norm_rel}'.")
    if not resolved_file.is_file():
        raise FileNotFoundError(f"Allowlisted manifest not found: {norm_rel}")

    return norm_rel, resolved_file


def _patch_yaml_field(
    original_text: str,
    *,
    field: str | None,
    new_value: str | None,
    current_value: str | None = None,
) -> str:
    """Deterministically patch a single leaf YAML key without external YAML dependencies."""
    if not field or new_value is None:
        raise ValueError("GitOps patch requires both 'field' and 'previous_value' (target rollback value).")

    leaf_key = field.strip().split(".")[-1]
    pattern = re.compile(rf"^(\s*{re.escape(leaf_key)}\s*:\s*)(.+?)(\s*(?:#.*)?)$")
    lines = original_text.splitlines(keepends=True)

    # Prefer matching the exact current_value if present; otherwise patch first matching leaf key.
    match_idx: int | None = None
    fallback_idx: int | None = None
    for idx, line in enumerate(lines):
        m = pattern.match(line.rstrip("\r\n"))
        if not m:
            continue
        if fallback_idx is None:
            fallback_idx = idx
        if current_value is not None and m.group(2).strip().strip("\"'") == str(current_value).strip():
            match_idx = idx
            break

    target_idx = match_idx if match_idx is not None else fallback_idx
    if target_idx is None:
        raise ValueError(f"Field '{leaf_key}' (from '{field}') not found in target YAML manifest.")

    line_ending = "\r\n" if lines[target_idx].endswith("\r\n") else ("\n" if lines[target_idx].endswith("\n") else "")
    m = pattern.match(lines[target_idx].rstrip("\r\n"))
    assert m is not None
    lines[target_idx] = f"{m.group(1)}{new_value}{m.group(3)}{line_ending}"
    return "".join(lines)


def _run_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "safe.directory=*", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


class SimulatedRemediationAdapter:
    """Default zero-side-effect Remediation adapter for tests and offline demos."""

    async def execute(
        self,
        action: str,
        target: str,
        idempotency_key: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        del action, idempotency_key
        dry_run = bool(params.get("dry_run", False))
        return {
            "saga_status": "committed",
            "mode": "dry_run" if dry_run else "gitops_revert",
            "target": target,
            "gitops_pr": f"PR-{uuid.uuid4().hex[:6]}",
        }


class GitOpsRemediationAdapter:
    """Creates a real git commit on an isolated fix/ branch without touching main or working tree."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()

    def _execute_sync(
        self,
        action: str,
        target: str,
        idempotency_key: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        dry_run = bool(params.get("dry_run", False))
        incident_id = str(params.get("incident_id") or "incident")
        field = params.get("field")
        previous_value = params.get("previous_value")
        current_value = params.get("current_value")

        rel_path, src_file = _resolve_allowlisted_path(self.repo_root, target, params)
        original_text = src_file.read_text(encoding="utf-8")
        patched_text = _patch_yaml_field(
            original_text,
            field=str(field) if field is not None else None,
            new_value=str(previous_value) if previous_value is not None else None,
            current_value=str(current_value) if current_value is not None else None,
        )
        diff_text = "".join(
            difflib.unified_diff(
                original_text.splitlines(keepends=True),
                patched_text.splitlines(keepends=True),
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
            )
        )

        if dry_run:
            return {
                "saga_status": "committed",
                "mode": "dry_run",
                "target": target,
                "file_path": rel_path,
                "branch": None,
                "commit_sha": None,
                "diff": diff_text,
                "gitops_pr": f"DRYRUN-{uuid.uuid4().hex[:6]}",
            }

        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", incident_id).strip("-").lower() or "incident"
        key_hash = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:8]
        branch_name = f"fix/{slug}-{key_hash}"

        lock_path = self.repo_root / ".git" / ".chabagan-gitops.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("w", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                with tempfile.TemporaryDirectory(prefix="chabagan-gitops-") as tmp_dir:
                    wt_path = Path(tmp_dir) / "wt"
                    _run_git(self.repo_root, "worktree", "add", "-b", branch_name, str(wt_path), "HEAD")
                    try:
                        wt_file = wt_path / rel_path
                        wt_file.parent.mkdir(parents=True, exist_ok=True)
                        if not wt_file.exists():
                            shutil.copy2(src_file, wt_file)
                        wt_file.write_text(patched_text, encoding="utf-8")
                        _run_git(wt_path, "add", rel_path)
                        commit_msg = (
                            f"fix(mesh): {action} {target} ({field} -> {previous_value}) [{incident_id}]"
                        )
                        _run_git(
                            wt_path,
                            "-c",
                            "user.name=CHA-BAGAN OPS AI",
                            "-c",
                            "user.email=ops-agent@kolapata.local",
                            "commit",
                            "-m",
                            commit_msg,
                        )
                        commit_sha = _run_git(wt_path, "rev-parse", "--short", "HEAD")
                    finally:
                        subprocess.run(
                            ["git", "-c", "safe.directory=*", "worktree", "remove", "--force", str(wt_path)],
                            cwd=str(self.repo_root),
                            capture_output=True,
                            check=False,
                        )
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

        return {
            "saga_status": "committed",
            "mode": "gitops_branch_commit",
            "target": target,
            "file_path": rel_path,
            "branch": branch_name,
            "commit_sha": commit_sha,
            "diff": diff_text,
            "gitops_pr": f"BRANCH:{branch_name}@{commit_sha}",
        }

    async def execute(
        self,
        action: str,
        target: str,
        idempotency_key: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_sync, action, target, idempotency_key, params)


def build_remediation_adapter(
    settings: Settings,
    *,
    override: str | None = None,
) -> Remediation:
    """Select Remediation adapter purely from configuration."""
    choice = (override or settings.REMEDIATION_ADAPTER).strip().lower()
    if choice == "simulated":
        return SimulatedRemediationAdapter()
    if choice == "gitops":
        return GitOpsRemediationAdapter(repo_root=Path(settings.GITOPS_REPO_DIR))
    raise ValueError(f"Unsupported REMEDIATION_ADAPTER: {choice!r}")
