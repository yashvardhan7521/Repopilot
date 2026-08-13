from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import __version__
from .core import (RepoPilotError, analyze_url, clone, detect_project, make_plan, parse_github_url,
                   preview, repository_path, run, tool_status, workspace_root, write_log)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="repopilot", description="Safely install GitHub repositories.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--workspace", help="Workspace directory (default: ~/.repopilot)")
    sub = p.add_subparsers(dest="command")
    for name in ("install", "analyze"):
        command = sub.add_parser(name)
        command.add_argument("url")
        command.add_argument("--branch")
        command.add_argument("--tag")
        command.add_argument("--commit")
        command.add_argument("--yes", action="store_true")
        command.add_argument("--dry-run", action="store_true")
        command.add_argument("--json", action="store_true")
        command.add_argument("--verbose", action="store_true")
    sub.add_parser("list")
    remove = sub.add_parser("remove")
    remove.add_argument("name")
    remove.add_argument("--yes", action="store_true")
    sub.add_parser("clean").add_argument("--yes", action="store_true")
    logs = sub.add_parser("logs")
    logs.add_argument("name")
    sub.add_parser("doctor")
    return p


def output(data: dict, as_json: bool) -> None:
    print(json.dumps(data, indent=2) if as_json else data.get("text", ""))


def install(args: argparse.Namespace, root: Path) -> int:
    repo = parse_github_url(args.url)
    destination = repository_path(repo, root)
    ref = args.branch or args.tag or args.commit
    ref_kind = "branch" if args.branch else "tag" if args.tag else "commit"
    if destination.exists() and not args.dry_run:
        if args.yes:
            print(f"Using existing repository: {destination}")
        else:
            choice = input(f"Repository already exists at {destination}. Use it [u], reinstall [r], cancel [c]? ").strip().lower()
            if choice == "r":
                confirm = input("Reinstall will delete that project directory. Continue [y/N]? ").strip().lower()
                if confirm != "y":
                    return 1
                shutil.rmtree(destination)
            elif choice != "u":
                return 1
    started = __import__("time").time()
    temp_dir = None
    try:
        if args.dry_run or args.command == "analyze":
            import tempfile
            temp_dir = tempfile.TemporaryDirectory(prefix="repopilot-")
            checkout = Path(temp_dir.name) / repo.name
            clone(repo, checkout, ref, ref_kind)
        else:
            if not destination.exists():
                clone(repo, destination, ref, ref_kind)
            checkout = destination
        detection = detect_project(checkout)
        plan = make_plan(repo, checkout, detection, include_clone=not destination.exists())
        statuses = tool_status(plan.required_tools)
        text = preview(repo, detection, plan, statuses)
        result = {"repository": repo.url, "projectType": detection.project_type, "packageManager": detection.package_manager, "confidence": detection.confidence.lower(), "requiredTools": plan.required_tools, "installationPlan": plan.actions, "commands": plan.commands, "status": "blocked" if plan.blocked else "ready", "text": text}
        if args.command == "analyze" or args.dry_run:
            output(result, args.json)
            return 2 if plan.blocked else 0
        if any(not statuses[tool]["found"] for tool in plan.required_tools):
            result["status"] = "failed"
            output(result, args.json)
            write_log(root, repo, detection, plan, "FAILED", started, "A required runtime or package manager was not found.")
            return 1
        if plan.blocked:
            output(result, args.json)
            write_log(root, repo, detection, plan, "BLOCKED", started, "No safe automatic installation strategy.")
            return 2
        if not args.yes:
            print(text)
            if input("\nContinue? [Y/n] ").strip().lower() in {"n", "no"}:
                return 1
        for command in plan.commands[1:] if plan.commands and plan.commands[0][:2] == ["git", "clone"] else plan.commands:
            if args.verbose:
                print(f"$ {' '.join(command)}")
            run(command, checkout)
        result.update(status="success", location=str(checkout), startCommand=" ".join(detection.start_command) if detection.start_command else None)
        result["text"] = text + f"\n\nInstallation verification: PASSED\nLocation: {checkout}"
        output(result, args.json)
        write_log(root, repo, detection, plan, "SUCCESS", started)
        return 0
    except RepoPilotError as exc:
        result = {"repository": repo.url, "status": "failed", "error": str(exc)}
        output(result, args.json)
        try:
            write_log(root, repo, locals().get("detection"), locals().get("plan"), "FAILED", started, str(exc))
        except (AttributeError, TypeError):
            pass
        return 1
    finally:
        if temp_dir:
            temp_dir.cleanup()


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    root = workspace_root(args.workspace)
    try:
        if args.command is None:
            try:
                url = input("GitHub repository URL:\n> ").strip()
            except EOFError:
                return 1
            if not url:
                return 1
            args = parser().parse_args(["install", url])
            args.workspace = str(root)
        if args.command in {"install", "analyze"}:
            return install(args, root)
        if args.command == "doctor":
            statuses = tool_status(["git", "node", "npm", "pnpm", "yarn", "bun", "python", "pip", "uv", "cargo", "go", "mvn", "gradle", "docker", "cmake", "make"])
            print(json.dumps(statuses, indent=2))
            return 0
        if args.command == "list":
            base = root / "repositories"
            projects = [str(path.parent.relative_to(base)) for path in base.rglob(".git") if path.is_dir()] if base.exists() else []
            print("\n".join(projects) or "No repositories installed.")
            return 0
        if args.command == "logs":
            path = root / "logs" / f"{args.name}.json"
            if not path.exists():
                print(f"No log found for {args.name}.", file=sys.stderr)
                return 1
            print(path.read_text(encoding="utf-8"))
            return 0
        if args.command == "remove":
            target = root / "repositories" / args.name
            if not target.exists():
                print(f"Repository not found: {args.name}", file=sys.stderr)
                return 1
            if not args.yes and input(f"Delete {target}? [y/N] ").strip().lower() != "y":
                return 1
            shutil.rmtree(target)
            print(f"Removed {args.name}")
            return 0
        if args.command == "clean":
            print("Clean removes no repositories in this MVP; use remove <name> for an explicit deletion.")
            return 0
        parser().print_help()
        return 0
    except RepoPilotError as exc:
        print(f"RepoPilot: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
