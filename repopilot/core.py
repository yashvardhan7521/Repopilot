"""RepoPilot's small, testable installation engine."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse


class RepoPilotError(Exception):
    pass


@dataclass(frozen=True)
class Repository:
    url: str
    owner: str
    name: str


@dataclass
class Detection:
    project_type: str
    confidence: str
    reason: list[str] = field(default_factory=list)
    package_manager: str | None = None
    project_kind: str | None = None
    files: list[str] = field(default_factory=list)
    start_command: list[str] | None = None
    required_tools: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)


@dataclass
class Plan:
    repository: str
    project_type: str
    package_manager: str | None
    confidence: str
    required_tools: list[str]
    actions: list[str]
    commands: list[list[str]]
    risks: list[str]
    start_command: list[str] | None = None
    blocked: bool = False


def parse_github_url(value: str) -> Repository:
    """Accept only canonical GitHub repository URLs, never issue-like paths."""
    raw = value.strip()
    parsed = urlparse(raw)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        raise RepoPilotError("Use an HTTPS GitHub repository URL.")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2 or any(part in {"issues", "pull", "pulls", "commit", "commits", "tree", "blob", "actions"} for part in parts):
        raise RepoPilotError("The URL must look like https://github.com/owner/repository.")
    owner, name = parts
    if name.endswith(".git"):
        name = name[:-4]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not name:
        raise RepoPilotError("The GitHub owner or repository name is invalid.")
    return Repository(f"https://github.com/{owner}/{name}.git", owner, name)


def workspace_root(value: str | None = None) -> Path:
    return Path(value).expanduser() if value else Path.home() / ".repopilot"


def repository_path(repo: Repository, root: Path) -> Path:
    return root / "repositories" / "github.com" / repo.owner / repo.name


def _files(root: Path) -> set[str]:
    ignored = {".git", ".venv", "node_modules", "target", "dist", "build", "__pycache__"}
    found: set[str] = set()
    for path in root.rglob("*"):
        if any(part in ignored for part in path.parts):
            continue
        if path.is_file():
            found.add(path.relative_to(root).as_posix())
    return found


def _has(files: set[str], *names: str) -> str | None:
    for name in names:
        if name in files:
            return name
    return None


def detect_project(root: Path) -> Detection:
    files = _files(root)
    top = {Path(name).name for name in files}
    reasons: list[str] = []

    package = root / "package.json"
    if "package.json" in top:
        reasons.append("package.json found")
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
            reasons.append("package.json could not be read")
        locks = [name for name, manager in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("package-lock.json", "npm"), ("bun.lock", "bun"), ("bun.lockb", "bun")) if name in top]
        if locks:
            reasons.append(f"{', '.join(locks)} found")
        manager = None
        if len(locks) == 1:
            manager = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm", "bun.lock": "bun", "bun.lockb": "bun"}[locks[0]]
        elif not locks:
            manager = "npm"
            reasons.append("no lockfile found; npm is the conservative default")
        elif len(locks) > 1:
            reasons.append("multiple lockfiles conflict")
        scripts = data.get("scripts", {}) if isinstance(data, dict) else {}
        kind = "web application" if any(key in scripts for key in ("dev", "start")) else "library/package"
        if isinstance(data, dict) and data.get("workspaces"):
            kind = "monorepo"
        if isinstance(scripts, dict) and "bin" in data:
            kind = "CLI"
        start = None
        if isinstance(scripts, dict):
            if "dev" in scripts:
                start = [manager or "npm", "run", "dev"]
            elif "start" in scripts:
                start = [manager or "npm", "start"]
        if "tsconfig.json" in top:
            reasons.append("tsconfig.json found")
        return Detection("Node.js / TypeScript" if "tsconfig.json" in top else "Node.js", "High" if len(locks) <= 1 else "Medium", reasons, manager, kind, sorted(files), start, [manager or "node", "node" if manager != "bun" else "bun"], ["package lifecycle scripts may execute during dependency installation"])

    if any(name in top for name in ("pyproject.toml", "requirements.txt", "Pipfile", "setup.py", "setup.cfg")):
        marker = _has(files, "uv.lock", "poetry.lock", "requirements.txt", "pyproject.toml", "Pipfile", "setup.py", "setup.cfg") or "Python configuration"
        reasons.append(f"{marker} found")
        manager = "uv" if "uv.lock" in top else "poetry" if "poetry.lock" in top else "pip"
        kind = "library/package" if "pyproject.toml" in top or "setup.py" in top else "application"
        return Detection("Python", "High", reasons, manager, kind, sorted(files), None, ["python", manager], ["Python dependencies are installed in an isolated .venv"])

    if "Cargo.toml" in top:
        reasons.append("Cargo.toml found")
        kind = "workspace" if "workspace" in (root / "Cargo.toml").read_text(encoding="utf-8", errors="replace") else "Cargo project"
        return Detection("Rust", "High", reasons, "cargo", kind, sorted(files), ["cargo", "run"] if "src/main.rs" in files else None, ["cargo"], [])
    if "go.mod" in top:
        reasons.append("go.mod found")
        return Detection("Go", "High", reasons, "go", "Go module", sorted(files), ["go", "run", "."], ["go"], [])
    if "pom.xml" in top or "build.gradle" in top or "build.gradle.kts" in top:
        marker = "pom.xml" if "pom.xml" in top else "Gradle build file"
        reasons.append(f"{marker} found")
        manager = "maven" if "pom.xml" in top else "gradle"
        return Detection("Java", "High", reasons, manager, "Java application/library", sorted(files), None, ["mvn" if manager == "maven" else "gradle"], [])
    if any(name.endswith((".csproj", ".fsproj", ".sln")) for name in top):
        reasons.append(".NET project file found")
        return Detection(".NET", "High", reasons, "dotnet", ".NET project", sorted(files), None, ["dotnet"], [])
    if "composer.json" in top:
        return Detection("PHP", "High", ["composer.json found"], "composer", "PHP package", sorted(files), None, ["composer"], ["Composer scripts may execute during installation"])
    if "Gemfile" in top or any(name.endswith(".gemspec") for name in top):
        return Detection("Ruby", "High", ["Gemfile or gemspec found"], "bundle", "Ruby project", sorted(files), None, ["bundle"], [])
    if "Dockerfile" in top or any(name in top for name in ("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")):
        return Detection("Docker", "High", ["Docker configuration found"], "docker", "containerized project", sorted(files), ["docker", "compose", "up"] if any(name in top for name in ("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")) else None, ["docker"], ["Docker commands can build images and start services"])
    if any(name in top for name in ("CMakeLists.txt", "Makefile", "configure", "meson.build")):
        reasons.append("native build file found")
        if "Makefile" in top:
            reasons.append("Makefile found")
        return Detection("C/C++ or Make-based", "Medium", reasons, "make" if "Makefile" in top else "cmake", "native project", sorted(files), None, ["make" if "Makefile" in top else "cmake"], ["Build files are repository code and require review before execution"])
    return Detection("Unknown", "Low", ["No supported dependency, build, or package configuration was detected"], None, None, sorted(files), None, [], [])


def make_plan(repo: Repository, root: Path, detection: Detection, include_clone: bool = True) -> Plan:
    actions = ["Clone repository"] if include_clone else []
    commands: list[list[str]] = [["git", "clone", repo.url, str(root)]] if include_clone else []
    risks = list(detection.risks)
    blocked = detection.project_type == "Unknown"
    if detection.project_type.startswith("Node.js"):
        manager = detection.package_manager
        if not manager:
            blocked = True
            risks.append("No single package manager could be selected because lockfiles are missing or conflicting")
        else:
            command = {"npm": ["npm", "ci"] if (root / "package-lock.json").exists() else ["npm", "install"], "pnpm": ["pnpm", "install", "--frozen-lockfile"], "yarn": ["yarn", "install", "--frozen-lockfile"], "bun": ["bun", "install", "--frozen-lockfile"]}[manager]
            actions += [f"Verify {manager}", f"Run {' '.join(command)}", "Verify package files"]
            commands += [[manager, "--version"], command]
    elif detection.project_type == "Python":
        actions += ["Verify Python", "Create isolated .venv", "Install Python dependencies", "Verify environment"]
        commands += [["python", "--version"], ["python", "-m", "venv", ".venv"]]
        python = str(root / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"))
        if detection.package_manager == "uv":
            commands += [["uv", "sync"]]
        elif detection.package_manager == "poetry":
            commands += [["poetry", "install"]]
        elif (root / "requirements.txt").exists():
            commands += [[python, "-m", "pip", "install", "-r", "requirements.txt"]]
        else:
            commands += [[python, "-m", "pip", "install", "-e", "."]]
    elif detection.project_type == "Rust":
        actions += ["Verify Cargo", "Build project", "Verify build"]
        commands += [["cargo", "--version"], ["cargo", "build"]]
    elif detection.project_type == "Go":
        actions += ["Verify Go", "Build module", "Verify build"]
        commands += [["go", "version"], ["go", "build", "./..."]]
    elif detection.project_type == "Java":
        tool = "mvn" if detection.package_manager == "maven" else "gradle"
        actions += [f"Verify {tool}", "Build project", "Verify build"]
        commands += [[tool, "--version"], [tool, "-B", "package", "-DskipTests"] if tool == "mvn" else [tool, "build"]]
    elif detection.project_type == "Docker":
        actions += ["Verify Docker", "Validate/build container configuration"]
        commands += [["docker", "--version"], ["docker", "compose", "config"] if detection.start_command else ["docker", "build", "."]]
    elif detection.project_type == "C/C++ or Make-based":
        blocked = True
        risks.append("Automatic Make/CMake execution is blocked in the MVP; inspect and run the build manually")
    else:
        blocked = True
    return Plan(repo.url, detection.project_type, detection.package_manager, detection.confidence, detection.required_tools, actions, commands, risks, detection.start_command, blocked)


def tool_status(tools: Iterable[str]) -> dict[str, dict[str, str | bool]]:
    result = {}
    for tool in tools:
        path = shutil.which(tool)
        version = ""
        if path:
            try:
                output = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=5, check=False)
                version = (output.stdout or output.stderr).splitlines()[0][:120] if (output.stdout or output.stderr) else "found"
            except (OSError, subprocess.SubprocessError):
                version = "found"
        result[tool] = {"found": bool(path), "version": version}
    return result


def command_risk(command: list[str]) -> str:
    text = " ".join(command).lower()
    if any(token in text for token in ("sudo", " rm ", "rm -rf", "del /s", "format ", ".ssh", "credential", "passwd", "password", "secret")):
        return "BLOCKED"
    if command and command[0] in {"npm", "pnpm", "yarn", "bun", "pip", "uv", "poetry", "docker", "mvn", "gradle", "make", "cmake"}:
        return "REVIEW"
    return "SAFE"


def preview(repo: Repository, detection: Detection, plan: Plan, statuses: dict) -> str:
    lines = ["RepoPilot", "", f"Repository: {repo.url}", f"Detected: {detection.project_type}", f"Confidence: {detection.confidence}"]
    if detection.package_manager:
        lines.append(f"Package manager: {detection.package_manager}")
    lines += ["", "Required tools:"]
    lines += [f"  {'✓' if statuses.get(tool, {}).get('found') else '✗'} {tool}" for tool in plan.required_tools]
    lines += ["", "Planned actions:"]
    lines += [f"  {i}. {item}" for i, item in enumerate(plan.actions, 1)]
    if plan.risks:
        lines += ["", "Potential risks:"] + [f"  - {risk}" for risk in plan.risks]
    if plan.blocked:
        lines += ["", "Status: BLOCKED — no safe automatic installation strategy is available."]
    return "\n".join(lines)


def clone(repo: Repository, destination: Path, ref: str | None = None, ref_kind: str = "branch") -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = ["git", "clone"]
    if ref and ref_kind in {"branch", "tag"}:
        command += ["--branch", ref]
    command += [repo.url, str(destination)]
    run(command, destination.parent)
    if ref and ref_kind == "commit":
        run(["git", "checkout", ref], destination)


def run(command: list[str], cwd: Path, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    risk = command_risk(command)
    if risk == "BLOCKED":
        raise RepoPilotError(f"Blocked unsafe command: {' '.join(command)}")
    try:
        completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise RepoPilotError(f"Required executable was not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RepoPilotError(f"Command timed out after {timeout}s: {' '.join(command)}") from exc
    if completed.returncode:
        detail = (completed.stderr or completed.stdout or "No diagnostic output").strip()[-2000:]
        raise RepoPilotError(f"Command failed ({completed.returncode}): {' '.join(command)}\n{detail}")
    return completed


def write_log(root: Path, repo: Repository, detection: Detection, plan: Plan, status: str, started: float, error: str | None = None) -> Path:
    log_dir = root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    record = {"repository": repo.url, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "project_type": detection.project_type, "package_manager": detection.package_manager, "commands": plan.commands, "duration_seconds": round(time.time() - started, 2), "status": status, "error": error}
    path = log_dir / f"{repo.owner}-{repo.name}.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def analyze_url(url: str, root: Path) -> tuple[Repository, Detection, Plan]:
    repo = parse_github_url(url)
    with tempfile.TemporaryDirectory(prefix="repopilot-") as temp:
        checkout = Path(temp) / repo.name
        clone(repo, checkout)
        detection = detect_project(checkout)
        plan = make_plan(repo, checkout, detection)
    return repo, detection, plan
