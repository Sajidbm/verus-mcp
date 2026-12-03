"""Read Verus AST spans from the optional, version-pinned vx-parser binary."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .proofs import Analysis, Span

BODY_SPANS = {"assert", "proof_block", "ghost_let", "reveal", "broadcast_use", "loop_spec"}


class SyntaxError(ValueError):
    pass


@dataclass
class Syntax:
    body_spans: set[tuple[str, int, int]]
    decreases: dict[int, tuple[int, int, bool]]


def parser_path() -> Path | None:
    path = os.environ.get("VX_PARSER")
    return Path(path).expanduser().resolve() if path else None


def utf8_positions(source: str) -> dict[int, int]:
    """Map UTF-8 byte boundaries to Python character offsets."""
    positions = {0: 0}
    byte = 0
    for index, char in enumerate(source, 1):
        byte += len(char.encode("utf-8"))
        positions[byte] = index
    return positions


def parse(path: Path, source: str) -> Syntax:
    try:
        result = subprocess.run([str(path)], input=source.encode("utf-8"), capture_output=True,
                                timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SyntaxError(f"cannot run vx-parser: {error}") from error
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise SyntaxError(message or f"vx-parser exited with status {result.returncode}")

    body_spans: set[tuple[str, int, int]] = set()
    decreases: dict[int, tuple[int, int, bool]] = {}
    positions = utf8_positions(source) if not source.isascii() else None

    def offset(value: str) -> int:
        byte = int(value)
        if positions is not None:
            return positions[byte]
        if not 0 <= byte <= len(source):
            raise ValueError("offset outside the source")
        return byte

    try:
        for line in result.stdout.decode("ascii").splitlines():
            kind, *fields = line.split("\t")
            if kind == "decreases":
                owner, start, end, plain = fields
                key, lo, hi = offset(owner), offset(start), offset(end)
                if not key < lo < hi or key in decreases or plain not in ("true", "false"):
                    raise ValueError("invalid decreases span")
                decreases[key] = (lo, hi, plain == "true")
            elif kind in BODY_SPANS:
                start, end = fields
                lo, hi = offset(start), offset(end)
                if lo >= hi:
                    raise ValueError("empty body span")
                body_spans.add((kind, lo, hi))
            else:
                raise ValueError(f"unknown span kind {kind!r}")
    except (ValueError, KeyError) as error:
        raise SyntaxError(f"invalid vx-parser output: {error}") from error
    return Syntax(body_spans, decreases)


def allow_added_decreases(original: Analysis, student: Analysis,
                          original_syntax: Syntax, student_syntax: Syntax,
                          editable_functions: frozenset[str]) -> None:
    """Erase only a new, plain clause on an explicitly editable given function."""
    eligible = {item.qualified_name for item in original.fns() if item.editable
                and item.name_start not in original_syntax.decreases} & editable_functions
    start_indices = {t.start: i for i, t in enumerate(student.tokens)}
    end_indices = {t.end: i + 1 for i, t in enumerate(student.tokens)}
    for fn in student.fns():
        clause = student_syntax.decreases.get(fn.name_start)
        if not fn.editable or fn.qualified_name not in eligible or fn.body is None or clause is None:
            continue
        start, end, plain = clause
        lo, hi = start_indices.get(start), end_indices.get(end)
        if (plain and lo is not None and hi is not None and fn.start < lo < hi <= fn.body[0]
                and student.tokens[lo].text == "decreases"):
            student.erase(Span(lo, hi, "function_decreases", fn.qualified_name))


def disagreements(analysis: Analysis, syntax: Syntax,
                  editable_functions: frozenset[str] | None) -> list[dict]:
    """Compare editable exec-block boundaries without affecting grading."""
    owners = [fn for fn in analysis.fns() if fn.mode == "exec" and fn.body is not None and
              (editable_functions is None or fn.editable and fn.qualified_name in editable_functions)]
    tokens = analysis.tokens
    ranges = [(tokens[fn.body[0]].start, tokens[fn.body[1]].end) for fn in owners]
    scanner = {(s.kind, tokens[s.start].start, tokens[s.end - 1].end) for s in analysis.spans
               if s.kind in BODY_SPANS and s.end > s.start}

    def within_body(span: tuple[str, int, int]) -> bool:
        _, start, end = span
        return any(lo < start < end < hi for lo, hi in ranges)

    scanner = {span for span in scanner if within_body(span)}
    ast = {span for span in syntax.body_spans if within_body(span)}
    return [
        {"side": side, "kind": kind, "line": analysis.source.count("\n", 0, lo) + 1,
         "start": lo, "end": hi}
        for side, spans in (("scanner", scanner - ast), ("ast", ast - scanner))
        for kind, lo, hi in sorted(spans, key=lambda span: (span[1], span[2], span[0]))
    ]
