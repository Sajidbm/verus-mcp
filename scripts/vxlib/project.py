"""Run Cargo verification and read its compiler diagnostics."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from .runner import parse_diagnostic


def cargo_query(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    """Read optional Cargo or Verus metadata without obscuring a build failure."""
    try:
        result = subprocess.run(
            args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, errors="replace", timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def verus_version(cwd: Path, env: dict[str, str]) -> str | None:
    # Cargo can prefer a subcommand in CARGO_HOME/bin over one on PATH.
    commands = cargo_query(["cargo", "--list", "--verbose"], cwd, env)
    cargo_verus = re.search(r"^\s*verus[ \t]+(.+cargo-verus(?:\.exe)?)$", commands, re.M)
    if cargo_verus is None:
        return None
    binary = Path(cargo_verus[1]).resolve()
    driver = binary.with_name("verus.exe" if binary.suffix == ".exe" else "verus")
    info = cargo_query([str(driver), "--version"], cwd, env)
    match = re.search(r"^\s*Version:[ \t]+(\S+)", info, re.M)
    return match[1] if match else None


def source_path(name: str, cargo_root: Path, project_root: Path) -> str:
    if name.startswith("<"):
        return name
    path = (cargo_root / name).resolve()
    return str(path.relative_to(project_root) if path.is_relative_to(project_root) else path)


def source_span(span: dict, label: str | None, primary: bool, cargo_root: Path,
                project_root: Path) -> dict[str, Any]:
    return {
        "file": source_path(span["file_name"], cargo_root, project_root),
        "line": span["line_start"],
        "column": span["column_start"],
        "end_line": span["line_end"],
        "end_column": span["column_end"],
        "label": label,
        "primary": primary,
    }


def cargo_diagnostics(output: str, cargo_root: Path,
                      project_root: Path) -> tuple[list[dict], str]:
    diagnostics = []
    other = []
    for line in output.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            other.append(line)
            continue
        if not isinstance(record, dict):
            other.append(line)
            continue
        reason = record.get("reason")
        if reason == "compiler-message":
            data = record["message"]
        elif record.get("$message_type") == "diagnostic":
            data = record
        else:
            if reason not in {"compiler-artifact", "build-script-executed", "build-finished"}:
                other.append(line)
            continue
        diagnostic = parse_diagnostic(data)
        spans = [
            source_span(span, span.get("label"), span["is_primary"], cargo_root, project_root)
            for span in data.get("spans", [])
        ]
        for child in data.get("children", []):
            spans.extend(
                source_span(span, span.get("label") or child["message"], False,
                            cargo_root, project_root)
                for span in child.get("spans", [])
            )
        diagnostics.append({
            "level": diagnostic.level,
            "message": diagnostic.message,
            "rendered": diagnostic.rendered,
            "package": record.get("package_id"),
            "file": source_path(diagnostic.file, cargo_root, project_root)
            if diagnostic.file else None,
            "line": diagnostic.line,
            "spans": spans,
        })
    return diagnostics, "\n".join(other)


def run_project(command: list[str], manifest: Path, project_root: Path,
                timeout: int) -> dict[str, Any]:
    cwd = manifest.parent
    env = {**os.environ, "CARGO_TERM_COLOR": "never", "NO_COLOR": "1"}
    # Cargo's source paths are relative to the workspace, even for a member manifest.
    workspace_manifest = cargo_query(
        ["cargo", "locate-project", "--workspace", "--message-format", "plain",
         "--manifest-path", str(manifest)],
        cwd, env,
    )
    cargo_root = Path(workspace_manifest).parent if workspace_manifest else cwd
    version = verus_version(cwd, env)
    started = time.monotonic()
    timed_out = False
    with subprocess.Popen(
        command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=os.name == "posix",
    ) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if os.name == "posix":
                # Cargo may have left verifier and solver processes running.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            output, _ = process.communicate()
    diagnostics, output = cargo_diagnostics(output, cargo_root, project_root)
    return {
        "command": command,
        "scope": command[2],
        "verus_version": version,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "seconds": time.monotonic() - started,
        "diagnostics": diagnostics,
        "output": output,
    }
