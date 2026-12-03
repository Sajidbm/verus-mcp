"""Locate Verus proof material and the items that contain it.

Every erased span is a subset of what Verus itself treats as ghost code, so
erasure can hide no executable or specification change: when the scanner is
unsure where a proof construct ends, it erases less, and the leftover text
is compared verbatim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from .lexer import Token, match_delimiters, tokenize

LOOP_CLAUSES = {"invariant", "invariant_except_break", "ensures", "decreases"}
REVEAL_FORMS = {"reveal", "reveal_with_fuel", "hide"}
ITEM_KINDS = {
    "fn", "impl", "mod", "trait", "struct", "enum", "union", "use", "const",
    "static", "type", "macro_rules", "assume_specification", "global", "group",
}
ITEM_START = {
    "pub", "fn", "proof", "spec", "exec", "open", "closed", "broadcast", "impl",
    "struct", "enum", "union", "trait", "mod", "use", "const", "static", "type",
    "uninterp", "axiom", "unsafe", "extern", "macro_rules", "global",
    "assume_specification", "default", "async", "tracked", "ghost",
}
BANNED_IDENTS = {
    "assume", "admit", "external_body", "external", "external_fn_specification",
    "external_type_specification", "external_trait_specification",
    "external_trait_extension", "assume_specification",
    "exec_allows_no_decreases_clause", "assume_termination", "via_fn",
    "uninterp", "axiom", "unsafe", "extern", "macro_rules", "inline_air_stmt",
    "include", "include_str", "include_bytes", "cfg", "cfg_attr", "asm",
    "global_asm",
}
BANNED_SUBSTRINGS = ("assume", "admit")
NESTED_ITEM_KEYWORDS = {
    "fn", "struct", "enum", "union", "impl", "trait", "mod", "static", "type",
}
DEFAULT_MACROS = frozenset({
    "seq", "set", "map", "iset", "imap", "calc", "assert_seqs_equal",
    "assert_sets_equal", "assert_maps_equal", "assert_multisets_equal",
    "assert_isets_equal", "assert_imaps_equal", "assert_by_contradiction",
})
FLAG_ATTRIBUTES = {
    "trigger", "auto", "all_triggers", "verifier::spinoff_prover",
    "verifier::loop_isolation", "verifier::nonlinear", "verifier::bit_vector",
    "verifier::integer_ring", "allow",
}
TUNING_ATTRIBUTES = {
    "verifier::spinoff_prover", "verifier::rlimit", "verifier::loop_isolation",
}


@dataclass
class Span:
    start: int
    end: int
    kind: str
    owner: str
    name: str = ""


@dataclass
class Item:
    start: int
    end: int
    kind: str
    mode: str
    name: str
    module: Tuple[str, ...]
    container: str
    body: Optional[Tuple[int, int]] = None
    attrs: List[str] = field(default_factory=list)
    attr_spans: List[Tuple[int, int]] = field(default_factory=list)
    name_start: Optional[int] = None
    editable: bool = False

    @property
    def display(self) -> str:
        return f"{self.container}::{self.name}" if self.container else self.name

    @property
    def qualified_name(self) -> str:
        return "::".join((*self.module, self.display))


@dataclass
class Violation:
    line: int
    message: str


@dataclass
class Analysis:
    source: str
    tokens: List[Token]
    partner: List[int]
    spans: List[Span] = field(default_factory=list)
    items: List[Item] = field(default_factory=list)
    erased: List[bool] = field(default_factory=list)

    def fns(self) -> List[Item]:
        return [it for it in self.items if it.kind == "fn"]

    def proof_fn_keys(self) -> Set[Tuple[Tuple[str, ...], str, str]]:
        return {
            (it.module, it.container, it.name)
            for it in self.items
            if it.kind in ("fn", "group") and it.mode == "proof"
        }

    def identifiers(self) -> Set[str]:
        return {t.text for t in self.tokens if t.kind == "ident"}

    def kept(self) -> List[int]:
        return [i for i, gone in enumerate(self.erased) if not gone]

    def erase(self, span: Span) -> None:
        self.spans.append(span)
        self.erased[span.start:span.end] = [True] * (span.end - span.start)

    def item_at(self, index: int) -> Optional[Item]:
        best = None
        for it in self.items:
            if it.start <= index < it.end and it.kind != "container":
                if best is None or it.start >= best.start:
                    best = it
        return best

    def line_span(self, start: int, end: int) -> Tuple[int, int]:
        if not self.tokens:
            return (1, 1)
        start = min(start, len(self.tokens) - 1)
        end = max(min(end, len(self.tokens)), start + 1)
        return self.tokens[start].line, self.tokens[end - 1].line


class Analyzer:
    def __init__(self, source: str, given: Optional[Set] = None,
                 editable_functions: Optional[FrozenSet[str]] = None):
        self.source = source
        self.tokens = tokenize(source)
        self.partner = match_delimiters(self.tokens)
        self.given = given
        self.editable_functions = editable_functions
        self.spans: List[Span] = []
        self.items: List[Item] = []

    def t(self, i: int) -> Optional[Token]:
        return self.tokens[i] if 0 <= i < len(self.tokens) else None

    def is_(self, i: int, text: str) -> bool:
        tok = self.t(i)
        return tok is not None and tok.text == text

    def is_ident(self, i: int, *names: str) -> bool:
        tok = self.t(i)
        return tok is not None and tok.kind == "ident" and (not names or tok.text in names)

    def skip(self, i: int) -> int:
        tok = self.tokens[i]
        return self.partner[i] + 1 if tok.kind == "open" else i + 1

    def run(self) -> Analysis:
        self.walk_items(0, len(self.tokens), (), "", False)
        erased = [False] * len(self.tokens)
        for span in self.spans:
            for i in range(span.start, span.end):
                erased[i] = True
        return Analysis(self.source, self.tokens, self.partner, self.spans,
                        self.items, erased)

    def walk_items(self, lo: int, hi: int, module: Tuple[str, ...],
                   container: str, verus: bool) -> None:
        i = lo
        while i < hi:
            i = max(self.item(i, hi, module, container, verus), i + 1)

    def item(self, i: int, hi: int, module, container: str, verus: bool) -> int:
        start = i
        attrs: List[Tuple[int, int]] = []
        while self.is_(i, "#"):
            k = i + 1
            inner = self.is_(k, "!")
            if inner:
                k += 1
            if not self.is_(k, "["):
                break
            end = self.partner[k] + 1
            if inner:
                return end
            attrs.append((i, end))
            i = end
        if self.is_(i, ";"):
            return i + 1
        words: List[str] = []
        kind, k = "other", i
        while k < hi:
            tok = self.tokens[k]
            if tok.kind == "ident" and tok.text in ITEM_KINDS and \
                    not (tok.text == "const" and self.is_(k + 1, "fn")):
                if tok.text != "group" or words[-1:] == ["broadcast"]:
                    kind = tok.text
                    break
            if tok.kind == "ident" and self.is_(k + 1, "!"):
                kind = "macro"
                break
            if tok.kind == "open":
                if tok.text == "{":
                    break
                k = self.skip(k)
                continue
            if tok.text == ";" or tok.kind == "close":
                break
            words.append(tok.text)
            k += 1
        mode = "spec" if "spec" in words else "proof" if "proof" in words else "exec"
        if kind == "fn":
            return self.fn_item(start, attrs, k, hi, words, mode, module, container, verus)
        if kind in ("impl", "trait", "mod"):
            return self.container_item(start, k, hi, kind, module, container, verus)
        if kind == "macro":
            return self.macro_item(start, k, hi, module, container, verus)
        if kind == "group":
            return self.group_item(start, k, hi, module, container, verus)
        end = self.statement_end(k, hi)
        if kind == "use" and verus and "broadcast" in words and self.editable_functions is None:
            self.spans.append(Span(start, end, "broadcast_use", container or "module"))
        name = ""
        if kind in ("struct", "enum", "union", "type", "const", "static") and self.is_ident(k + 1):
            name = self.tokens[k + 1].text
        elif kind == "macro_rules" and self.is_ident(k + 2):
            name = self.tokens[k + 2].text
        self.items.append(Item(start, end, kind, mode, name, module, container))
        return end

    def statement_end(self, k: int, hi: int) -> int:
        while k < hi:
            tok = self.tokens[k]
            if tok.text == ";":
                return k + 1
            if tok.kind == "close":
                return k
            if tok.kind == "open":
                end = self.skip(k)
                if tok.text == "{" and (end >= hi or self.starts_item(end)):
                    return end
                k = end
                continue
            k += 1
        return hi

    def starts_item(self, i: int) -> bool:
        tok = self.t(i)
        if tok is None or tok.kind == "close" or tok.text in ("#", ";"):
            return True
        return tok.kind == "ident" and (tok.text in ITEM_START or self.is_(i + 1, "!"))

    def fn_item(self, start, attrs, k, hi, words, mode, module, container, verus) -> int:
        name = self.tokens[k + 1].text if self.is_ident(k + 1) else ""
        body = None
        j = k + 2
        end = hi
        while j < hi:
            tok = self.tokens[j]
            if tok.text == ";":
                end = j + 1
                break
            if tok.kind == "close":
                end = j
                break
            if tok.kind == "open":
                after = self.skip(j)
                if tok.text == "{" and (after >= hi or self.starts_item(after)):
                    body, end = (j, self.partner[j]), after
                    break
                j = after
                continue
            j += 1
        item = Item(start, end, "fn", mode, name, module, container, body,
                    [self.attribute_path(a) for a, _ in attrs], attrs)
        if name:
            item.name_start = self.tokens[k + 1].start
        item.editable = verus and body is not None and mode in ("exec", "proof") and not (
            {"axiom", "uninterp"} & set(words) or
            any(t.text in {"external", "external_body", "admit", "assume_termination"}
                for a, b in attrs for t in self.tokens[a:b] if t.kind == "ident")
        )
        self.items.append(item)
        if not verus:
            return end
        owner = item.display
        is_new = mode == "proof" and self.given is not None and \
            (module, container, name) not in self.given
        if is_new:
            self.spans.append(Span(start, end, "new_proof_fn", owner, name))
            return end
        if self.editable_functions is not None and (
                not item.editable or item.qualified_name not in self.editable_functions):
            return end
        for a_start, a_end in attrs:
            if self.attribute_path(a_start) in TUNING_ATTRIBUTES and mode != "spec":
                self.spans.append(Span(a_start, a_end, "tuning_attr", owner))
        if body is None:
            return end
        if mode == "proof":
            self.spans.append(Span(body[0] + 1, body[1], "proof_fn_body", owner))
        elif mode == "exec":
            self.walk_stmts(body[0] + 1, body[1], owner)
        return end

    def container_item(self, start, k, hi, kind, module, container, verus) -> int:
        j = k + 1
        while j < hi and not self.is_(j, "{") and not self.is_(j, ";"):
            j = self.skip(j)
        if j >= hi or self.is_(j, ";"):
            self.items.append(Item(start, min(j + 1, hi), kind, "exec", "", module, container))
            return j + 1
        close = self.partner[j]
        if kind == "mod":
            name = self.tokens[k + 1].text
            self.items.append(Item(start, close + 1, "container", "exec", name, module, container))
            self.walk_items(j + 1, close, module + (name,), "", verus)
        else:
            inner = self.self_type(k + 1, j) if kind == "impl" else self.tokens[k + 1].text
            self.items.append(Item(start, close + 1, "container", "exec", inner, module, container))
            self.walk_items(j + 1, close, module, inner, verus)
        return close + 1

    def self_type(self, lo: int, hi: int) -> str:
        i, depth = lo, 0
        names: List[str] = []
        while i < hi:
            text = self.tokens[i].text
            if text == "<":
                depth += 1
            elif text == ">":
                depth -= 1
            elif text == ">>":
                depth -= 2
            elif text == "for" and depth == 0:
                names = []
            elif text == "where" and depth == 0:
                break
            elif depth == 0 and self.tokens[i].kind == "ident":
                names.append(text)
            i += 1
        return names[-1] if names else ""

    def macro_item(self, start, k, hi, module, container, verus) -> int:
        name = self.tokens[k].text
        j = k + 2
        if not (self.t(j) and self.tokens[j].kind == "open"):
            return self.statement_end(k, hi)
        close = self.partner[j]
        end = close + 1
        if self.is_(end, ";"):
            end += 1
        self.items.append(Item(start, end, "macro", "exec", name, module, container))
        if name == "verus" and self.tokens[j].text == "{":
            self.walk_items(j + 1, close, module, container, True)
        return end

    def group_item(self, start, k, hi, module, container, verus) -> int:
        name = self.tokens[k + 1].text if self.is_ident(k + 1) else ""
        j = k + 2
        while j < hi and not self.is_(j, "{"):
            j += 1
        end = self.partner[j] + 1 if j < hi else hi
        self.items.append(Item(start, end, "group", "proof", name, module, container))
        if verus:
            if self.given is not None and (module, container, name) not in self.given:
                self.spans.append(Span(start, end, "new_proof_fn", "broadcast group", name))
            elif j < hi and self.editable_functions is None:
                self.spans.append(Span(j + 1, self.partner[j], "proof_fn_body", name))
        return end

    def attribute_path(self, hash_index: int) -> str:
        k = hash_index + 2 if self.is_(hash_index + 1, "!") else hash_index + 1
        return path_at(self.tokens, k + 1)[0]

    def walk_stmts(self, lo: int, hi: int, owner: str) -> None:
        i = lo
        while i < hi:
            tok = self.tokens[i]
            at_stmt = i == lo or self.tokens[i - 1].text in ("{", ";", "}")
            end = self.proof_statement(i, hi) if at_stmt and tok.kind == "ident" else None
            if end is not None:
                self.spans.append(Span(i, end[0], end[1], owner))
                i = end[0]
                continue
            if tok.kind == "ident" and (tok.text in ("while", "loop") or
                                        (tok.text == "for" and not self.is_(i + 1, "<"))):
                clauses = self.loop_clauses(i + 1, hi)
                if clauses:
                    self.spans.append(Span(clauses[0], clauses[1], "loop_spec", owner))
                    i = clauses[1]
                    continue
            i += 1

    def proof_statement(self, i: int, hi: int) -> Optional[Tuple[int, str]]:
        text = self.tokens[i].text
        if text == "proof" and self.is_(i + 1, "{"):
            return self.partner[i + 1] + 1, "proof_block"
        if text == "assert" and (self.is_(i + 1, "(") or self.is_ident(i + 1, "forall")):
            end = self.assert_end(i + 1, hi)
            return (end, "assert") if end else None
        if text == "let" and self.is_ident(i + 1, "ghost", "tracked"):
            end = self.semicolon(i + 2, hi)
            return (end, "ghost_let") if end else None
        if text in REVEAL_FORMS and self.is_(i + 1, "("):
            after = self.partner[i + 1] + 1
            return (after + 1, "reveal") if self.is_(after, ";") else None
        if text == "broadcast" and self.is_ident(i + 1, "use"):
            end = self.semicolon(i + 2, hi)
            return (end, "broadcast_use") if end else None
        return None

    def semicolon(self, k: int, hi: int) -> Optional[int]:
        while k < hi:
            tok = self.tokens[k]
            if tok.text == ";":
                return k + 1
            if tok.kind == "close":
                return None
            k = self.skip(k)
        return None

    def assert_end(self, k: int, hi: int) -> Optional[int]:
        """End of an assert statement, following Verus's grammar.

        `assert(e)` is a complete statement even without `;`, so text after
        the parenthesised condition belongs to the next statement unless it
        is `;` or a `by` clause.
        """
        if self.is_(k, "("):
            after = self.partner[k] + 1
            if after >= hi or self.tokens[after].kind == "close":
                return after
            if self.is_(after, ";"):
                return after + 1
            if self.is_ident(after, "by"):
                return self.by_end(after + 1, hi) or after
            return after
        while k < hi:
            tok = self.tokens[k]
            if tok.kind == "close" or tok.text == ";":
                return None
            if tok.kind == "ident" and tok.text == "by":
                return self.by_end(k + 1, hi)
            k = self.skip(k)
        return None

    def by_end(self, k: int, hi: int) -> Optional[int]:
        def block(j: int) -> int:
            end = self.partner[j] + 1
            return end + 1 if self.is_(end, ";") else end
        if self.is_(k, "{"):
            return block(k)
        if not self.is_(k, "("):
            return None
        after = self.partner[k] + 1
        if self.is_(after, ";"):
            return after + 1
        if self.is_(after, "{"):
            return block(after)
        if self.is_ident(after, "requires"):
            m = after + 1
            while m < hi:
                tok = self.tokens[m]
                if tok.text == "{":
                    return block(m)
                if tok.text == ";":
                    return m + 1
                if tok.kind == "close":
                    return m
                m = self.skip(m)
            return None
        return after

    def loop_clauses(self, k: int, hi: int) -> Optional[Tuple[int, int]]:
        start = self.scan_header(k, hi, stop_at_clause=True)
        if start is None or not self.is_ident(start) or self.tokens[start].text not in LOOP_CLAUSES:
            return None
        body = self.scan_header(start + 1, hi, stop_at_clause=False)
        return (start, body) if body is not None else None

    def scan_header(self, k: int, hi: int, stop_at_clause: bool) -> Optional[int]:
        """Find the loop body `{` (or, optionally, the first clause keyword).

        A depth-0 brace directly after `if`/`match`/`else` belongs to an
        expression; those keywords are reserved, so Verus's parser agrees.
        Any other brace is taken as the body, which can only end the erased
        region early.
        """
        pending = False
        while k < hi:
            tok = self.tokens[k]
            if tok.kind == "close" or tok.text == ";":
                return None
            if tok.text == "{":
                if not pending:
                    return k
                pending = False
                k = self.skip(k)
                continue
            if tok.kind == "ident":
                if tok.text in ("if", "match", "else"):
                    pending = True
                elif stop_at_clause and tok.text in LOOP_CLAUSES and \
                        self.tokens[k - 1].text not in (".", "::"):
                    return k
            k = self.skip(k)
        return None


def path_at(toks: List[Token], k: int) -> Tuple[str, int]:
    """Read `ident(::ident)*` starting at k; return the path and the next index."""
    parts: List[str] = []
    while k < len(toks) and toks[k].kind == "ident":
        parts.append(toks[k].text)
        if k + 2 < len(toks) and toks[k + 1].text == "::" and toks[k + 2].kind == "ident":
            parts.append("::")
            k += 2
        else:
            k += 1
            break
    return "".join(parts), k


def analyze(source: str, given: Optional[Set] = None,
            editable_functions: Optional[FrozenSet[str]] = None) -> Analysis:
    return Analyzer(source, given, editable_functions).run()


RLIMIT = re.compile(r"^\(\s*([0-9]+)\s*\)$")


def audit(student: Analysis, original_idents: Set[str], max_rlimit: int,
          allowed_macros: FrozenSet[str] = DEFAULT_MACROS) -> List[Violation]:
    """Check that student-editable proof material uses only permitted constructs."""
    toks = student.tokens
    out: List[Violation] = []
    seen: Set[Tuple[int, str]] = set()

    def flag(i: int, message: str) -> None:
        key = (toks[i].line, message)
        if key not in seen:
            seen.add(key)
            out.append(Violation(toks[i].line, message))

    for span in student.spans:
        if span.kind == "new_proof_fn" and span.name in original_idents:
            flag(span.start, f"new lemma name `{span.name}` is already used in the "
                             f"given file; choose a fresh name")
        own_fn = None
        if span.kind == "new_proof_fn":
            for i in range(span.start, span.end):
                if toks[i].text == "fn":
                    own_fn = i
                    break
        i = span.start
        while i < span.end:
            tok = toks[i]
            bracket = i + 2 if i + 1 < span.end and toks[i + 1].text == "!" else i + 1
            if tok.text == "#" and bracket < span.end and toks[bracket].text == "[":
                close = student.partner[bracket]
                check_attribute(student, i, bracket, close, max_rlimit, flag)
                i = close + 1
                continue
            if tok.kind == "ident":
                low = tok.text.lower()
                if tok.text in BANNED_IDENTS or any(s in low for s in BANNED_SUBSTRINGS):
                    flag(i, f"`{tok.text}` is not allowed in proof code")
                elif tok.text in NESTED_ITEM_KEYWORDS and i != own_fn:
                    flag(i, f"`{tok.text}` items cannot be declared inside proof code")
                elif i + 2 < len(toks) and toks[i + 1].text == "!" and \
                        toks[i + 2].kind == "open" and tok.text not in allowed_macros:
                    flag(i, f"macro `{tok.text}!` is not allowed in proof code "
                            f"(allowed: {', '.join(sorted(allowed_macros))})")
            i += 1
    return out


def check_attribute(student: Analysis, hash_i: int, bracket: int, close: int,
                    max_rlimit: int, flag) -> None:
    toks = student.tokens
    path, k = path_at(toks, bracket + 1)
    args = student.source[toks[k].start:toks[close - 1].end] if k < close else ""
    if path == "verifier::rlimit":
        m = RLIMIT.match(args)
        if not m:
            flag(hash_i, "`#[verifier::rlimit(..)]` needs a number (`infinity` is not allowed)")
        elif int(m.group(1)) > max_rlimit:
            flag(hash_i, f"`#[verifier::rlimit({m.group(1)})]` exceeds the exam limit {max_rlimit}")
        return
    if path not in FLAG_ATTRIBUTES:
        flag(hash_i, f"attribute `#[{path or '?'}]` is not allowed in proof code")
