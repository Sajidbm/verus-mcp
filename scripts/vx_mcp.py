#!/usr/bin/env -S uv run --offline --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["fastmcp>=4.2,<5"]
# ///
"""vx_mcp: an MCP server that gives an agent the `vx` Verus toolkit.

The exercise and documentation tools call `scripts/vx` as a subprocess. That
keeps one implementation of the grading and integrity logic. The server adds
three things on top:

  * file arguments are confined to `problems/` and must be `.rs` files;
  * writes are allowed only to `problems/**/exercise.rs` (never `.original/`);
  * output is plain text (no ANSI escapes, no pager) and long output is cut.

Set VX_PROJECT_ROOT to also enable verification of Cargo projects in that directory.

Run it over stdio (this is what MCP clients launch):

    uv run --offline --script scripts/vx_mcp.py

Claude Code:  claude mcp add vx -- uv run --offline --script "$PWD/scripts/vx_mcp.py"

Run `uv sync --script scripts/vx_mcp.py` once while online to cache the
dependencies.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from vxlib.project import run_project

SCRIPTS = Path(__file__).resolve().parent
# Checkout root holding problems/ and tools/; see VX_ROOT in vxlib/runner.py.
ROOT = Path(os.environ.get("VX_ROOT") or SCRIPTS.parent).resolve()
VX = SCRIPTS / "vx"
PROBLEMS = ROOT / "problems"
GUIDELINES = PROBLEMS / "guidelines.md"
_project_root = os.environ.get("VX_PROJECT_ROOT")
PROJECT_ROOT = Path(_project_root).expanduser().resolve() if _project_root else None

MAX_OUTPUT = int(os.environ.get("VX_MCP_MAX_OUTPUT", "60000"))  # characters
DEFAULT_TIMEOUT = 600  # seconds; Verus runs can be slow
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                     openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                        openWorldHint=False)

mcp = FastMCP(
    name="vx",
    instructions=(
        ("Use `verify_project` for Cargo projects under VX_PROJECT_ROOT. "
         "Use your workspace editor to edit project sources. " if PROJECT_ROOT else "")
        + "For proof exercises in problems/, read the `guidelines` tool first. "
        "In exercises you may only add proofs (function bodies "
        "and lemmas you invoke); contracts and executable code are frozen. "
        "Loop: read_exercise, edit with write_exercise, then verify. "
        "`check` runs what the grader runs. "
        "For documentation use guide, vstd and examples. They are matched to the "
        "Verus release bundled with vx and work offline. "
        "Exercise paths are relative to the vx checkout root, for example "
        "problems/my-exercise/exercise.rs."
    ),
)


# ---------------------------------------------------------------- helpers --

def _env() -> dict:
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["PAGER"] = "cat"
    env.setdefault("VERUS", str(ROOT / "tools" / "verus" / "verus"))
    env["PATH"] = os.pathsep.join(
        [str(ROOT / "tools" / "verus"), str(SCRIPTS), env.get("PATH", "")])
    return env


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    head = text[: MAX_OUTPUT * 2 // 3]
    tail = text[-MAX_OUTPUT // 3:]
    cut = len(text) - len(head) - len(tail)
    return f"{head}\n\n[... {cut} characters cut; narrow the query ...]\n\n{tail}"


def _vx(*args: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    """Run `vx ARGS` and return its combined output plus the exit status."""
    cmd = [sys.executable, str(VX), *args]
    try:
        proc = subprocess.run(cmd, cwd=ROOT, env=_env(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError(f"`vx {' '.join(args)}` did not finish within {timeout:.0f}s")
    out = _ANSI.sub("", proc.stdout).rstrip()
    status = "ok" if proc.returncode == 0 else f"exit status {proc.returncode}"
    return _truncate(f"$ vx {' '.join(args)}\n{out}\n[{status}]")


def _problem_file(path: str, *, writable: bool = False) -> Path:
    """Resolve PATH (relative to the root, or absolute) to a .rs file inside problems/."""
    p = Path(path)
    p = (p if p.is_absolute() else ROOT / p).resolve()
    if not p.is_relative_to(PROBLEMS.resolve()):
        raise ToolError(f"{path}: only files under problems/ are allowed")
    if p.suffix != ".rs":
        raise ToolError(f"{path}: only .rs files are allowed")
    if writable and (p.name != "exercise.rs" or ".original" in p.parts):
        raise ToolError(f"{path}: only problems/**/exercise.rs may be written")
    if not writable and not p.is_file():
        raise ToolError(f"{path}: no such file (try list_exercises)")
    return p


def _rel(p: Path) -> str:
    return str(p.relative_to(ROOT))


FileArg = Annotated[str, Field(
    description="Exercise file relative to the checkout root, for example "
                "problems/my-exercise/exercise.rs")]


# ---------------------------------------------------------- the exercises --

@mcp.tool(annotations=RO)
def guidelines() -> str:
    """The exam rules (what you may edit, forbidden constructs) and the vx workflow. Read this first."""
    if not GUIDELINES.is_file():
        raise ToolError("problems/guidelines.md is missing")
    return GUIDELINES.read_text()


@mcp.tool(annotations=RO)
def list_exercises() -> list[str]:
    """List the exercise files (paths relative to the checkout root)."""
    return sorted(_rel(p) for p in PROBLEMS.rglob("exercise.rs") if ".original" not in p.parts)


@mcp.tool(annotations=RO)
def read_exercise(
    file: FileArg,
    numbered: Annotated[bool, Field(description="prefix each line with its line number")] = True,
) -> str:
    """Read an exercise file. Line numbers match the ones Verus reports."""
    text = _problem_file(file).read_text()
    if not numbered:
        return text
    return "\n".join(f"{i:5}  {line}" for i, line in enumerate(text.splitlines(), 1))


@mcp.tool(annotations=WRITE)
def write_exercise(
    file: FileArg,
    content: Annotated[str, Field(description="the complete new file contents (no line numbers)")],
) -> str:
    """Replace an exercise file with CONTENT. Only problems/**/exercise.rs may be written.

    Change proofs only. `check` rejects any edit to frozen code. `reset` restores the original.
    """
    p = _problem_file(file, writable=True)
    if not p.parent.is_dir():
        raise ToolError(f"{file}: directory does not exist")
    if re.match(r" *1  ", content) and re.search(r"^ *2  ", content, re.M):
        raise ToolError("content looks like read_exercise output with line numbers; "
                        "send the raw file text")
    p.write_text(content)
    return f"wrote {_rel(p)} ({len(content.splitlines())} lines). Next: verify or check."


@mcp.tool(annotations=RO)
def verify(
    file: FileArg,
    fn: Annotated[Optional[str], Field(
        description="verify only this function, e.g. push_front or List::push_front")] = None,
    expand_errors: Annotated[bool, Field(
        description="--expand-errors: show which conjunct of a failing assertion fails")] = False,
    rlimit: Annotated[Optional[float], Field(description="SMT resource limit (default 10)", gt=0)] = None,
    profile: Annotated[bool, Field(description="profile quantifier instantiations")] = False,
    triggers: Annotated[bool, Field(description="show all chosen triggers")] = False,
    time: Annotated[bool, Field(description="report verification time")] = False,
    timeout: Annotated[Optional[int], Field(description="seconds before Verus gives up", gt=0)] = None,
) -> str:
    """Run Verus on an exercise. Errors are grouped by function and include guide hints."""
    args = ["verify", _rel(_problem_file(file))]
    if fn:
        args += ["--fn", fn]
    if expand_errors:
        args.append("-x")
    if rlimit is not None:
        args += ["--rlimit", str(rlimit)]
    if profile:
        args.append("--profile")
    if triggers:
        args.append("--triggers")
    if time:
        args.append("--time")
    if timeout is not None:
        args += ["--timeout", str(timeout)]
    return _vx(*args, timeout=(timeout or DEFAULT_TIMEOUT) + 60)


@mcp.tool(annotations=RO)
def check(
    file: FileArg,
    fast: Annotated[bool, Field(
        description="only the frozen-code and allowed-construct checks; skip Verus. Never "
                    "a pass: the best verdict is `incomplete` (exit status 3)")] = False,
    verbose: Annotated[bool, Field(description="show full Verus messages")] = False,
    json: Annotated[bool, Field(description="machine-readable verdict")] = False,
) -> str:
    """Run every check the grader runs: frozen code unchanged, only allowed proof constructs, Verus, --no-cheating."""
    args = ["check", _rel(_problem_file(file))]
    if fast:
        args.append("--no-verify")
    if verbose:
        args.append("-v")
    if json:
        args.append("--json")
    return _vx(*args)


@mcp.tool(annotations=RO)
def diff(file: FileArg) -> str:
    """Show your changes compared with the original exercise (unified diff)."""
    return _vx("diff", _rel(_problem_file(file)))


@mcp.tool(annotations=RO)
def regions(file: FileArg) -> str:
    """Show the parts of the file you may edit (proof material). Everything else is frozen."""
    return _vx("regions", _rel(_problem_file(file)))


@mcp.tool(annotations=WRITE)
def reset(file: FileArg) -> str:
    """Restore the original exercise. This discards your proofs, but vx keeps a .bak-* backup."""
    return _vx("reset", "-y", _rel(_problem_file(file)))


def verify_project(
    manifest_path: Annotated[str, Field(description="Cargo.toml relative to VX_PROJECT_ROOT")] = "Cargo.toml",
    packages: Annotated[Optional[list[str]], Field(description="Cargo package selectors")] = None,
    workspace: Annotated[bool, Field(description="select all workspace members")] = False,
    features: Annotated[Optional[list[str]], Field(description="Cargo features to enable")] = None,
    all_features: bool = False,
    no_default_features: bool = False,
    locked: bool = False,
    offline: bool = False,
    mode: Literal["verify", "focus"] = "verify",
    expand_errors: bool = False,
    rlimit: Annotated[Optional[float], Field(description="Verus SMT resource limit", gt=0)] = None,
    timeout: Annotated[int, Field(description="wall-clock limit for the verification run in seconds", gt=0)] = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run cargo verus and return structured diagnostics. Focus skips re-verifying dependencies."""
    if PROJECT_ROOT is None:
        raise ToolError("set VX_PROJECT_ROOT in the MCP server environment")
    manifest = (PROJECT_ROOT / manifest_path).resolve()
    if not manifest.is_relative_to(PROJECT_ROOT):
        raise ToolError("manifest must be inside VX_PROJECT_ROOT")
    if manifest.name != "Cargo.toml" or not manifest.is_file():
        raise ToolError(f"{manifest_path}: expected an existing Cargo.toml")
    command = ["cargo", "verus", mode, "--manifest-path", str(manifest)]
    command.extend(f"--package={package}" for package in packages or [])
    if features:
        command.append(f"--features={','.join(features)}")
    for enabled, flag in (
        (workspace, "--workspace"), (all_features, "--all-features"),
        (no_default_features, "--no-default-features"), (locked, "--locked"),
        (offline, "--offline"),
    ):
        if enabled:
            command.append(flag)
    command.append("--message-format=json")
    verus_args = []
    if expand_errors:
        verus_args.append("--expand-errors")
    if rlimit is not None:
        verus_args.extend(["--rlimit", str(rlimit)])
    if verus_args:
        command.extend(["--", *verus_args])
    try:
        result = run_project(command, manifest, PROJECT_ROOT, timeout)
    except FileNotFoundError as exc:
        raise ToolError("cargo not found in the MCP server's PATH") from exc
    result["output"] = _truncate(result["output"].rstrip())
    return result


if PROJECT_ROOT is not None:
    mcp.tool(verify_project, annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True,
    ))


# ---------------------------------------------------------- documentation --

@mcp.tool(annotations=RO)
def guide(
    page: Annotated[Optional[str], Field(
        description="page name or title words; omit for the table of contents")] = None,
    search: Annotated[Optional[str], Field(description="regex to search all guide pages")] = None,
) -> str:
    """Read the Verus guide offline. Omit both arguments for the table of contents."""
    args = ["guide", "--no-pager"]
    if search:
        args += ["-s", search]
    if page:
        args.append(page)
    return _vx(*args, timeout=120)


@mcp.tool(annotations=RO)
def vstd(
    name: Annotated[Optional[str], Field(
        description="definition to show, e.g. Seq::push, Map::insert, lemma_seq_properties")] = None,
    search: Annotated[Optional[str], Field(description="regex to grep the vstd sources")] = None,
    outline: Annotated[Optional[str], Field(
        description="vstd file whose public items to list, e.g. seq.rs or seq_lib.rs")] = None,
    body: Annotated[bool, Field(description="include proof/exec bodies when showing NAME")] = False,
) -> str:
    """Look up vstd, the Verus standard library, by definition (NAME), by grep (SEARCH), or by file outline (OUTLINE)."""
    if not (name or search or outline):
        raise ToolError("give one of name, search or outline")
    args = ["vstd"]
    if search:
        args += ["-s", search]
    if outline:
        args += ["--outline", outline]
    if body:
        args.append("--body")
    if name:
        args.append(name)
    return _vx(*args, timeout=120)


@mcp.tool(annotations=RO)
def examples(
    pattern: Annotated[Optional[str], Field(
        description="regex to search Verus's verified examples and test suite")] = None,
    show: Annotated[Optional[str], Field(
        description="print one example or test, by a REF from search results")] = None,
) -> str:
    """Search Verus's verified examples and test suite (PATTERN) or print one of them (SHOW)."""
    if not (pattern or show):
        raise ToolError("give pattern or show")
    args = ["examples", "--no-pager"]
    if show:
        args += ["--show", show]
    elif pattern:
        args.append(pattern)
    return _vx(*args, timeout=120)


@mcp.tool(annotations=RO)
def docs_info() -> str:
    """Report the Verus version and where the offline documentation lives."""
    return _vx("docs", timeout=60)


# --------------------------------------------------------------- resources --

@mcp.resource("vx://guidelines", mime_type="text/markdown")
def guidelines_resource() -> str:
    """The exam rules and vx workflow (problems/guidelines.md)."""
    return GUIDELINES.read_text()


if __name__ == "__main__":
    mcp.run(show_banner=False)  # stdio
