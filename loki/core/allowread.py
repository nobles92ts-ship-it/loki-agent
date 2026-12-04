"""Guest file access for sealed runs — Loki reads, the model never touches disk.

A sealed run (``providers.codex.run_sealed``) has no tools, which is what makes
it safe and also what makes it useless for "what's in the shared docs folder?".
This module gives that back without giving a tool back: Python lists, searches
and reads files *only under the folders the guest manifest grants*, applies
hard caps, and hands the result to the model as text in the prompt.

The containment rule is one function, :func:`inside`. Every path is resolved —
symlinks and junctions followed — before it is compared with the resolved
roots, so a link inside a shared folder that points out of it resolves out of
it and is refused. Directory walks do not follow links at all.

What the model still decides is *what to ask for*, through a two-turn exchange
(:func:`run`): it either answers, or replies with a JSON request naming listed
paths to read and keywords to search. The request is data; nothing in it can
widen the roots, which come only from the manifest.

A search index (:mod:`loki.core.searchindex`), when configured, only ranks:
each path it names goes through :func:`inside` like any other, and the section
shown is read from the file.

Narrower than Claude's deny rules on purpose: the worker's own tree, the org
registry, credential files and secret-looking names are excluded even inside a
granted folder, and only text files and spreadsheets (read as text) are
readable. A manifest folder outside WORK_DIR is a root here and nowhere else
(:func:`loki.core.scope.outside_root`).
"""
from __future__ import annotations

import itertools
import json
import os
import re
import time
from pathlib import Path

from . import config, files, guard, scope, searchindex
from .config import log

MAX_LISTED = 300            # entries shown to the model in turn 1
MAX_WALK = 5000             # files visited per walk, so a huge share can't stall a reply
MAX_READ_FILES = 6
MAX_FILE_CHARS = 12000
MAX_SEARCH_HITS = 40
MAX_HITS_PER_FILE = 8       # so one log or json cannot take every hit
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_SHEET_BYTES = 8 * 1024 * 1024     # zipped: a 2 MB table unzips to far more
MAX_SEARCH_BYTES = 64 * 1024 * 1024   # a whole share, not just what sorts first
MAX_HIT_CHARS = 600                   # a table row together with its column names
MAX_TOTAL_CHARS = 40000
MAX_KEYWORDS = 5
MAX_REQUESTS = 2            # a second search can use the words the first one found
MAX_SECTIONS = 4            # sections a search index points to, per search —
MAX_SECTION_CHARS = 1500    # small beside MAX_TOTAL_CHARS, so requested files still fit

TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml",
                 ".html", ".htm", ".xml", ".log", ".ini", ".toml", ".rst"}
SHEET_SUFFIXES = {".xlsx", ".xlsm"}
MAX_CACHED_CHARS = 2 * MAX_SEARCH_BYTES   # texts kept between searches, all files
_texts: dict = {}                     # (path, mtime, size) → (text, lowered text)
_cached_chars = 0
_SECRET_NAME = re.compile(
    r"(^\.env|\.pem$|\.key$|\.p12$|\.pfx$|\.kdbx$|id_rsa|id_ed25519|credential|"
    r"secret|token|password|\.sqlite|\.db$)", re.I)


def _sensitive_part(name: str) -> bool:
    return (name.startswith(".") or bool(_SECRET_NAME.search(name))
            or name.lower() in {"private", "_no_sync"})


def _norm(p: Path) -> str:
    return os.path.normcase(str(p))


def is_under(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([_norm(path), _norm(root)]) == _norm(root)
    except ValueError:                      # different drives
        return False


def _excluded() -> list[Path]:
    """Never readable, even inside a granted folder."""
    out = [Path(config.WORK_DIR) / "loki" / "orgs", Path(config.BASE),
           Path(os.path.expanduser("~/.claude"))]
    if config.CLAUDE_CONFIG_DIR:
        out.append(Path(config.CLAUDE_CONFIG_DIR))
    out += [Path(f) for f in guard._secret_files()]
    resolved = []
    for p in out:
        try:
            resolved.append(p.resolve())
        except Exception:
            continue
    return resolved


def _valid_root(root: Path) -> Path | None:
    """Reject a grant whose top-level folder became a link or left WORK_DIR —
    unless it is a folder outside WORK_DIR that the manifest may name."""
    try:
        work = Path(config.WORK_DIR).resolve(strict=True)
        if root.is_symlink() or _isjunction(str(root)):
            return None
        rr = root.resolve(strict=True)
        if not rr.is_dir():
            return None
        if is_under(rr, work):
            return rr
        return scope.outside_root(str(root))
    except (OSError, RuntimeError, ValueError):
        return None


def _valid_roots(roots: list[Path]) -> list[Path]:
    return [rr for r in roots if (rr := _valid_root(r)) is not None]


def inside(path: Path | str, roots: list[Path], _fixed=None) -> Path | None:
    """The resolved file when it is a readable text file under a root, else None.

    Resolution happens first, so a symlink or junction is judged by where it
    leads, not by where it sits. ``_fixed`` is a walk's ``(valid roots,
    excluded)``, worked out once per walk instead of once per file."""
    try:
        rp = Path(path).resolve(strict=True)
    except Exception:
        return None
    if not rp.is_file():
        return None
    valid, excluded = _fixed or (_valid_roots(roots), _excluded())
    grants = [rr for rr in valid if is_under(rp, rr)]
    if not grants:
        return None
    if any(is_under(rp, x) for x in excluded):
        return None
    # Direct read requests must obey the same hidden-directory boundary as
    # listing/search; otherwise a guessed path could reach .git or a vault.
    rel_parts = rp.relative_to(grants[0]).parts
    sheet = rp.suffix.lower() in SHEET_SUFFIXES
    if (any(_sensitive_part(part) for part in rel_parts)
            or rp.name.startswith("~")      # Office lock files, stray drafts
            or not (sheet or rp.suffix.lower() in TEXT_SUFFIXES)):
        return None
    try:
        if rp.stat().st_size > (MAX_SHEET_BYTES if sheet else MAX_FILE_BYTES):
            return None
    except OSError:
        return None
    return rp


def _render_sheets(sheets) -> str:
    """One line per row, each cell named by its column's first-row header, so a
    single search hit says which number is which."""
    out = []
    for name, rows in sheets:
        if not rows:
            continue
        head = [" ".join(h.split()) for h in rows[0][1]]
        out.append(f"[{name} row {rows[0][0]}] " + " | ".join(h for h in head if h))
        for num, cells in rows[1:]:
            pairs = [f"{head[i] if i < len(head) and head[i] else _letters(i)}="
                     f"{' '.join(v.split())}" for i, v in enumerate(cells) if v.strip()]
            if pairs:
                out.append(f"[{name} row {num}] " + " | ".join(pairs))
    return "\n".join(out)


def _letters(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _text(rp: Path) -> str | None:
    """A readable file's text — a spreadsheet rendered by :func:`_render_sheets`
    — or None if it changed, grew past its cap or cannot be parsed."""
    got = _cached(rp)
    return got[0] if got else None


def _cached(rp: Path) -> tuple[str, str] | None:
    """(text, lowered text with ``=`` as a space), kept until the file changes.

    Every search reads every shared file, and rereading, decoding and
    lowercasing a share of a few thousand files took seconds per search on a
    real install; a stat a file is cheap. A changed file has a new key, so a
    stale text is never served. Past MAX_CACHED_CHARS the cache starts over."""
    global _cached_chars
    try:
        st = rp.stat()
        key = (str(rp), st.st_mtime_ns, st.st_size)
        if key in _texts:
            return _texts[key]
        sheet = rp.suffix.lower() in SHEET_SUFFIXES
        cap = MAX_SHEET_BYTES if sheet else MAX_FILE_BYTES
        with rp.open("rb") as f:
            data = f.read(cap + 1)
        if len(data) > cap:
            return None
        text = (_render_sheets(files.sheet_rows(data)) if sheet
                else data.decode("utf-8", errors="replace"))
        entry = (text, text.lower().replace("=", " "))
        size = len(text) + len(entry[1])
        if _cached_chars + size > MAX_CACHED_CHARS:
            _texts.clear()
            _cached_chars = 0
        _texts[key] = entry
        _cached_chars += size
        return entry
    except Exception:                       # gone, locked, or not really a zip
        return None


def warm(roots: list[Path]) -> None:
    """Read every shared file once, so the first search after a start does not
    pay for parsing every spreadsheet — measured at 15 s against 6 s warm."""
    try:
        t = time.perf_counter()
        n = sum(1 for rp in _walk(roots) if _cached(rp))
        log.info("allowread: warmed %d files in %.1fs", n, time.perf_counter() - t)
    except Exception:
        log.exception("allowread: warm-up failed")


def _label(rp: Path, roots: list[Path]) -> str:
    for r in roots:
        rr = _valid_root(r)
        if rr is not None and is_under(rp, rr):
            return (r.name + "/" + os.path.relpath(rp, rr)).replace("\\", "/")
    return rp.name


def _from_label(label: str, roots: list[Path]) -> Path | None:
    """``<root name>/<relative path>`` → the file, or None if it leaves the root."""
    label = str(label).replace("\\", "/").strip().lstrip("/")
    head, _, rest = label.partition("/")
    for r in roots:
        if r.name.lower() == head.lower() and rest:
            return inside(r / rest, roots)
    return None


def _walk(roots: list[Path]):
    """Readable files under the roots, never following a link out."""
    seen = 0
    fixed = (_valid_roots(roots), _excluded())
    for root in roots:
        if _valid_root(root) is None:
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if not _sensitive_part(d)
                and not os.path.islink(os.path.join(dirpath, d))
                and not _isjunction(os.path.join(dirpath, d)))
            for name in sorted(filenames):
                seen += 1
                if seen > MAX_WALK:
                    return
                rp = inside(Path(dirpath) / name, roots, fixed)
                if rp is not None:
                    yield rp


def _isjunction(p: str) -> bool:
    fn = getattr(os.path, "isjunction", None)
    return bool(fn and fn(p))


def listing(roots: list[Path]) -> str:
    """Up to MAX_LISTED files shared fairly between the roots: a small folder is
    listed whole and leaves its unused slots to the bigger ones."""
    found = [list(itertools.islice(_walk([r]), MAX_LISTED + 1)) for r in roots]
    take = [0] * len(found)
    left = MAX_LISTED
    order = sorted(range(len(found)), key=lambda i: len(found[i]))
    for n, i in enumerate(order):
        take[i] = min(len(found[i]), left // (len(order) - n))
        left -= take[i]
    names = []
    for root, rps, k in zip(roots, found, take):
        names += [_label(rp, roots) for rp in rps[:k]]
        if len(rps) > k:
            names.append(f"… ({root.name}: more not listed — use search)")
    return "\n".join(names)


def _squash(s: str) -> str:
    """``회의 노트`` and ``회의_노트.md`` compare equal."""
    return re.sub(r"[\s_\-]+", "", s.lower())


def _scores(line: str, lows: list[str], words: list[list[str]]) -> list[int]:
    """Per keyword: 2 when the line has it as written, 1 when it has all of its
    words apart ("가입 회비" in "가입 월 회비"), else 0. ``=`` counts as a space,
    so "Type stealth" is as written in a spreadsheet row's ``Type=stealth`` —
    not merely apart, as in a row whose name says stealth and whose Type is
    something else."""
    return _scores_low(line.lower().replace("=", " "), lows, words)


def _scores_low(low: str, lows: list[str], words: list[list[str]]) -> list[int]:
    """:func:`_scores` of a line already lowered, as the text cache keeps it."""
    return [2 if k in low else 1 if all(w in low for w in ws) else 0
            for k, ws in zip(lows, words)]


def _sections(roots: list[Path], words: list[str]) -> list[str]:
    """The search index's best places that are shared files, each shown as the
    section under its heading — read from the file, never from the index."""
    if not config.SEARCH_INDEX:
        return []
    places = searchindex.places(words)
    fixed = (_valid_roots(roots), _excluded())
    anchors = list(dict.fromkeys(Path(rr.anchor) for rr in fixed[0]))
    out, shown = [], []
    for path, heads in places:
        rp = next((r for a in anchors if (r := inside(a / path, roots, fixed))), None)
        text = _text(rp) if rp is not None else None
        part = searchindex.section(text, heads) if text else None
        if not part:
            continue
        body = part[:MAX_SECTION_CHARS]
        if any(p == rp and body in s for p, s in shown):
            continue                        # already on screen inside a bigger one
        shown.append((rp, body))
        cut = "" if len(part) <= MAX_SECTION_CHARS else "\n… (section continues)"
        out.append(f"### {' > '.join([_label(rp, roots), *heads])}\n{body}{cut}")
        if len(out) >= MAX_SECTIONS:
            break
    log.info("allowread: index ranked %d places, %d shown", len(places), len(out))
    return out


def search(roots: list[Path], keywords: list) -> str:
    """The sections a search index ranks first, when one is configured, then
    the matching lines."""
    kws = [str(k).strip()[:60] for k in keywords[:MAX_KEYWORDS] if str(k).strip()]
    if not kws:
        return ""
    blocks = _sections(roots, [w for k in kws for w in k.split()])
    hits = _line_hits(roots, kws)
    if hits:
        blocks.append("\n".join(hits))
    return "\n\n".join(blocks)


def _line_hits(roots: list[Path], kws: list[str]) -> list[str]:
    """Matching lines, most relevant file first: the one whose name carries the
    most keywords, then the one matching the most different keywords, then the
    most lines. Walk order only breaks ties. Within a file, the lines matching
    the most keywords, most exactly, come first. Where the caps cut matching
    lines or files, a line says so: a model shown 8 of 26 rows otherwise counts
    the 8 and answers as if that were all."""
    lows = [k.lower().replace("=", " ") for k in kws]
    words = [k.split() for k in lows]
    squashed = [s for k in lows if (s := _squash(k))]
    any_word = re.compile("|".join(
        re.escape(w) for w in sorted({w for ws in words for w in ws}, key=len,
                                     reverse=True))).search
    ranked = []
    scanned = 0
    for rp in _walk(roots):
        remaining = MAX_SEARCH_BYTES - scanned
        if remaining <= 0:
            break
        got = _cached(rp)
        if got is None:
            continue
        text, low = got
        if len(text) > remaining:           # the last file the byte cap reaches
            text = text[:remaining]
            low = text.lower().replace("=", " ")
        scanned += len(text)
        if not any(all(w in low for w in ws) for ws in words):
            continue                        # most files: no line to look at
        # Lowering never adds or removes a line break, so the lines pair up.
        # A line without any keyword word cannot score: one regex call per
        # line skips it before the per-keyword checks.
        found = [(s, i, line) for i, (line, ll) in
                 enumerate(zip(text.splitlines(), low.splitlines()))
                 if any_word(ll) and any(s := _scores_low(ll, lows, words))]
        if found:
            named = sum(k in _squash(rp.name) for k in squashed)
            kinds = sum(any(s[j] for s, _, _ in found) for j in range(len(lows)))
            ranked.append((-named, -kinds, -len(found), len(ranked), rp, found))
    hits: list[str] = []
    shown = 0
    ranked.sort()
    for n, (*_, rp, found) in enumerate(ranked):
        best = sorted(found, key=lambda f: (-sum(f[0]), f[1]))
        take = best[:min(MAX_HITS_PER_FILE, MAX_SEARCH_HITS - shown)]
        label = _label(rp, roots)
        for _, i, line in take:
            hits.append(f"{label}:{i + 1}: {line.strip()[:MAX_HIT_CHARS]}")
        shown += len(take)
        if len(take) < len(found):
            hits.append(f"{label}: … {len(take)} of {len(found)} matching lines "
                        "shown, the rest cut — not a full count")
        if shown >= MAX_SEARCH_HITS:
            if n + 1 < len(ranked):
                hits.append(f"… {len(ranked) - n - 1} more matching files not shown "
                            "— not a full count")
            break
    return hits


def read(roots: list[Path], labels: list) -> str:
    blocks = []
    for label in labels[:MAX_READ_FILES]:
        rp = _from_label(label, roots)
        if rp is None:
            blocks.append(f"### {label}\n(not readable: outside the shared folders, "
                          "not a text file, or not found)")
            continue
        text = _text(rp)
        if text is None:
            blocks.append(f"### {label}\n(not readable: file changed, unavailable, "
                          "past the size limit or not parseable)")
            continue
        cut = "" if len(text) <= MAX_FILE_CHARS else "\n… (truncated)"
        blocks.append(f"### {_label(rp, roots)}\n{text[:MAX_FILE_CHARS]}{cut}")
    return "\n\n".join(blocks)


def _request(text: str) -> dict | None:
    """Turn 1's reply, when it is a file request rather than an answer."""
    s = (text or "").strip()
    if s.startswith("```"):                 # ```json … ``` around the object
        s = s.strip("`").partition("\n")[2].strip()
    if not s.startswith("{"):
        return None                         # prose → it is the answer
    try:
        obj = json.loads(s)
    except Exception:
        return None
    if not isinstance(obj, dict) or not ({"read", "search"} & obj.keys()):
        return None
    return {"read": [x for x in obj.get("read") or [] if isinstance(x, str)],
            "search": [x for x in obj.get("search") or [] if isinstance(x, str)]}


def run(mod, prompt: str, resume_id: str | None, roots: list[Path],
        job: dict | None = None, images: tuple = ()) -> dict:
    """A sealed turn that may read the shared folders through Loki.

    Turn 1 sees the file listing and either answers or asks; each later turn
    sees what Loki read and answers — or, once, asks again with other words the
    first results taught it. A failed turn is returned as is. ``images`` ride
    on turn 1 with the request; later turns resume that session."""
    files = listing(roots)
    note = config.t("allowread_note", listing=files or "(empty)")
    res = mod.run_sealed(note + prompt, resume_id, job=job, images=images)
    for round_no in range(1, MAX_REQUESTS + 1):
        if res.get("error"):
            return res
        req = _request(res.get("text", ""))
        if req is None:
            return res
        material = []
        if req["search"]:
            material.append("## search\n" + (search(roots, req["search"]) or "(no hits)"))
        if req["read"]:
            material.append("## files\n" + read(roots, req["read"]))
        body = "\n\n".join(material)[:MAX_TOTAL_CHARS] or "(nothing requested)"
        log.info("allowread: %d search terms, %d files, %d chars",
                 len(req["search"]), len(req["read"]), len(body))
        last = round_no == MAX_REQUESTS
        res = mod.run_sealed(config.t("allowread_result" if last else "allowread_more",
                                      material=body),
                             res.get("session_id"), job=job)
    return res
