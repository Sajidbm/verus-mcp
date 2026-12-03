"""A token-level lexer for Rust source extended with Verus operators."""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from typing import List


class LexError(Exception):
    pass


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    start: int
    end: int
    line: int


MULTI_PUNCT = sorted(
    [
        "<==>", "=~~=", "!~~=", "!==", "===", "...", "..=", "<<=", ">>=", "==>", "<==", "&&&",
        "|||", "=~=", "!~=", "::", "->", "=>", "==", "!=", "<=", ">=", "&&",
        "||", "+=", "-=", "*=", "/=", "%=", "^=", "&=", "|=", "<<", ">>", "..",
    ],
    key=len,
    reverse=True,
)
OPEN = {"(": ")", "[": "]", "{": "}"}
CLOSE = {v: k for k, v in OPEN.items()}

IDENT = re.compile(r"(?:r#)?[^\W\d]\w*")
NUMBER = re.compile(
    r"(?:0x[0-9a-fA-F_]+|0o[0-7_]+|0b[01_]+|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?"
    r"(?:[eE][+-]?[0-9_]+)?)(?:[^\W\d]\w*)?"
)
CHAR = re.compile(r"b?'(?:\\(?:u\{[0-9a-fA-F_]+\}|x[0-9a-fA-F]{2}|.)|[^\\'\n])'")
LIFETIME = re.compile(r"'[^\W\d]\w*")
RAW_STRING = re.compile(r'(?:br|cr|r)(#*)"')
STRING_PREFIX = re.compile(r'(?:b|c)?"')


def tokenize(source: str) -> List[Token]:
    newlines = [m.start() for m in re.finditer("\n", source)]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(newlines, pos - 1) + 1

    tokens: List[Token] = []
    i, n = (1 if source.startswith("\ufeff") else 0), len(source)
    while i < n:
        ch = source[i]
        if ch.isspace():
            i += 1
            continue
        if source.startswith("//", i):
            j = source.find("\n", i)
            i = n if j == -1 else j
            continue
        if source.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if source.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif source.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                raise LexError(f"line {line_of(i)}: unterminated block comment")
            i = j
            continue
        m = RAW_STRING.match(source, i)
        if m:
            close = '"' + m.group(1)
            j = source.find(close, m.end())
            if j == -1:
                raise LexError(f"line {line_of(i)}: unterminated raw string")
            end = j + len(close)
            tokens.append(Token("lit", source[i:end], i, end, line_of(i)))
            i = end
            continue
        m = STRING_PREFIX.match(source, i)
        if m:
            j = m.end()
            while j < n and source[j] != '"':
                j += 2 if source[j] == "\\" else 1
            if j >= n:
                raise LexError(f"line {line_of(i)}: unterminated string")
            tokens.append(Token("lit", source[i:j + 1], i, j + 1, line_of(i)))
            i = j + 1
            continue
        if ch == "'" or source.startswith("b'", i):
            m = CHAR.match(source, i)
            if m:
                tokens.append(Token("lit", m.group(), i, m.end(), line_of(i)))
                i = m.end()
                continue
            m = LIFETIME.match(source, i)
            if m:
                tokens.append(Token("lifetime", m.group(), i, m.end(), line_of(i)))
                i = m.end()
                continue
        if ch.isdigit():
            m = NUMBER.match(source, i)
            tokens.append(Token("lit", m.group(), i, m.end(), line_of(i)))
            i = m.end()
            continue
        m = IDENT.match(source, i)
        if m:
            tokens.append(Token("ident", m.group(), i, m.end(), line_of(i)))
            i = m.end()
            continue
        if ch in OPEN:
            tokens.append(Token("open", ch, i, i + 1, line_of(i)))
            i += 1
            continue
        if ch in CLOSE:
            tokens.append(Token("close", ch, i, i + 1, line_of(i)))
            i += 1
            continue
        for op in MULTI_PUNCT:
            if source.startswith(op, i):
                break
        else:
            op = ch
        tokens.append(Token("punct", op, i, i + len(op), line_of(i)))
        i += len(op)
    return tokens


def comparison_keys(tokens: List[Token], indices: List[int]) -> List[str]:
    """Token texts, with punctuation adjacency kept so `& &` and `&&` differ."""
    keys = []
    for i in indices:
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        joint = tok.kind == "punct" and nxt is not None and nxt.kind == "punct" \
            and nxt.start == tok.end
        keys.append(tok.text + ("\u2040" if joint else ""))
    return keys


def match_delimiters(tokens: List[Token]) -> List[int]:
    """Map each delimiter index to its partner; other entries are -1."""
    partner = [-1] * len(tokens)
    stack: List[int] = []
    for idx, tok in enumerate(tokens):
        if tok.kind == "open":
            stack.append(idx)
        elif tok.kind == "close":
            if not stack or OPEN[tokens[stack[-1]].text] != tok.text:
                raise LexError(f"line {tok.line}: unbalanced '{tok.text}'")
            opener = stack.pop()
            partner[opener], partner[idx] = idx, opener
    if stack:
        raise LexError(f"line {tokens[stack[-1]].line}: unclosed '{tokens[stack[-1]].text}'")
    return partner
