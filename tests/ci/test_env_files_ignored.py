"""TEST-SEC-07: secret env files reach neither git nor the Docker image.

The repo is public and the Dockerfile runs `COPY . ./`, so an env file missing
from .gitignore or .dockerignore can leak exchange keys. Compose `env_file`
entries are read from the compose files: a new service is covered automatically.
Only file names are used here; no env file is opened.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]

# Real env files that no compose file names.
OTHER_ENV_FILES = {
    ".env.local",
    ".env.openrouter",
    ".env.production.bak.20260101-000000",  # deploy/rotate-credentials.sh backup
    ".env.railway",
    ".env.research",
    "scripts/.env.supabase",
}
TEMPLATES = {
    ".env.example",
    ".env.testnet.example",
    "deploy/.env.production.example",
    "deploy/.env.production.long.example",
    "deploy/.env.production.scalp.example",
    "deploy/.env.research.example",
    "frontend/.env.example",
    "u2algo-site/.env.example",
}


def _compose_env_files() -> set[str]:
    found = set()
    for compose in ROOT.glob("docker-compose*.yml"):
        services = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]
        for service in services.values():
            entries = service.get("env_file", [])
            for entry in [entries] if isinstance(entries, str) else entries:
                found.add(entry if isinstance(entry, str) else entry["path"])
    return found


ENV_FILES = sorted(_compose_env_files() | OTHER_ENV_FILES)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    """Docker semantics: root-anchored, `*` stays in one segment, `**/` spans any."""
    tokens = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern.strip("/"))
    # A match on a parent directory covers everything below it.
    return re.compile("".join(tokens.get(p, re.escape(p)) for p in parts) + "(?:/.*)?")


def _docker_excludes(path: str, dockerignore: str) -> bool:
    excluded = False
    for line in dockerignore.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if _pattern_regex(line.removeprefix("!")).fullmatch(path):
            excluded = not line.startswith("!")  # last matching line wins
    return excluded


def test_compose_scan_finds_the_demo_env_file():
    assert {".env.demo", ".env.production", ".env.testnet"} <= _compose_env_files()


@pytest.mark.parametrize("path", ENV_FILES)
def test_env_file_is_git_ignored(path):
    result = _git("-c", "core.excludesFile=/dev/null", "check-ignore", "-q", path)
    assert result.returncode == 0, f"{path} is not git-ignored {result.stderr}"


@pytest.mark.parametrize("path", ENV_FILES)
def test_env_file_is_excluded_from_docker_context(path):
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert _docker_excludes(path, dockerignore), f"{path} would be copied into the image"


def test_only_example_env_files_are_tracked():
    tracked = _git("ls-files", "--", ":(glob)**/.env*").stdout.split()
    assert set(tracked) >= TEMPLATES
    assert [p for p in tracked if not p.endswith(".example")] == []


def test_docker_pattern_matcher_follows_docker_rules():
    assert not _docker_excludes("scripts/.env", ".env")  # no slash still means root only
    assert _docker_excludes("scripts/.env", "**/.env")
    assert _docker_excludes(".env", "**/.env")
    assert _docker_excludes("desk/a/b.md", "desk/")
    assert not _docker_excludes(".env.example", ".env.*\n!.env.example")
