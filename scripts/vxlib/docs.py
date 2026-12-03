"""Offline access to the Verus guide, vstd sources, and verified examples."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .lexer import LexError
from .proofs import analyze
from .runner import ROOT

DOCS = ROOT / "tools" / "verus-docs"
SNAPSHOT = DOCS / "repo"
SUBMODULE = ROOT / "tools" / "verus-guide"
VSTD = ROOT / "tools" / "verus" / "vstd"
GUIDE_REL = Path("source/docs/guide/src")
TESTS_REL = Path("source/rust_verify_test/tests")
EXAMPLES_REL = Path("examples")
ARCHIVE_PATHS = [str(GUIDE_REL), str(EXAMPLES_REL), str(TESTS_REL)]
INCLUDE = re.compile(r"\{\{#(?:rustdoc_)?include\s+([^\s}]+)\s*\}\}")
ANCHOR_LINE = re.compile(r"^\s*//\s*ANCHOR(?:_END)?\s*:")
SUMMARY_LINE = re.compile(r"^(\s*)(?:- )?\[(.+?)\]\((?:\./)?([^)]+?\.md)\)")
TEST_MARK = re.compile(r"#\[test\]\s+(\w+)")


@dataclass
class Page:
    id: str
    title: str
    path: Path
    depth: int
    section: str


def docs_root() -> Tuple[Path, str]:
    meta = DOCS / "VERSION.json"
    if (SNAPSHOT / GUIDE_REL).is_dir():
        info = json.loads(meta.read_text()) if meta.exists() else {}
        return SNAPSHOT, f"snapshot {info.get('version', '?')}"
    if (SUBMODULE / GUIDE_REL).is_dir():
        return SUBMODULE, "submodule working tree (may not match the installed Verus; " \
                          "instructors: run `vx docs sync`)"
    raise SystemExit("vx: no Verus guide found; instructors: run `vx docs sync`")


def pages(root: Optional[Path] = None) -> List[Page]:
    src = (root or docs_root()[0]) / GUIDE_REL
    found: List[Page] = []
    seen = set()
    section = ""
    for line in (src / "SUMMARY.md").read_text().splitlines():
        if line.startswith("# "):
            section = line[2:].strip()
            continue
        m = SUMMARY_LINE.match(line)
        if m:
            path = src / m.group(3)
            pid = path.stem
            if pid not in seen and path.exists():
                seen.add(pid)
                found.append(Page(pid, m.group(2), path, len(m.group(1)) // 2, section))
    for path in sorted(src.glob("*.md")):
        if path.stem not in seen and path.name != "SUMMARY.md":
            first = next((l[2:].strip() for l in path.read_text().splitlines()
                          if l.startswith("# ")), path.stem)
            found.append(Page(path.stem, first, path, 0, "(not in table of contents)"))
    return found


def select_lines(lines: List[str], selector: str) -> List[str]:
    if re.fullmatch(r"\d*(:\d*)?", selector):
        a, _, b = selector.partition(":")
        lo = int(a) - 1 if a else 0
        hi = (int(b) if b else len(lines)) if ":" in selector else lo + 1
        return lines[lo:hi]
    out, active = [], False
    for line in lines:
        if re.match(rf"^\s*//\s*ANCHOR\s*:\s*{re.escape(selector)}\s*$", line):
            active = True
        elif re.match(rf"^\s*//\s*ANCHOR_END\s*:\s*{re.escape(selector)}\s*$", line):
            active = False
        elif active:
            out.append(line)
    return out


def missing_include(target: str, file: Path, page: Path) -> str:
    # A full checkout has every file, and a snapshot has everything under ARCHIVE_PATHS, so a
    # file missing from either place is missing upstream (a broken include in the guide itself).
    root = next((a.resolve() for a in page.parents if a / GUIDE_REL in page.parents), None)
    if root is not None and ((root / ".git").exists() or
                             any(file.is_relative_to(root / p) for p in ARCHIVE_PATHS)):
        return f"[vx: the guide includes {target}, which does not exist in the Verus " \
               f"sources at this version]"
    return f"[vx: included file {target} is outside the offline snapshot; instructors: add " \
           f"its directory to ARCHIVE_PATHS and run `vx docs sync`]"


def resolve(path: Path) -> str:
    def replace(m: re.Match) -> str:
        target, _, selector = m.group(1).partition(":")
        file = (path.parent / target).resolve()
        if not file.exists():
            return missing_include(target, file, path)
        lines = file.read_text().splitlines()
        if selector:
            lines = select_lines(lines, selector)
        return "\n".join(l for l in lines if not ANCHOR_LINE.match(l))
    return INCLUDE.sub(replace, path.read_text())


def page_output(text: str, use_pager: bool) -> None:
    if use_pager and sys.stdout.isatty():
        pager = os.environ.get("PAGER", "less -RFX")
        try:
            proc = subprocess.Popen(pager, shell=True, stdin=subprocess.PIPE)
            proc.communicate(text.encode())
            return
        except OSError:
            pass
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def find_page(query: str) -> List[Page]:
    allp = pages()
    norm = lambda s: re.sub(r"[-_\s]+", "", s.lower())
    q = norm(query)
    for test in (lambda p: p.id == query, lambda p: norm(p.id) == q,
                 lambda p: norm(p.title) == q):
        hits = [p for p in allp if test(p)]
        if hits:
            return hits
    return [p for p in allp if q in norm(p.id) or q in norm(p.title)]


def guide(query: Optional[str], search: Optional[str], use_pager: bool, show_path: bool) -> int:
    root, label = docs_root()
    if search:
        return guide_search(search)
    if not query:
        out = [f"Verus guide — {label}", "  vx guide PAGE      read a page (code examples included)",
               "  vx guide -s REGEX  search every page", ""]
        section = None
        for p in pages():
            if p.section != section:
                section = p.section
                out.append(f"\n{section}")
            out.append(f"  {'  ' * p.depth}{p.id:<{34 - 2 * p.depth}} {p.title}")
        page_output("\n".join(out), use_pager)
        return 0
    hits = find_page(query)
    if not hits:
        print(f"vx: no guide page matches `{query}`; try `vx guide -s {query}`")
        return 1
    if len(hits) > 1:
        print(f"vx: `{query}` matches several pages:")
        for p in hits:
            print(f"  {p.id:34} {p.title}")
        return 1
    page = hits[0]
    if show_path:
        resolved = DOCS / "guide-md" / f"{page.id}.md"
        print(resolved if resolved.exists() else page.path)
        return 0
    header = f"<!-- vx guide {page.id} — {page.title} — {label} -->\n\n"
    page_output(header + resolve(page.path), use_pager)
    return 0


def guide_search(pattern: str, limit: int = 3) -> int:
    rx = re.compile(pattern, re.I)
    results = []
    for p in pages():
        lines = resolve(p.path).splitlines()
        hits = [(n, l.strip()) for n, l in enumerate(lines, 1) if rx.search(l)]
        if hits:
            results.append((len(hits), p, hits))
    if not results:
        print(f"vx: no guide page mentions /{pattern}/")
        return 1
    for count, p, hits in sorted(results, key=lambda r: -r[0]):
        print(f"{p.id}  ({p.title}) — {count} hit{'s' * (count != 1)}")
        for n, text in hits[:limit]:
            print(f"    {n:4d}: {text[:110]}")
    print(f"\nread a page with: vx guide PAGE")
    return 0


def vstd_files() -> List[Path]:
    if not VSTD.is_dir():
        raise SystemExit(f"vx: vstd sources not found at {VSTD}")
    return sorted(VSTD.rglob("*.rs"))


def doc_start(source: str, offset: int) -> int:
    lines = source[:offset].split("\n")
    keep = len(lines) - 1
    while keep > 0 and lines[keep - 1].strip().startswith(("///", "#[", "#![")):
        keep -= 1
    return len("\n".join(lines[:keep])) + (1 if keep else 0)


def vstd_lookup(name: str, body: bool, limit: int = 6) -> int:
    container, _, short = name.rpartition("::")
    word = re.compile(rf"\b{re.escape(short)}\b")
    hits = []
    for path in vstd_files():
        text = path.read_text()
        if not word.search(text):
            continue
        try:
            a = analyze(text)
        except (LexError, IndexError, KeyError):
            continue
        for it in a.items:
            if it.name != short or (container and it.container != container.split("::")[-1]):
                continue
            hits.append((path, a, it))
    if not hits:
        print(f"vx: no vstd definition named `{name}`; try `vx vstd -s {short}`")
        return 1
    hits.sort(key=lambda h: (h[2].kind != "fn", len(str(h[0])), h[2].start))
    for path, a, it in hits[:limit]:
        toks = a.tokens
        start = doc_start(a.source, toks[it.start].start)
        if it.kind == "fn" and it.body and not body and it.mode != "spec":
            end = toks[it.body[0]].start
            text = a.source[start:end].rstrip() + " { ... }"
        else:
            end = toks[it.end - 1].end
            text = a.source[start:end]
        lines = text.splitlines()
        if len(lines) > 80 and not body:
            lines = lines[:80] + [f"    ... ({len(lines) - 80} more lines; use --body)"]
        rel = path.relative_to(VSTD.parent)
        owner = f"  (in impl/trait {it.container})" if it.container else ""
        print(f"── {rel}:{toks[it.start].line}{owner}")
        print("\n".join(lines))
        print()
    if len(hits) > limit:
        print(f"... and {len(hits) - limit} more; qualify the name, e.g. `vx vstd Seq::{short}`:")
        for path, a, it in hits[limit:limit + 20]:
            print(f"    {it.container + '::' if it.container else ''}{it.name}   "
                  f"{path.relative_to(VSTD.parent)}:{a.tokens[it.start].line}")
    return 0


def vstd_search(pattern: str, limit: int = 60) -> int:
    rx = re.compile(pattern)
    shown = 0
    for path in vstd_files():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if rx.search(line):
                if shown == limit:
                    print(f"... (more matches; refine the pattern)")
                    return 0
                print(f"{path.relative_to(VSTD.parent)}:{n}: {line.strip()[:120]}")
                shown += 1
    if not shown:
        print(f"vx: no match for /{pattern}/ in vstd")
        return 1
    return 0


def visible_through_trait(a, it) -> bool:
    """Methods of a `pub trait`, and of `impl Trait for T`, are public without saying `pub`."""
    owners = [c for c in a.items if c.kind == "container" and c.start <= it.start < c.end]
    if not owners:
        return False
    owner = max(owners, key=lambda c: c.start)
    i = owner.start
    while a.tokens[i].text == "#" and a.tokens[i + 1].text == "[":
        i = a.partner[i + 1] + 1
    head = [t.text for t in a.tokens[i:a.partner[owner.end - 1]]]
    if "trait" in head:
        return "pub" in head[:head.index("trait")]
    return "impl" in head and any(t == "for" and nxt != "<" for t, nxt in zip(head, head[1:]))


def vstd_outline(name: str) -> int:
    files = [p for p in vstd_files() if p.stem == name or p.name == name or
             str(p.relative_to(VSTD)) == name]
    if not files:
        print(f"vx: no vstd file `{name}`; files: " +
              ", ".join(sorted({p.stem for p in vstd_files()})))
        return 1
    for path in files:
        rel = path.relative_to(VSTD.parent)
        try:
            a = analyze(path.read_text())
        except (LexError, IndexError, KeyError) as e:
            print(f"── {rel}  (skipped: vx could not parse this file: {e!r}; "
                  f"try `vx vstd -s REGEX`)")
            continue
        print(f"── {rel}")
        for it in a.fns():
            k = it.attr_spans[-1][1] if it.attr_spans else it.start
            first = k
            while a.tokens[k].text != "fn":
                k += 1
            words = [t.text for t in a.tokens[first:k]]
            if "pub" not in words and not visible_through_trait(a, it):
                continue
            end = it.body[0] if it.body else it.end
            sig_end = next((i for i in range(k, end) if a.tokens[i].text in
                            ("requires", "ensures", "recommends", "decreases", "returns",
                             "where", "opens_invariants")), end)
            sig = " ".join(a.source[a.tokens[k].start:a.tokens[sig_end - 1].end].split())
            mode = "axiom" if "axiom" in words else it.mode
            owner = f"{it.container}::" if it.container else ""
            print(f"  {a.tokens[it.start].line:5d}  {mode:5s} {owner}{sig[3:]}")
    return 0


def example_files() -> List[Path]:
    root, _ = docs_root()
    files = []
    for rel in (EXAMPLES_REL, TESTS_REL):
        if (root / rel).is_dir():
            files += sorted((root / rel).rglob("*.rs"))
    return files


def tests_in(lines: List[str]) -> List[Tuple[str, int, int, str]]:
    marks = [(n, m.group(1)) for n, l in enumerate(lines) for m in [TEST_MARK.search(l)] if m]
    blocks = []
    for idx, (n, name) in enumerate(marks):
        start = n - 1 if n > 0 and "test_verify_one_file" in lines[n - 1] else n
        end = (marks[idx + 1][0] - 1) if idx + 1 < len(marks) else len(lines)
        if idx + 1 < len(marks) and "test_verify_one_file" in lines[end - 1]:
            end -= 1
        text = "\n".join(lines[start:end])
        outcome = "verifies" if "=> Ok(" in text else "expected to fail" if "=> Err(" in text else ""
        blocks.append((name, start + 1, end, outcome))
    return blocks


def short_path(path: Path) -> str:
    root, _ = docs_root()
    rel = path.relative_to(root)
    return str(rel).replace(str(TESTS_REL) + "/", "tests/")


def examples_search(pattern: str, limit: int = 40) -> int:
    rx = re.compile(pattern)
    groups = []
    for path in example_files():
        lines = path.read_text().splitlines()
        hits = [n for n, l in enumerate(lines, 1) if rx.search(l)]
        if not hits:
            continue
        blocks = tests_in(lines)
        if blocks:
            shared = [n for n in hits if n < blocks[0][1]]
            if shared:  # code shared by the tests (imports, common definitions)
                groups.append((short_path(path), "shared code", shared, lines))
            for name, lo, hi, outcome in blocks:
                inside = [n for n in hits if lo <= n <= hi]
                if inside:
                    groups.append((f"{short_path(path)}::{name}", outcome, inside, lines))
        else:
            groups.append((short_path(path), "", hits, lines))
    if not groups:
        print(f"vx: no example mentions /{pattern}/")
        return 1
    for ref, outcome, hits, lines in groups[:limit]:
        tag = f"  [{outcome}]" if outcome else ""
        print(f"{ref}{tag} — {len(hits)} hit{'s' * (len(hits) != 1)}")
        print(f"    {hits[0]:5d}: {lines[hits[0] - 1].strip()[:110]}")
    if len(groups) > limit:
        print(f"... {len(groups) - limit} more; refine the pattern")
    print("\nshow one with: vx examples --show REF")
    return 0


def examples_show(ref: str, use_pager: bool) -> int:
    file_part, _, test = ref.partition("::")
    files = example_files()
    candidates = [p for p in files if short_path(p) == file_part] or \
                 [p for p in files if short_path(p).endswith("/" + file_part) or p.name == file_part]
    if not candidates:
        print(f"vx: no example file `{file_part}`")
        return 1
    if len(candidates) > 1 and test:
        candidates = [p for p in candidates
                      if any(b[0] == test for b in tests_in(p.read_text().splitlines()))] \
                     or candidates
    if len(candidates) > 1:
        print(f"vx: `{file_part}` matches several example files; give the full path:")
        for p in candidates[:20]:
            print(f"  vx examples --show {short_path(p)}{'::' + test if test else ''}")
        if len(candidates) > 20:
            print(f"  ... and {len(candidates) - 20} more")
        return 1
    path = candidates[0]
    lines = path.read_text().splitlines()
    lo, hi, outcome = 1, len(lines), ""
    if test:
        match = [b for b in tests_in(lines) if b[0] == test]
        if not match:
            print(f"vx: no test `{test}` in {short_path(path)}")
            return 1
        _, lo, hi, outcome = match[0]
    out = [f"── {short_path(path)}" + (f"::{test}  [{outcome}]" if test else "")]
    if test and outcome == "expected to fail":
        out.append("   lines marked ✗ are where Verus reports the expected error (`// FAILS`)")
    for n in range(lo, hi + 1):
        mark = "✗" if "// FAILS" in lines[n - 1] else " "
        out.append(f"{mark}{n:5d} | {lines[n - 1]}")
    page_output("\n".join(out), use_pager)
    return 0


def status() -> int:
    from .runner import VERUS, version
    print(f"Verus binary   {VERUS}  (version {version()})")
    print(f"vstd sources   {VSTD}  ({len(vstd_files())} files)")
    try:
        root, label = docs_root()
        print(f"guide/examples {root}  ({label})")
    except SystemExit as e:
        print(f"guide/examples missing — {e}")
    html = DOCS / "guide.html"
    if html.exists():
        print(f"guide (HTML)   {html}  (open in any browser, works offline)")
    md = DOCS / "guide-md"
    if md.is_dir():
        print(f"guide (md)     {md}  (one file per page with code included)")
    return 0


def sync() -> int:
    from .runner import VERUS
    meta = json.loads((VERUS.parent / "version.json").read_text())["verus"]
    commit = meta["commit"]
    proc = subprocess.run(["git", "-C", str(SUBMODULE), "archive", "--format=tar", commit,
                           *ARCHIVE_PATHS], capture_output=True)
    if proc.returncode != 0:
        print(proc.stderr.decode(), file=sys.stderr)
        print(f"vx: commit {commit} of the installed Verus is not in {SUBMODULE}",
              file=sys.stderr)
        return 1
    # Build the complete new snapshot next to the old one, then swap it in, so a failure at
    # any step leaves the previous snapshot untouched.
    staging = Path(tempfile.mkdtemp(prefix="vx-docs-", dir=str(DOCS.parent)))
    new = staging / DOCS.name  # plain mkdir, so it gets normal permissions (mkdtemp's are 0700)
    notes = []
    try:
        new.mkdir()
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            for member in tar.getmembers():
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    raise SystemExit(f"vx: unsafe path in archive: {member.name}")
            tar.extractall(new / SNAPSHOT.name)
        (new / "VERSION.json").write_text(json.dumps(
            {"version": meta["version"], "commit": commit, "paths": ARCHIVE_PATHS}, indent=2) + "\n")
        out = new / "guide-md"
        out.mkdir()
        for p in pages(new / SNAPSHOT.name):
            (out / f"{p.id}.md").write_text(resolve(p.path))
        if not shutil.which("pandoc"):
            notes.append("pandoc not found; skipped guide.html (the terminal and .md views "
                         "still work)")
        else:
            error = build_html(new)
            notes.append(f"single-page HTML guide: {DOCS / 'guide.html'}" if error is None
                         else "pandoc failed; skipped guide.html:\n" + error)
        replace_dir(new, DOCS)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    print(f"snapshot of Verus {meta['version']} docs written to {DOCS}")
    print("\n".join(notes))
    return 0


def replace_dir(new: Path, target: Path) -> None:
    """Move `new` to `target`; any old `target` is deleted only once `new` is in its place."""
    if not target.exists():
        new.rename(target)
        return
    old = Path(tempfile.mkdtemp(prefix="vx-docs-old-", dir=str(target.parent))) / target.name
    target.rename(old)
    try:
        new.rename(target)
    except OSError:
        old.rename(target)
        old.parent.rmdir()
        raise
    shutil.rmtree(old.parent, ignore_errors=True)


def build_html(docs: Path) -> Optional[str]:
    """Write docs/guide.html from the snapshot in docs/; returns pandoc's error, if any."""
    chunks = []
    for p in pages(docs / SNAPSHOT.name):
        body = resolve(p.path)
        body = re.sub(r"\]\((?:\./)?([\w\-]+)\.md(#[\w\-]+)?\)",
                      lambda m: f"](#page-{m.group(1)})", body)
        body = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body)
        chunks.append(f'\n\n<a id="page-{p.id}"></a>\n\n' + body)
    source = docs / "guide-all.md"
    source.write_text("".join(chunks))
    proc = subprocess.run(["pandoc", str(source), "-f", "markdown-yaml_metadata_block",
                           "-s", "--toc", "--toc-depth=1", "-o", str(docs / "guide.html"),
                           "--metadata", "title=Verus guide (offline)"],
                          capture_output=True, text=True)
    source.unlink()
    return None if proc.returncode == 0 else proc.stderr[-2000:]
