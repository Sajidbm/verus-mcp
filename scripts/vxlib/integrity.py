"""Compare a submission with its pristine exercise after erasing proof material."""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from pathlib import Path
from typing import FrozenSet, List, Optional, Tuple

from .lexer import comparison_keys
from .proofs import (BANNED_IDENTS, BANNED_SUBSTRINGS, DEFAULT_MACROS, Analysis,
                     Violation, analyze, audit)
from . import syntax

PROOF_WORDS = {"assert", "proof", "invariant", "decreases", "ghost", "tracked",
               "forall", "exists", "by", "reveal", "lemma"}


@dataclass
class Hunk:
    tag: str
    original_lines: Tuple[int, int]
    student_lines: Tuple[int, int]
    where: str
    original_text: str
    student_text: str
    notes: List[str] = field(default_factory=list)


@dataclass
class IntegrityReport:
    original: Analysis
    student: Analysis
    hunks: List[Hunk]
    violations: List[Violation]
    parser_shadow: Optional[dict] = None

    @property
    def ok(self) -> bool:
        return not self.hunks and not self.violations


def describe(analysis: Analysis, index: int) -> str:
    item = analysis.item_at(index)
    if item is None:
        return "at module level"
    if item.kind == "fn":
        label = f"{item.mode} fn `{item.display}`"
        if item.mode == "spec":
            return f"in {label}"
        if item.body and item.body[0] < index < item.body[1]:
            return f"in the body of {label}"
        return f"in the signature of {label}"
    return f"in a `{item.kind}` item" + (f" `{item.name}`" if item.name else "")


def whole_items(analysis: Analysis, indices: List[int]) -> List[str]:
    present = set(indices)
    found = []
    for it in analysis.items:
        if it.kind in ("fn", "struct", "enum", "use", "const", "static", "type") and \
                all(i in present for i in range(it.start, it.end) if not analysis.erased[i]):
            label = f"{it.mode} fn `{it.display}`" if it.kind == "fn" else f"a `{it.kind}` item"
            found.append(label)
    return found


def excerpt(analysis: Analysis, lines: Tuple[int, int], limit: int = 8) -> str:
    text = analysis.source.splitlines()
    lo, hi = lines
    shown = [f"{n:5d} | {text[n - 1]}" for n in range(lo, min(hi, lo + limit - 1) + 1)
             if 0 < n <= len(text)]
    if hi - lo + 1 > limit:
        shown.append(f"      | ... ({hi - lo + 1 - limit} more lines)")
    return "\n".join(shown)


def notes_for(student: Analysis, indices: List[int], where: str) -> List[str]:
    notes: List[str] = []
    words = {student.tokens[i].text for i in indices if student.tokens[i].kind == "ident"}
    banned = sorted(w for w in words
                    if w in BANNED_IDENTS or any(s in w.lower() for s in BANNED_SUBSTRINGS))
    if banned:
        notes.append("introduces forbidden construct(s): " + ", ".join(f"`{b}`" for b in banned))
    if words & PROOF_WORDS:
        notes.append("proof code is only recognised as a statement (`proof { .. }`, "
                     "`assert(..);`, `assert .. by { .. }`, `let ghost ..;`), as a loop's "
                     "invariant/decreases clauses, or as a lemma (`proof fn`); wrap it in "
                     "`proof { ... }` at statement level")
    if "signature" in where or "spec fn" in where:
        notes.append("specifications (requires/ensures/spec fn bodies/given lemma statements) "
                     "are frozen")
    elif "body of exec fn" in where:
        notes.append("executable code is frozen; only proof material may change")
    return notes


def compare(original_src: str, student_src: str, max_rlimit: int = 30,
            allowed_macros: FrozenSet[str] = DEFAULT_MACROS, *,
            editable_functions: Optional[FrozenSet[str]] = None,
            parser: Optional[Path] = None, allow_function_decreases: bool = False) -> IntegrityReport:
    original = analyze(original_src, editable_functions=editable_functions)
    student = analyze(student_src, given=original.proof_fn_keys(),
                      editable_functions=editable_functions)
    if allow_function_decreases and (parser is None or not editable_functions):
        raise syntax.SyntaxError("allow_function_decreases requires editable_functions and VX_PARSER")

    parser_shadow = None
    parser_violation = None
    if parser is not None:
        parser_shadow = {}
        parsed = {}
        for side, analysis in (("original", original), ("student", student)):
            try:
                parsed[side] = syntax.parse(parser, analysis.source)
            except syntax.SyntaxError as error:
                parser_shadow[side] = {"error": str(error)}
                if allow_function_decreases:
                    if side == "original":
                        raise syntax.SyntaxError(f"cannot parse the pristine exercise: {error}") from error
                    parser_violation = Violation(1, f"vx-parser could not confirm editable syntax: {error}")
            else:
                parser_shadow[side] = {
                    "differences": syntax.disagreements(analysis, parsed[side], editable_functions)
                }
        if allow_function_decreases and len(parsed) == 2:
            syntax.allow_added_decreases(original, student, parsed["original"], parsed["student"],
                                         editable_functions)

    a, b = original.kept(), student.kept()
    at = comparison_keys(original.tokens, a)
    bt = comparison_keys(student.tokens, b)
    hunks: List[Hunk] = []
    matcher = difflib.SequenceMatcher(None, at, bt, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        o_idx = a[i1:i2] or [a[min(i1, len(a) - 1)]] if a else [0]
        s_idx = b[j1:j2] or [b[min(j1, len(b) - 1)]] if b else [0]
        o_lines = original.line_span(o_idx[0], o_idx[-1] + 1)
        s_lines = student.line_span(s_idx[0], s_idx[-1] + 1)
        where = describe(student, s_idx[0]) if j2 > j1 else describe(original, o_idx[0])
        whole = whole_items(student, b[j1:j2]) if tag == "insert" else \
            whole_items(original, a[i1:i2]) if tag == "delete" else []
        if whole:
            where = ("adds " if tag == "insert" else "deletes ") + ", ".join(whole)
        hunks.append(Hunk(
            {"replace": "changed", "delete": "removed", "insert": "added"}[tag],
            o_lines, s_lines, where,
            excerpt(original, o_lines) if i2 > i1 else "",
            excerpt(student, s_lines) if j2 > j1 else "",
            notes_for(student, b[j1:j2], where),
        ))
    violations = audit(student, original.identifiers(), max_rlimit, allowed_macros)
    if parser_violation is not None:
        violations.append(parser_violation)
    return IntegrityReport(original, student, hunks, violations, parser_shadow)


def format_report(report: IntegrityReport, student_name: str, original_name: str) -> str:
    out: List[str] = []
    for n, h in enumerate(report.hunks, 1):
        lo, hi = h.student_lines
        span = f"line {lo}" if lo == hi else f"lines {lo}-{hi}"
        what = h.where if h.where.startswith(("adds", "deletes")) else f"frozen code {h.tag} {h.where}"
        out.append(f"  [{n}] {student_name} {span}: {what}")
        if h.original_text:
            out.append(f"      original ({original_name}):")
            out.extend("      " + line for line in h.original_text.splitlines())
        if h.student_text:
            out.append("      yours:")
            out.extend("      " + line for line in h.student_text.splitlines())
        out.extend(f"      note: {note}" for note in h.notes)
    for v in report.violations:
        out.append(f"  {student_name} line {v.line}: {v.message}")
    return "\n".join(out)


def proof_regions(analysis: Analysis) -> List[Tuple[int, int, str]]:
    """Character ranges of erasable proof material, merged and sorted."""
    toks, ranges = analysis.tokens, []
    for s in analysis.spans:
        if s.kind in ("proof_fn_body", "loop_spec"):
            lo = toks[s.start - 1].end if s.kind == "proof_fn_body" else toks[s.start].start
            hi = analysis.source.rindex("\n", lo, toks[s.end].start) \
                if "\n" in analysis.source[lo:toks[s.end].start] else toks[s.end].start
            ranges.append((lo, hi, s.kind))
        elif s.end > s.start:
            ranges.append((toks[s.start].start, toks[s.end - 1].end, s.kind))
    ranges.sort()
    merged: List[Tuple[int, int, str]] = []
    for start, end, kind in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]), merged[-1][2])
        else:
            merged.append((start, end, kind))
    return merged


def strip_text(analysis: Analysis) -> Optional[str]:
    source = analysis.source
    pieces, last = [], 0
    for start, end, _ in proof_regions(analysis):
        pieces.append(source[last:start])
        last = end
    pieces.append(source[last:])
    return "".join(pieces)
