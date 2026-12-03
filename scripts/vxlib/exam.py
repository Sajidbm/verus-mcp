"""Exam configuration: pristine originals, trusted items, and stubs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional

from .proofs import Analysis, analyze

POLICY_NAME = "exam.json"
ORIGINALS_DIR = ".original"
DEFAULTS = {"rlimit": 10, "max_rlimit_attribute": 30, "timeout_seconds": 900}
TRUST_ATTRIBUTES = {"verifier::external_body"}
TRUST_WORDS = {"uninterp", "axiom", "assume_specification"}
STUB_BY_TYPE = {
    **{t: "{ 0 }" for t in ("u8", "u16", "u32", "u64", "u128", "usize",
                            "i8", "i16", "i32", "i64", "i128", "isize")},
    "bool": "{ false }",
    "": "{ }",
}


class ExamError(Exception):
    pass


class UnregisteredExercise(ExamError):
    pass


@dataclass
class Exercise:
    student: Path
    original: Path
    policy_path: Optional[Path]
    sha256: Optional[str] = None
    stubs: Dict[str, str] = field(default_factory=dict)
    unstubbed: List[str] = field(default_factory=list)
    rlimit: float = DEFAULTS["rlimit"]
    max_rlimit: int = DEFAULTS["max_rlimit_attribute"]
    timeout: int = DEFAULTS["timeout_seconds"]
    extra_macros: List[str] = field(default_factory=list)
    frozen_with: Optional[str] = None
    editable_functions: Optional[FrozenSet[str]] = None
    allow_function_decreases: bool = False

    def original_tampered(self) -> bool:
        return self.sha256 is not None and sha256_file(self.original) != self.sha256


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find_policy(start: Path) -> Optional[Path]:
    for directory in [start.parent, *start.parent.parents]:
        candidate = directory / POLICY_NAME
        if candidate.is_file():
            return candidate
        if (directory / ".git").exists():
            break
    return None


def editable_settings(entry: dict, original: Analysis) -> tuple[Optional[FrozenSet[str]], bool]:
    targets = entry.get("editable_functions")
    allow_decreases = entry.get("allow_function_decreases", False)
    if not isinstance(allow_decreases, bool):
        raise ExamError("allow_function_decreases must be a boolean")
    if targets is None:
        if allow_decreases:
            raise ExamError("allow_function_decreases requires editable_functions")
        return None, False
    if not isinstance(targets, list) or not targets or any(
            not isinstance(name, str) or not name for name in targets):
        raise ExamError("editable_functions must be a nonempty list of qualified function names")
    if len(targets) != len(set(targets)):
        raise ExamError("editable_functions contains duplicate names")
    for name in targets:
        matches = [fn for fn in original.fns() if fn.qualified_name == name]
        if len(matches) != 1 or not matches[0].editable:
            raise ExamError(f"editable target `{name}` must identify one non-trusted Verus "
                            "proof or exec function with a body in the pristine exercise")
    return frozenset(targets), allow_decreases


def load_exercise(student: Path, original: Optional[Path] = None,
                  policy: Optional[Path] = None) -> Exercise:
    student = student.resolve()
    original = original.resolve() if original else None
    policy = (policy.resolve() if policy else
              (find_policy(original) if original is not None else None) or find_policy(student))
    data, entry = {}, {}
    if policy:
        data = json.loads(policy.read_text())
        entries = data.get("exercises", {})
        rel = os.path.relpath(student, policy.parent)
        entry = entries.get(Path(rel).as_posix(), {})
        if original is not None:
            matches = [config for config in entries.values()
                       if config.get("original") and
                       (policy.parent / config["original"]).resolve() == original]
            if len(matches) > 1:
                raise ExamError(f"multiple exercises in {policy} use pristine file {original}")
            if matches:
                entry = matches[0]
    if original is None:
        if not entry:
            where = f" in {policy}" if policy else ""
            raise UnregisteredExercise(
                f"no pristine original registered for {student.name}{where}; "
                f"pass --original PATH (instructors: run `vx freeze {student.name}`)")
        original = (policy.parent / entry["original"]).resolve()
    if not original.is_file():
        raise ExamError(f"pristine original not found: {original}")
    if original == student:
        raise ExamError("the original and the submission are the same file")
    settings = {**DEFAULTS, **data.get("defaults", {}), **entry.get("settings", {})}
    analysis = analyze(original.read_text())
    targets, allow_decreases = editable_settings(entry, analysis)
    detected = trusted_items(analysis)
    stubs = {k: v for k, v in detected.items() if v is not None}
    stubs.update(entry.get("trusted_stubs", {}))
    unstubbed = sorted(k for k in detected if k not in stubs)
    return Exercise(
        student, original, policy, entry.get("sha256"), stubs, unstubbed,
        settings["rlimit"], settings["max_rlimit_attribute"], settings["timeout_seconds"],
        list(data.get("allowed_macros", [])), entry.get("verus_version"), targets, allow_decreases,
    )


def return_type(analysis: Analysis, fn) -> Optional[str]:
    toks = analysis.tokens
    end = fn.body[0] if fn.body else fn.end
    words = [t.text for t in toks[fn.start:end]]
    if "->" not in words:
        return ""
    tail = words[words.index("->") + 1:]
    for stop in ("requires", "ensures", "returns", "recommends", "decreases",
                 "opens_invariants", "no_unwind", "where"):
        if stop in tail:
            tail = tail[:tail.index(stop)]
    text = "".join(tail)
    m = re.fullmatch(r"\(?(?:\w+:)?(\w+)\)?", text)
    return m.group(1) if m else None


def trusted_items(analysis: Analysis) -> Dict[str, Optional[str]]:
    """Name -> auto stub (None when no verification-equivalent stub exists)."""
    found: Dict[str, Optional[str]] = {}
    toks = analysis.tokens
    for fn in analysis.fns():
        if not TRUST_ATTRIBUTES & set(fn.attrs):
            continue
        sig = {t.text for t in toks[fn.start:fn.body[0] if fn.body else fn.end]}
        ret = return_type(analysis, fn)
        stub = None
        if fn.mode == "exec" and not sig & {"requires", "ensures", "returns"} and \
                ret in STUB_BY_TYPE:
            stub = STUB_BY_TYPE[ret]
        found[fn.display] = stub
    for it in analysis.items:
        words = {t.text for t in toks[it.start:it.end] if t.kind == "ident"}
        hit = words & TRUST_WORDS
        if hit and it.kind != "container":
            label = it.display if it.name else f"{it.kind} item at line {toks[it.start].line}"
            found.setdefault(label, None)
    return found


def stub_source(analysis: Analysis, stubs: Dict[str, str]) -> str:
    """Replace each stubbed `external_body` fn by a verified body with the same spec."""
    edits = []
    pending = dict(stubs)
    for fn in analysis.fns():
        if fn.display not in pending or not fn.body:
            continue
        stub = pending.pop(fn.display)
        for (a_start, a_end), path in zip(fn.attr_spans, fn.attrs):
            if path in TRUST_ATTRIBUTES:
                toks = analysis.tokens
                edits.append((toks[a_start].start, toks[a_end - 1].end, ""))
        toks = analysis.tokens
        edits.append((toks[fn.body[0]].start, toks[fn.body[1]].end, stub))
    if pending:
        raise ExamError("trusted stub target(s) not found: " + ", ".join(sorted(pending)))
    out = analysis.source
    for start, end, text in sorted(edits, reverse=True):
        out = out[:start] + text + out[end:]
    return out


def freeze(exercise: Path, force: bool = False) -> Dict:
    """Snapshot a pristine exercise and register it in the directory's exam.json."""
    exercise = exercise.resolve()
    policy_path = exercise.parent / POLICY_NAME
    data = json.loads(policy_path.read_text()) if policy_path.exists() else {
        "format": 1, "defaults": dict(DEFAULTS), "exercises": {}}
    old_entry = data.get("exercises", {}).get(exercise.name, {})
    scope = {key: old_entry[key] for key in ("editable_functions", "allow_function_decreases")
             if key in old_entry}
    analysis = analyze(exercise.read_text())
    editable_settings(scope, analysis)
    original = exercise.parent / ORIGINALS_DIR / exercise.name
    if original.exists() and not force:
        if original.read_bytes() != exercise.read_bytes():
            raise ExamError(f"{original} already exists and differs; use --force to replace it")
    original.parent.mkdir(exist_ok=True)
    if original.exists():
        original.chmod(stat.S_IWUSR | stat.S_IRUSR)
    shutil.copyfile(exercise, original)
    original.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    trusted = trusted_items(analysis)
    from .runner import version
    entry = {
        **scope,
        "original": f"{ORIGINALS_DIR}/{exercise.name}",
        "verus_version": version(),
        "sha256": sha256_file(original),
        "trusted_stubs": {k: v for k, v in trusted.items() if v is not None},
        "trusted_unstubbed": sorted(k for k, v in trusted.items() if v is None),
    }
    data.setdefault("exercises", {})[exercise.name] = entry
    policy_path.write_text(json.dumps(data, indent=2) + "\n")
    return {"policy": policy_path, "original": original, **entry}
