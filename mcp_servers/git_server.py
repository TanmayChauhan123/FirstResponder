"""MCP server: read-only view of the demo repo's deploy/config history.

By default it reads the repo from the Docker volume via a throw-away container, so no host
paths are needed. Set DEMO_REPO_PATH to read a local clone instead.
"""
import asyncio
import os
import re
import subprocess
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP

from mcp_common import clamp, safe_tool, truncate

mcp = FastMCP("firstresponder-git")
REPO_PATH = os.getenv("DEMO_REPO_PATH", "")
REPO_VOLUME = os.getenv("DEMO_REPO_VOLUME", "first-responder_demo-repo")
GIT_IMAGE = os.getenv("GIT_IMAGE", "first-responder-injector")
_REV_RE = re.compile(r"^(HEAD(~\d{1,3})?|[0-9a-fA-F]{4,40})$")
_PATH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,100}$")


def run_git(args: list[str]) -> str:
    if REPO_PATH:
        cmd = ["git", "-c", "safe.directory=*", "-C", REPO_PATH, *args]
    else:
        cmd = ["docker", "run", "--rm", "-v", f"{REPO_VOLUME}:/repo:ro",
               "--entrypoint", "git", GIT_IMAGE, "-C", "/repo", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[:500] or "git failed")
    return proc.stdout


async def git(*args: str) -> str:
    return await asyncio.to_thread(run_git, list(args))


def check_path(path: str) -> str:
    if path and (not _PATH_RE.match(path) or ".." in path):
        raise ValueError("invalid path")
    return path


def age(iso: str) -> str:
    delta = datetime.now(timezone.utc) - datetime.fromisoformat(iso)
    secs = int(delta.total_seconds())
    if secs < 3600:
        return f"{secs // 60} min ago"
    if secs < 86400:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} d ago"


@mcp.tool()
@safe_tool
async def recent_commits(limit: int = 10, since_hours: int = 0, path: str = "") -> str:
    """List recent commits to the deployed configuration repo, newest first, with author,
    UTC time, age, subject and changed files. Look for changes shortly before an incident began.
    since_hours: only commits newer than this (0 = no limit). path: e.g. orders/config.yaml."""
    limit, path = clamp(limit, 1, 30), check_path(path)
    args = ["log", f"-n{limit}", "--name-only",
            "--pretty=format:COMMIT%x1f%h%x1f%an%x1f%aI%x1f%s"]
    if since_hours > 0:
        args.append(f"--since={clamp(since_hours, 1, 24 * 365)} hours ago")
    if path:
        args += ["--", path]
    out = await git(*args)
    commits, current = [], None
    for line in out.splitlines():
        if line.startswith("COMMIT\x1f"):
            _, sha, author, iso, subject = line.split("\x1f", 4)
            current = {"sha": sha, "author": author, "time_utc": iso, "age": age(iso),
                       "subject": subject, "files": []}
            commits.append(current)
        elif line.strip() and current:
            current["files"].append(line.strip())
    if not commits:
        return "No commits match."
    return "\n".join(f"{c['sha']} | {c['time_utc']} ({c['age']}) | {c['author']} | {c['subject']}"
                     f" | files: {', '.join(c['files']) or '-'}" for c in commits)


@mcp.tool()
@safe_tool
async def show_commit(revision: str = "HEAD") -> str:
    """Show one commit in full: message, author, time, changed files and the exact diff.
    revision: a short sha from recent_commits, or HEAD / HEAD~1."""
    if not _REV_RE.match(revision or ""):
        raise ValueError("revision must be a hex sha or HEAD / HEAD~N")
    out = await git("show", "--no-color", "--format=fuller", "--stat", "--patch", revision)
    return truncate(out, 6000)


@mcp.tool()
@safe_tool
async def file_history(path: str, limit: int = 5) -> str:
    """Show the last N changes (with diffs) to one file, e.g. orders/config.yaml.
    Useful to see exactly which setting changed and from what value."""
    path = check_path(path)
    if not path:
        raise ValueError("path is required")
    out = await git("log", f"-n{clamp(limit, 1, 10)}", "-p", "--no-color",
                    "--pretty=format:### %h | %aI | %an | %s", "--", path)
    return truncate(out, 6000) if out.strip() else f"No history for {path}."


if __name__ == "__main__":
    mcp.run()