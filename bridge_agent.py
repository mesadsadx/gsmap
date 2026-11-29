#!/usr/bin/env python3
"""Opt-in GitHub Issues task bridge for one local project.

Requires GitHub CLI (`gh auth login`) and a PRIVATE task repository.  The
service never executes shell text supplied in an issue.  Only fixed actions
are accepted; code execution / mutations require confirmation on this PC.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

MAX_OUTPUT = 40_000
MAX_FILE = 60_000
TASK_LABEL = "gsmap-bridge"
READ_ACTIONS = {"git_status", "git_diff_stat", "git_log", "read_file"}
APPROVAL_ACTIONS = {"run_tests"}
DENY_PARTS = {".git", ".env", ".ssh", "secrets", "credentials", "auth.json"}


def command(argv, cwd=None, timeout=20):
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    output = (proc.stdout + ("\n" + proc.stderr if proc.stderr else ""))[:MAX_OUTPUT]
    return proc.returncode, output


def gh(endpoint, method="GET", fields=None, timeout=25):
    argv = ["gh", "api", "--method", method, endpoint]
    for key, value in (fields or {}).items():
        argv.extend(["-f", f"{key}={value}"])
    rc, output = command(argv, timeout=timeout)
    if rc:
        raise RuntimeError(f"GitHub API returned {rc}: {output[:800]}")
    return json.loads(output) if output.strip() else None


def safe_file(root, name):
    if not isinstance(name, str) or not name or len(name) > 240:
        raise ValueError("Invalid file path")
    relative = Path(name)
    if relative.is_absolute() or any(part in DENY_PARTS or part.startswith(".env")
                                     for part in relative.parts):
        raise ValueError("File path is not allowed")
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError("Not a regular file inside the project")
    if target.stat().st_size > MAX_FILE:
        raise ValueError("File exceeds 60 KB limit")
    return target


def perform(task, root, approve):
    action = task.get("action")
    if action not in READ_ACTIONS | APPROVAL_ACTIONS:
        raise ValueError("Action not allowed")
    if action in APPROVAL_ACTIONS and not approve(task):
        return "DECLINED locally; nothing executed"
    if action == "git_status":
        rc, output = command(["git", "status", "--short", "--branch"], cwd=root)
    elif action == "git_diff_stat":
        rc, output = command(["git", "diff", "--stat"], cwd=root)
    elif action == "git_log":
        rc, output = command(["git", "log", "-5", "--oneline"], cwd=root)
    elif action == "read_file":
        path = safe_file(root, task.get("path"))
        return path.read_text(encoding="utf-8", errors="replace")[:MAX_OUTPUT]
    else:
        # Running project tests executes local code and is never automatic.
        rc, output = command([sys.executable, "-m", "unittest", "discover", "-s",
                              "tests", "-v"], cwd=root, timeout=120)
    return f"exit={rc}\n{output}"


def terminal_approval(task):
    print(f"\nAPPROVAL REQUIRED: {task.get('action')} (GitHub issue task)")
    print("Project tests can execute arbitrary code from your checkout.")
    return input("Allow once? Type YES: ").strip() == "YES"


def poll(repo, root, owner):
    issues = gh(f"repos/{repo}/issues?state=open&labels={TASK_LABEL}&per_page=20")
    for issue in issues:
        if "pull_request" in issue:
            continue
        number = issue["number"]
        if issue.get("user", {}).get("login", "").casefold() != owner.casefold():
            print(f"Skipping #{number}: unexpected task author", flush=True)
            continue
        try:
            body = issue.get("body") or ""
            task = json.loads(body)
            if not isinstance(task, dict) or task.get("version") != 1:
                raise ValueError("Expected JSON object with version=1")
            if set(task) - {"version", "action", "path"}:
                raise ValueError("Unrecognized task keys")
            result = perform(task, root, terminal_approval)
        except Exception as exc:
            result = f"ERROR: {type(exc).__name__}: {exc}"
        text = f"Bridge result for issue #{number}:\n\n```text\n{result[:MAX_OUTPUT]}\n```"
        # Comment first; close only if response was successfully recorded.
        gh(f"repos/{repo}/issues/{number}/comments", method="POST", fields={"body": text})
        gh(f"repos/{repo}/issues/{number}", method="PATCH", fields={"state": "closed"})
        print(f"Processed #{number}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="PRIVATE owner/repo for task issues")
    parser.add_argument("--project", default="/home/metal/projects/gsmap")
    parser.add_argument("--interval", type=int, default=15)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("Expected owner/repo")
    if not 10 <= args.interval <= 300:
        parser.error("interval must be 10..300 seconds")
    root = Path(args.project).resolve(strict=True)
    if not root.is_dir() or not (root / ".git").exists():
        parser.error("Project must be an existing git checkout")
    info = gh(f"repos/{args.repo}")
    if not info.get("private"):
        parser.error("Task repository must be private; refusing public logs")
    owner = args.repo.split("/", 1)[0]
    print(f"Bridge running. Private queue={args.repo}, project={root}, poll={args.interval}s")
    print("Automatic: git_status, git_diff_stat, git_log, read_file (max 60 KB).")
    print("Confirmation: run_tests. No arbitrary shell command endpoint.")
    try:
        while True:
            try:
                poll(args.repo, root, owner)
            except Exception as exc:
                print(f"Poll error: {exc}", file=sys.stderr, flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
