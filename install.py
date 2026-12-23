#!/usr/bin/env python3
"""Interactive installer and configurator for the ai-angit skill.

Configures local paths to the assortment and airflow_sandbox Git repositories in
~/.ai-angit/config.json and optionally installs the skill directory into Cursor,
Claude Code, or a project skills folder.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_NAME = "peremesti-v-repozitorii"
REPO_ROOT = Path(__file__).resolve().parent
SKILL_SOURCE = REPO_ROOT / ".agents" / "skills" / SKILL_NAME
CONFIG_PATH = Path.home() / ".ai-angit" / "config.json"


def is_git_repo(path: Path) -> bool:
    """Return True if path is a valid Git working tree."""
    if not path.is_dir():
        return False
    res = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return res.returncode == 0 and res.stdout.strip() == "true"


def detect_repo_candidate(name: str) -> Path | None:
    """Look for a sibling or nearby Git repository with the given folder name."""
    search_roots = [
        REPO_ROOT.parent,
        REPO_ROOT.parent.parent,
        Path.home() / "Projects",
        Path.home() / "Dropbox" / "Projects",
        Path.home() / "git",
    ]
    for root in search_roots:
        candidate = root / name
        if is_git_repo(candidate):
            return candidate.resolve()
    return None


def load_existing_config() -> dict:
    """Load existing ~/.ai-angit/config.json if present."""
    if not CONFIG_PATH.exists():
        return {"repos": {}}
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            data.setdefault("repos", {})
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"repos": {}}


def prompt_repo_path(label: str, repo_name: str, default_path: str | None) -> Path:
    """Prompt the user until a valid Git repository path is entered."""
    while True:
        suffix = f" [{default_path}]" if default_path else ""
        raw = input(f"Путь к локальному репозиторию {label}{suffix}: ").strip().strip('"').strip("'")
        if not raw and default_path:
            raw = default_path
        if not raw:
            print("Путь не может быть пустым. Попробуй ещё раз.")
            continue
        candidate = Path(raw).expanduser().resolve()
        if is_git_repo(candidate):
            return candidate
        print(f"Каталог не является Git-репозиторием: {candidate}")
        retry = input("Сохранить путь принудительно? (y/N): ").strip().lower()
        if retry in ("y", "yes", "д", "да"):
            return candidate


def prompt_optional_subdir(label: str, default_val: str | None) -> str | None:
    """Prompt for an optional default subdirectory inside a repository."""
    suffix = f" [{default_val}]" if default_val else " [пропустить]"
    raw = input(f"Подкаталог по умолчанию в {label} (необязательно){suffix}: ").strip()
    if not raw:
        return default_val
    if raw == "-":
        return None
    return raw.replace("\\", "/").strip("/")


def save_config(cfg: dict) -> None:
    """Write ~/.ai-angit/config.json."""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG_PATH.open("w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def install_skill_to(dest_skills_root: Path) -> Path:
    """Copy the skill folder into dest_skills_root/peremesti-v-repozitorii."""
    if not SKILL_SOURCE.is_dir():
        raise FileNotFoundError(f"Skill source directory not found: {SKILL_SOURCE}")
    dest = dest_skills_root.expanduser().resolve() / SKILL_NAME
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(SKILL_SOURCE, dest)
    return dest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install and configure the ai-angit skill")
    parser.add_argument("--assortment", help="Local path to assortment repository")
    parser.add_argument("--airflow-sandbox", dest="airflow_sandbox", help="Local path to airflow_sandbox repository")
    parser.add_argument("--assortment-subdir", dest="assortment_subdir", help="Optional default subdir in assortment")
    parser.add_argument("--airflow-subdir", dest="airflow_subdir", help="Optional default subdir in airflow_sandbox")
    parser.add_argument(
        "--target",
        action="append",
        dest="targets",
        help="Skills root directory to install into (can be passed multiple times), e.g. ~/.cursor/skills",
    )
    parser.add_argument("--non-interactive", action="store_true", help="Do not prompt interactively")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_existing_config()
    repos = cfg.setdefault("repos", {})

    existing_assortment = repos.get("assortment", {}).get("path")
    existing_airflow = repos.get("airflow_sandbox", {}).get("path")
    existing_assortment_sub = repos.get("assortment", {}).get("default_subdir")
    existing_airflow_sub = repos.get("airflow_sandbox", {}).get("default_subdir")

    detected_assortment = detect_repo_candidate("assortment")
    detected_airflow = detect_repo_candidate("airflow_sandbox")

    default_assortment = args.assortment or existing_assortment or (str(detected_assortment) if detected_assortment else None)
    default_airflow = args.airflow_sandbox or existing_airflow or (str(detected_airflow) if detected_airflow else None)

    if args.non_interactive:
        if not default_assortment or not default_airflow:
            print("В неинтерактивном режиме необходимо указать --assortment и --airflow-sandbox.", file=sys.stderr)
            sys.exit(1)
        assortment_path = Path(default_assortment).expanduser().resolve()
        airflow_path = Path(default_airflow).expanduser().resolve()
        assortment_sub = args.assortment_subdir if args.assortment_subdir is not None else existing_assortment_sub
        airflow_sub = args.airflow_subdir if args.airflow_subdir is not None else existing_airflow_sub
    else:
        print("Настройка скилла ai-angit (peremesti-v-repozitorii)")
        print(f"Файл конфигурации: {CONFIG_PATH}\n")
        assortment_path = prompt_repo_path("assortment", "assortment", default_assortment)
        assortment_sub = prompt_optional_subdir("assortment (например, upk)", args.assortment_subdir or existing_assortment_sub)
        airflow_path = prompt_repo_path("airflow_sandbox", "airflow_sandbox", default_airflow)
        airflow_sub = prompt_optional_subdir("airflow_sandbox (например, dags/upk/kart.an)", args.airflow_subdir or existing_airflow_sub)

    repos["assortment"] = {"path": str(assortment_path)}
    if assortment_sub:
        repos["assortment"]["default_subdir"] = assortment_sub.replace("\\", "/").strip("/")

    repos["airflow_sandbox"] = {"path": str(airflow_path)}
    if airflow_sub:
        repos["airflow_sandbox"]["default_subdir"] = airflow_sub.replace("\\", "/").strip("/")

    save_config(cfg)
    print(f"\nКонфигурация сохранена в {CONFIG_PATH}")

    targets: list[Path] = []
    if args.targets:
        targets = [Path(t) for t in args.targets]
    elif not args.non_interactive:
        default_cursor_skills = Path.home() / ".cursor" / "skills"
        print("\nКуда установить копию скилла?")
        print(f"1 - Личный каталог скиллов Cursor ({default_cursor_skills})")
        print("2 - Указать другой каталог (например, <проект>/.cursor/skills)")
        print("3 - Не копировать (использовать прямо из этого репозитория)")
        choice = input("Выбор [1]: ").strip() or "1"
        if choice == "1":
            targets.append(default_cursor_skills)
        elif choice == "2":
            custom = input("Путь к каталогу skills: ").strip().strip('"').strip("'")
            if custom:
                targets.append(Path(custom))

    for target_root in targets:
        installed = install_skill_to(target_root)
        print(f"Скилл установлен в {installed}")

    print("\nГотово. Перезапусти или начни новую сессию чата, чтобы среда подхватила скилл.")


if __name__ == "__main__":
    main()
