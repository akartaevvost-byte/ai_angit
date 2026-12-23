#!/usr/bin/env python3
"""Helper CLI for the peremesti-v-repozitorii (ai-angit) skill.

Provides cross-platform configuration storage, safe Git branch preparation,
artifact copying, single-key committing (never pushing), and post-merge
GitLab URL resolution. Uses Python standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

VALID_REPO_KEYS = ("assortment", "airflow_sandbox")
SENSITIVE_NAME_PATTERNS = (
    re.compile(r"^\.env(\..+)?$", re.IGNORECASE),
    re.compile(r".*\.(pem|key|p12|pfx)$", re.IGNORECASE),
    re.compile(r".*(secret|credential|token|password).*\.json$", re.IGNORECASE),
)


def get_config_path() -> Path:
    """Return the path to the local user configuration file."""
    override = os.environ.get("AI_ANGIT_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".ai-angit" / "config.json"


def load_config() -> dict[str, Any]:
    """Load the user configuration JSON, returning an empty structure if absent."""
    cfg_path = get_config_path()
    if not cfg_path.exists():
        return {"repos": {}}
    with cfg_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return {"repos": {}}
    data.setdefault("repos", {})
    return data


def save_config(data: dict[str, Any]) -> Path:
    """Persist the user configuration JSON with UTF-8 encoding."""
    cfg_path = get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with cfg_path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return cfg_path


def run_git(repo_path: Path, args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    """Execute a git command inside repo_path and capture UTF-8 output."""
    result = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed (exit {result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def is_git_repo(path: Path) -> bool:
    """Check whether path is a valid Git working tree."""
    if not path.is_dir():
        return False
    res = run_git(path, ["rev-parse", "--is-inside-work-tree"])
    return res.returncode == 0 and res.stdout.strip() == "true"


def remote_to_https_base(remote_url: str) -> str:
    """Convert an SSH or HTTPS Git remote URL into a web HTTPS repository base URL."""
    url = remote_url.strip()
    if url.endswith(".git"):
        url = url[:-4]

    if url.startswith("ssh://"):
        parsed = urlparse(url)
        host = parsed.hostname or ""
        repo_path = parsed.path.lstrip("/")
        if not host or not repo_path:
            raise ValueError(f"Cannot parse SSH remote URL: {remote_url}")
        return f"https://{host}/{repo_path}"

    scp_match = re.match(r"^(?:[^@]+@)?([^:]+):(.+)$", url)
    if scp_match and not url.startswith(("http://", "https://")):
        host = scp_match.group(1)
        repo_path = scp_match.group(2).lstrip("/")
        return f"https://{host}/{repo_path}"

    if url.startswith(("http://", "https://")):
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port_part = f":{parsed.port}" if parsed.port else ""
        repo_path = parsed.path.lstrip("/")
        return f"{parsed.scheme}://{host}{port_part}/{repo_path}"

    raise ValueError(f"Unsupported Git remote URL format: {remote_url}")


def require_repo(repo_key: str) -> tuple[Path, dict[str, Any]]:
    """Resolve and validate the configured local path for repo_key."""
    cfg = load_config()
    entry = cfg.get("repos", {}).get(repo_key)
    if not isinstance(entry, dict) or not entry.get("path"):
        fail(
            "REPO_NOT_CONFIGURED",
            f"Repository '{repo_key}' is not configured in {get_config_path()}.",
            {"repo_key": repo_key, "config_path": str(get_config_path())},
        )
    repo_path = Path(entry["path"]).expanduser().resolve()
    if not is_git_repo(repo_path):
        fail(
            "INVALID_GIT_REPO",
            f"Configured path for '{repo_key}' is not a valid Git repository: {repo_path}",
            {"repo_key": repo_key, "path": str(repo_path)},
        )
    return repo_path, entry


def normalize_rel_dir(repo_path: Path, rel_dir: str) -> tuple[Path, str]:
    """Validate and normalize a relative directory path inside repo_path."""
    cleaned = rel_dir.replace("\\", "/").strip("/")
    if not cleaned:
        fail("INVALID_TARGET_DIR", "Target directory must be a non-empty relative path.")
    target_abs = (repo_path / Path(cleaned)).resolve()
    try:
        rel_posix = target_abs.relative_to(repo_path).as_posix()
    except ValueError:
        fail(
            "PATH_OUTSIDE_REPO",
            f"Target directory escapes repository root: {rel_dir}",
            {"target_dir": rel_dir},
        )
    return target_abs, rel_posix


def emit(payload: dict[str, Any], exit_code: int = 0) -> None:
    """Print JSON payload to stdout and exit."""
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.exit(exit_code)


def fail(code: str, message: str, extra: dict[str, Any] | None = None) -> None:
    """Print structured error JSON and exit with status 1."""
    payload: dict[str, Any] = {"ok": False, "error_code": code, "message": message}
    if extra:
        payload.update(extra)
    emit(payload, exit_code=1)


def cmd_config_show(_args: argparse.Namespace) -> None:
    """Show the current configuration and validate each repository path."""
    cfg_path = get_config_path()
    cfg = load_config()
    repos_info: dict[str, Any] = {}
    for key in VALID_REPO_KEYS:
        entry = cfg.get("repos", {}).get(key, {})
        raw_path = entry.get("path") if isinstance(entry, dict) else None
        subdir = entry.get("default_subdir") if isinstance(entry, dict) else None
        info: dict[str, Any] = {
            "configured": bool(raw_path),
            "path": raw_path,
            "default_subdir": subdir,
            "path_exists": False,
            "is_git_repo": False,
            "remote_origin": None,
        }
        if raw_path:
            p = Path(raw_path).expanduser()
            info["path_exists"] = p.exists()
            if is_git_repo(p):
                info["is_git_repo"] = True
                res = run_git(p, ["remote", "get-url", "origin"])
                if res.returncode == 0:
                    info["remote_origin"] = res.stdout.strip()
        repos_info[key] = info

    emit({
        "ok": True,
        "config_path": str(cfg_path),
        "config_exists": cfg_path.exists(),
        "repos": repos_info,
    })


def cmd_config_set(args: argparse.Namespace) -> None:
    """Set one or more repository paths or default subdirectories."""
    cfg = load_config()
    repos = cfg.setdefault("repos", {})

    updates = [
        ("assortment", args.assortment, args.assortment_subdir),
        ("airflow_sandbox", args.airflow_sandbox, args.airflow_subdir),
    ]
    changed = False
    for key, path_val, subdir_val in updates:
        entry = repos.get(key)
        if not isinstance(entry, dict):
            entry = {}
        if path_val is not None:
            resolved = Path(path_val).expanduser().resolve()
            if not args.force and not is_git_repo(resolved):
                fail(
                    "INVALID_GIT_REPO",
                    f"Path for '{key}' is not a valid Git repository: {resolved}",
                    {"repo_key": key, "path": str(resolved)},
                )
            entry["path"] = str(resolved)
            changed = True
        if subdir_val is not None:
            cleaned = subdir_val.replace("\\", "/").strip("/")
            if cleaned:
                entry["default_subdir"] = cleaned
            else:
                entry.pop("default_subdir", None)
            changed = True
        if entry:
            repos[key] = entry

    if not changed:
        fail("NO_CHANGES", "Specify at least one option to update.")

    saved_path = save_config(cfg)
    emit({"ok": True, "config_path": str(saved_path), "repos": repos})


def cmd_suggest_dirs(args: argparse.Namespace) -> None:
    """List directory structure up to max_depth in the configured repository."""
    repo_path, entry = require_repo(args.repo_key)
    max_depth = max(1, min(args.max_depth, 4))
    dirs: list[str] = []

    def walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            children = sorted(
                (c for c in current.iterdir() if c.is_dir() and not c.name.startswith(".")),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return
        for child in children:
            rel = child.relative_to(repo_path).as_posix()
            dirs.append(rel)
            walk(child, depth + 1)

    walk(repo_path, 1)
    emit({
        "ok": True,
        "repo_key": args.repo_key,
        "repo_path": str(repo_path),
        "default_subdir": entry.get("default_subdir"),
        "directories": dirs,
    })


def cmd_prepare_branch(args: argparse.Namespace) -> None:
    """Switch to main, pull latest changes, and create a new branch named after the task key."""
    repo_path, _ = require_repo(args.repo_key)
    branch = args.branch.strip()
    if not branch or "\n" in branch or "\r" in branch or " " in branch:
        fail("INVALID_BRANCH_NAME", f"Invalid branch name: {branch!r}")

    status = run_git(repo_path, ["status", "--porcelain"])
    if status.returncode != 0:
        fail("GIT_STATUS_FAILED", status.stderr.strip())
    if status.stdout.strip():
        fail(
            "DIRTY_WORKING_TREE",
            "Target repository has uncommitted changes. Resolve them before switching branches.",
            {"repo_path": str(repo_path), "status": status.stdout.splitlines()},
        )

    existing = run_git(repo_path, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"])
    if existing.returncode == 0:
        fail(
            "BRANCH_ALREADY_EXISTS",
            f"Local branch '{branch}' already exists in {repo_path}. Ask the user how to proceed.",
            {"repo_path": str(repo_path), "branch": branch},
        )

    try:
        run_git(repo_path, ["checkout", "main"], check=True)
        run_git(repo_path, ["pull", "--ff-only", "origin", "main"], check=True)
        run_git(repo_path, ["checkout", "-b", branch], check=True)
        head_sha = run_git(repo_path, ["rev-parse", "HEAD"], check=True).stdout.strip()
    except RuntimeError as exc:
        fail("GIT_BRANCH_PREP_FAILED", str(exc), {"repo_path": str(repo_path), "branch": branch})

    emit({
        "ok": True,
        "repo_key": args.repo_key,
        "repo_path": str(repo_path),
        "branch": branch,
        "base_commit": head_sha,
    })


def cmd_copy_artifacts(args: argparse.Namespace) -> None:
    """Copy selected artifacts into the target directory without removing originals."""
    repo_path, _ = require_repo(args.repo_key)
    target_abs, rel_dir = normalize_rel_dir(repo_path, args.target_dir)

    source_paths: list[Path] = []
    for raw in args.files:
        src = Path(raw).expanduser().resolve()
        if not src.exists():
            fail("SOURCE_NOT_FOUND", f"Artifact does not exist: {raw}", {"path": raw})
        source_paths.append(src)

    target_abs.mkdir(parents=True, exist_ok=True)
    copied_rel: list[str] = []
    warnings: list[str] = []

    for src in source_paths:
        dst = target_abs / src.name
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
            for item in sorted(dst.rglob("*")):
                if item.is_file():
                    rel_item = item.relative_to(repo_path).as_posix()
                    copied_rel.append(rel_item)
        else:
            shutil.copy2(src, dst)
            copied_rel.append(dst.relative_to(repo_path).as_posix())

    ignored_files: list[str] = []
    for rel_file in copied_rel:
        name = Path(rel_file).name
        if any(pat.match(name) for pat in SENSITIVE_NAME_PATTERNS):
            warnings.append(f"Potentially sensitive file copied: {rel_file}")
        ign = run_git(repo_path, ["check-ignore", "--", rel_file])
        if ign.returncode == 0 and ign.stdout.strip():
            ignored_files.append(rel_file)

    emit({
        "ok": True,
        "repo_key": args.repo_key,
        "repo_path": str(repo_path),
        "target_dir": rel_dir,
        "copied_files": copied_rel,
        "ignored_files": ignored_files,
        "warnings": warnings,
    })


def cmd_commit(args: argparse.Namespace) -> None:
    """Stage only specified files and create a single-line commit with only the task key.

    Never executes git push; returns the exact push command for the user.
    """
    repo_path, _ = require_repo(args.repo_key)
    branch = args.branch.strip()
    if not branch or "\n" in branch or "\r" in branch:
        fail("INVALID_COMMIT_KEY", f"Task key must be a single non-empty line: {branch!r}")

    cur = run_git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"])
    if cur.returncode != 0:
        fail("GIT_HEAD_FAILED", cur.stderr.strip())
    current_branch = cur.stdout.strip()
    if current_branch != branch:
        fail(
            "WRONG_BRANCH",
            f"Current branch is '{current_branch}', expected '{branch}'.",
            {"current_branch": current_branch, "expected_branch": branch},
        )

    rel_files = [f.replace("\\", "/").lstrip("/") for f in args.files]
    if not rel_files:
        fail("NO_FILES_SPECIFIED", "Specify at least one relative file path to commit.")

    try:
        run_git(repo_path, ["add", "--", *rel_files], check=True)
    except RuntimeError as exc:
        fail("GIT_ADD_FAILED", str(exc), {"files": rel_files})

    staged = run_git(repo_path, ["diff", "--cached", "--name-only"])
    staged_files = [line for line in staged.stdout.splitlines() if line.strip()]
    if not staged_files:
        fail(
            "NOTHING_STAGED",
            "No changes were staged for commit. Files may be unchanged or ignored by .gitignore.",
            {"files": rel_files},
        )

    try:
        run_git(repo_path, ["commit", "-m", branch], check=True)
        commit_sha = run_git(repo_path, ["rev-parse", "HEAD"], check=True).stdout.strip()
    except RuntimeError as exc:
        fail("GIT_COMMIT_FAILED", str(exc))

    emit({
        "ok": True,
        "repo_key": args.repo_key,
        "repo_path": str(repo_path),
        "branch": branch,
        "commit_message": branch,
        "commit_sha": commit_sha,
        "committed_files": staged_files,
        "push_command": f"git push -u origin {branch}",
        "push_command_with_cd": f'git -C "{repo_path}" push -u origin {branch}',
    })


def cmd_resolve_url(args: argparse.Namespace) -> None:
    """Pull origin/main after merge confirmation and build the verified GitLab directory URL."""
    repo_path, _ = require_repo(args.repo_key)
    _, rel_dir = normalize_rel_dir(repo_path, args.target_dir)

    status = run_git(repo_path, ["status", "--porcelain"])
    if status.returncode != 0:
        fail("GIT_STATUS_FAILED", status.stderr.strip())
    if status.stdout.strip():
        fail(
            "DIRTY_WORKING_TREE",
            "Target repository has uncommitted changes. Clean them before pulling main.",
            {"repo_path": str(repo_path), "status": status.stdout.splitlines()},
        )

    try:
        run_git(repo_path, ["checkout", "main"], check=True)
        run_git(repo_path, ["pull", "--ff-only", "origin", "main"], check=True)
    except RuntimeError as exc:
        fail("GIT_PULL_MAIN_FAILED", str(exc), {"repo_path": str(repo_path)})

    tree_check = run_git(repo_path, ["ls-tree", "origin/main", "--", rel_dir])
    if tree_check.returncode != 0 or not tree_check.stdout.strip():
        fail(
            "NOT_FOUND_IN_MAIN",
            f"Path '{rel_dir}' was not found in origin/main. Confirm the merge request is merged into main.",
            {"repo_path": str(repo_path), "target_dir": rel_dir},
        )

    sha_res = run_git(repo_path, ["log", "-n", "1", "--format=%H", "origin/main", "--", rel_dir])
    commit_sha = sha_res.stdout.strip()
    if not commit_sha:
        fail("COMMIT_SHA_NOT_FOUND", f"Could not determine commit SHA for '{rel_dir}' on origin/main.")

    remote_res = run_git(repo_path, ["remote", "get-url", "origin"])
    if remote_res.returncode != 0 or not remote_res.stdout.strip():
        fail("REMOTE_ORIGIN_MISSING", f"Remote 'origin' is not configured in {repo_path}.")

    try:
        web_base = remote_to_https_base(remote_res.stdout.strip())
    except ValueError as exc:
        fail("REMOTE_PARSE_FAILED", str(exc))

    tree_url = f"{web_base}/-/tree/{commit_sha}/{rel_dir}"
    main_url = f"{web_base}/-/tree/main/{rel_dir}"
    emit({
        "ok": True,
        "repo_key": args.repo_key,
        "repo_path": str(repo_path),
        "target_dir": rel_dir,
        "commit_sha": commit_sha,
        "url": tree_url,
        "main_url": main_url,
    })


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(description="Helper CLI for ai-angit skill")
    sub = parser.add_subparsers(dest="command", required=True)

    p_cfg = sub.add_parser("config", help="Inspect or update ~/.ai-angit/config.json")
    cfg_sub = p_cfg.add_subparsers(dest="config_command", required=True)

    p_cfg_show = cfg_sub.add_parser("show", help="Show current configuration")
    p_cfg_show.set_defaults(func=cmd_config_show)

    p_cfg_set = cfg_sub.add_parser("set", help="Set repository paths")
    p_cfg_set.add_argument("--assortment", help="Local path to assortment Git repository")
    p_cfg_set.add_argument("--airflow-sandbox", dest="airflow_sandbox", help="Local path to airflow_sandbox Git repository")
    p_cfg_set.add_argument("--assortment-subdir", dest="assortment_subdir", help="Optional default subdirectory inside assortment")
    p_cfg_set.add_argument("--airflow-subdir", dest="airflow_subdir", help="Optional default subdirectory inside airflow_sandbox")
    p_cfg_set.add_argument("--force", action="store_true", help="Save path even if Git validation fails")
    p_cfg_set.set_defaults(func=cmd_config_set)

    p_dirs = sub.add_parser("suggest-dirs", help="List directories in configured repository")
    p_dirs.add_argument("--repo-key", required=True, choices=VALID_REPO_KEYS)
    p_dirs.add_argument("--max-depth", type=int, default=2)
    p_dirs.set_defaults(func=cmd_suggest_dirs)

    p_branch = sub.add_parser("prepare-branch", help="Pull main and create branch named after task key")
    p_branch.add_argument("--repo-key", required=True, choices=VALID_REPO_KEYS)
    p_branch.add_argument("--branch", required=True, help="Task key branch name, e.g. PA-17319")
    p_branch.set_defaults(func=cmd_prepare_branch)

    p_copy = sub.add_parser("copy-artifacts", help="Copy files into target directory in repository")
    p_copy.add_argument("--repo-key", required=True, choices=VALID_REPO_KEYS)
    p_copy.add_argument("--target-dir", required=True, help="Relative directory inside repository")
    p_copy.add_argument("--files", nargs="+", required=True, help="Absolute or relative paths of artifacts to copy")
    p_copy.set_defaults(func=cmd_copy_artifacts)

    p_commit = sub.add_parser("commit", help="Commit copied files in branch with task key message (never pushes)")
    p_commit.add_argument("--repo-key", required=True, choices=VALID_REPO_KEYS)
    p_commit.add_argument("--branch", required=True, help="Task key branch name and commit message")
    p_commit.add_argument("--files", nargs="+", required=True, help="Repository-relative file paths to stage and commit")
    p_commit.set_defaults(func=cmd_commit)

    p_url = sub.add_parser("resolve-url", help="Pull main after merge and resolve GitLab directory URL")
    p_url.add_argument("--repo-key", required=True, choices=VALID_REPO_KEYS)
    p_url.add_argument("--target-dir", required=True, help="Relative directory inside repository")
    p_url.set_defaults(func=cmd_resolve_url)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
