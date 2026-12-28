"""Run the local Verus binary and summarise its diagnostics per function."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .proofs import Analysis, Item, analyze

# Checkout root holding problems/ and tools/. Defaults to the checkout this
# file lives in; set VX_ROOT to use vx from a submodule or separate install.
ROOT = Path(os.environ.get("VX_ROOT") or Path(__file__).resolve().parents[2]).resolve()
VERUS = Path(os.environ.get("VX_VERUS", ROOT / "tools" / "verus" / "verus"))
RESULTS = re.compile(r"verification results:: (\d+) verified, (\d+) errors?")
HINTS = [
    (r"postcondition not satisfied", "requires_ensures",
     "the `ensures` clause at the reported line was not proved"),
    (r"precondition not satisfied", "requires_ensures",
     "a call's `requires` clause was not proved at the call site"),
    (r"assertion failed", "develop_proofs",
     "break the assertion into smaller `assert`s to find the missing fact"),
    (r"invariant not satisfied", "while",
     "loop invariants must hold before the loop and after every iteration"),
    (r"decreases", "reference-decreases",
     "every exec loop and recursive call needs a decreasing measure"),
    (r"rlimit", "profiling",
     "the solver ran out of time; split the proof, add triggers, or run with --profile"),
    (r"infer triggers|trigger", "trigger-annotations",
     "annotate the quantifier with `#[trigger]` or `#![trigger ..]`"),
    (r"arithmetic underflow/overflow", "overflow",
     "exec arithmetic must be proved in range"),
    (r"with mode (exec|spec|proof)|mode", "modes",
     "spec, proof and exec code can only call functions in compatible modes"),
    (r"recommendation not met", "reference-recommends",
     "a `recommends` clause failed; this often explains a nearby failure"),
]


FORBIDDEN_SUGGESTIONS = {
    "exec_allows_no_decreases_clause": "reference-decreases",
    "external_body": "tcb",
    "assume_specification": "tcb",
    "admit": "assert_assume",
    "assume(": "assert_assume",
}


@dataclass
class Diagnostic:
    level: str
    message: str
    rendered: str
    file: Optional[str] = None
    line: Optional[int] = None
    labels: List[Tuple[int, str]] = field(default_factory=list)


@dataclass
class RunResult:
    command: List[str]
    returncode: int
    seconds: float
    verified: Optional[int]
    errors: Optional[int]
    diagnostics: List[Diagnostic]
    other_output: List[str]
    timed_out: bool = False

    @property
    def success(self) -> bool:
        return self.returncode == 0 and not self.timed_out and self.errors == 0

    @property
    def grading_success(self) -> bool:
        return self.success and self.verified is not None and self.verified > 0


def version() -> str:
    data = ROOT / "tools" / "verus" / "version.json"
    try:
        return json.loads(data.read_text())["verus"]["version"]
    except (OSError, ValueError, KeyError):
        return "unknown"


def has_main(source: str) -> bool:
    return re.search(r"^\s*(pub\s+)?fn\s+main\s*\(", source, re.M) is not None


def target_args(analysis: Analysis, fn_name: Optional[str]) -> List[str]:
    if not fn_name:
        return []
    short = fn_name.split("::")[-1]
    matches = [f for f in analysis.fns() if f.name == short and
               (fn_name.count("::") == 0 or f.display == fn_name)]
    if not matches:
        candidates = sorted({f.display for f in analysis.fns() if short in f.name})
        hint = f"; similar: {', '.join(candidates)}" if candidates else ""
        raise SystemExit(f"vx: no function named `{fn_name}`{hint}")
    if len({(f.module, f.display) for f in matches}) > 1:
        raise SystemExit("vx: ambiguous function; qualify it as one of: " +
                         ", ".join(sorted({f.display for f in matches})))
    fn = matches[0]
    module = ["--verify-only-module", "::".join(fn.module)] if fn.module else ["--verify-root"]
    return module + ["--verify-function", fn.display]


def run(path: Path, extra: List[str], timeout: Optional[int] = None,
        color: bool = False, display_path: Optional[Path] = None) -> RunResult:
    if not VERUS.exists():
        raise SystemExit(f"vx: Verus not found at {VERUS} (set VX_VERUS to override)")
    source = path.read_text()
    command = [str(VERUS), str(path)]
    if not has_main(source):
        command.append("--crate-type=lib")
    command += ["--error-format=json"]
    if color:
        command += ["--json=diagnostic-rendered-ansi"]
    command += extra
    began = time.time()
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        if display_path is not None:
            out = out.replace(str(path), str(display_path))
        return RunResult(command, -1, time.time() - began, None, None, [], out.splitlines(), True)
    diagnostics, other = [], []
    for line in proc.stderr.splitlines():
        if line.startswith("{") and '"$message_type"' in line:
            try:
                diagnostics.append(parse_diagnostic(json.loads(line)))
                continue
            except ValueError:
                pass
        other.append(line)
    verified = errors = None
    for line in proc.stdout.splitlines():
        m = RESULTS.search(line)
        if m:
            verified, errors = int(m.group(1)), int(m.group(2))
        elif line.strip():
            other.append(line)
    if display_path is not None:
        actual, shown = str(path), str(display_path)
        for diagnostic in diagnostics:
            if diagnostic.file == actual:
                diagnostic.file = shown
            diagnostic.message = diagnostic.message.replace(actual, shown)
            diagnostic.rendered = diagnostic.rendered.replace(actual, shown)
        other = [line.replace(actual, shown) for line in other]
    return RunResult(command, proc.returncode, time.time() - began, verified, errors,
                     diagnostics, other)


def parse_diagnostic(data: Dict) -> Diagnostic:
    primary = next((s for s in data.get("spans", []) if s.get("is_primary")), None)
    labels = [(s["line_start"], s.get("label") or "") for s in data.get("spans", [])
              if not s.get("is_primary") and s.get("label")]
    for child in data.get("children", []):
        for s in child.get("spans", []):
            labels.append((s["line_start"], s.get("label") or child.get("message", "")))
    return Diagnostic(data.get("level", ""), data.get("message", ""), data.get("rendered") or "",
                      primary["file_name"] if primary else None,
                      primary["line_start"] if primary else None, labels)


def enclosing_fn(analysis: Analysis, line: int) -> Optional[Item]:
    best = None
    for fn in analysis.fns():
        lo, hi = analysis.line_span(fn.start, fn.end)
        if lo <= line <= hi and (best is None or fn.start >= best.start):
            best = fn
    return best


def summarise(result: RunResult, analysis: Analysis, path: Path) -> Tuple[List[str], List[str]]:
    rows, hints = [], []
    seen_hints = set()
    for d in result.diagnostics:
        if d.level != "error" or d.message.startswith("aborting due to"):
            continue
        fn = enclosing_fn(analysis, d.line) if d.line and same_file(d.file, path) else None
        where = f"`{fn.display}`" if fn else (f"{d.file}" if d.file else "(no location)")
        at = f"line {d.line}" if d.line else ""
        extra = "; ".join(f"{label} (line {ln})" for ln, label in d.labels[:2])
        rows.append(f"{where:32s} {at:9s} {d.message}" + (f" — {extra}" if extra else ""))
        for pattern, page, tip in HINTS:
            if re.search(pattern, d.message, re.I) and page not in seen_hints:
                seen_hints.add(page)
                hints.append(f"{tip}  →  vx guide {page}")
                break
    suggested = {a for d in result.diagnostics for a in FORBIDDEN_SUGGESTIONS if a in d.rendered}
    for attr in sorted(suggested):
        hints.append(f"Verus suggests `{attr}`, which the exam forbids; "
                     f"fix the proof instead (see vx guide {FORBIDDEN_SUGGESTIONS[attr]})")
    return rows, hints


def same_file(name: Optional[str], path: Path) -> bool:
    if not name:
        return False
    try:
        return Path(name).resolve() == path.resolve() or Path(name).name == path.name
    except OSError:
        return False


def print_result(result: RunResult, path: Path, analysis: Analysis,
                 stream=sys.stdout, show_diagnostics: bool = True) -> None:
    if show_diagnostics:
        for d in result.diagnostics:
            if d.message.startswith("aborting due to"):
                continue
            stream.write(d.rendered if d.rendered.endswith("\n") else d.rendered + "\n")
        for line in result.other_output:
            if line.strip():
                stream.write(line + "\n")
    rows, hints = summarise(result, analysis, path)
    status = "ok" if result.success else ("TIMED OUT" if result.timed_out else "FAILED")
    counts = (f"{result.verified} verified, {result.errors} errors"
              if result.verified is not None else "no verification results (see messages above)")
    stream.write(f"\n── vx: {path.name}: {status} — {counts} ({result.seconds:.1f}s, "
                 f"Verus {version()})\n")
    for row in rows:
        stream.write(f"   ✗ {row}\n")
    if hints:
        stream.write("   hints:\n")
        for h in hints:
            stream.write(f"     • {h}\n")
