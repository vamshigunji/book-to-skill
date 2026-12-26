#!/usr/bin/env python3
"""registry_manager.py - query and update the Book-to-Skills registries.

Registries (under <project>/registry/):
    capability-index.json   canonical index of capabilities (one per skill / job-to-be-done)
    capability-index.md     human-readable table, regenerated on every write
    books-processed.json    log of processed books

Commands:
    search             --query "<text>" [--top 5] [--limit N] [--threshold F]
    upsert-capability  --id <id> --domain <domain> --job "<job>" --skill-id <slug>
                       --trigger "<trigger>" --book "<book-slug>" [--status active]
    record-book        --slug <slug> --title "<title>" --author "<author>" --input "<path>"
                       --chapters-total N --chapters-core N [--created a,b] [--updated c,d]
    stats
    render-md          (regenerate capability-index.md from the JSON)

Global option: --registry-dir <dir> (default: <project>/registry)

upsert-capability never drops earlier source_books: the new book is appended if missing.
record-book updates the existing entry for a slug (merging skill lists) instead of duplicating it.
All writes are atomic (temp file + rename).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import json
import os
import re
import sys
import tempfile
from pathlib import Path


def _project_root() -> Path:
    """Project root that holds registry/. Works from scripts/ and from skill-bundle/scripts/."""
    import os
    env = os.environ.get("BOOK_TO_SKILLS_ROOT")
    if env:
        return Path(env).expanduser()
    here = Path(__file__).resolve().parent
    for cand in (here.parent, here.parent.parent, Path("/workspace/book-to-skills")):
        if (cand / "registry").is_dir():
            return cand
    return here.parent


PROJECT_ROOT = _project_root()
DEFAULT_REGISTRY = PROJECT_ROOT / "registry"

STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at", "from",
    "is", "are", "be", "as", "that", "this", "it", "its", "into", "when", "how", "your", "you",
    "use", "using", "used", "do", "does", "can", "should", "skill", "skills", "about",
}


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def die(msg: str, code: int = 2) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return json.loads(json.dumps(default))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        die(f"{path} is not valid JSON: {exc}")
    if not isinstance(data, dict):
        die(f"{path} must contain a JSON object")
    return data


EMPTY_INDEX = {"version": 1, "updated_at": None, "domains": [], "capabilities": []}
EMPTY_BOOKS = {"version": 1, "books": []}


class Registry:
    def __init__(self, registry_dir: Path):
        self.dir = registry_dir
        self.index_path = registry_dir / "capability-index.json"
        self.md_path = registry_dir / "capability-index.md"
        self.books_path = registry_dir / "books-processed.json"

    def index(self) -> dict:
        idx = load_json(self.index_path, EMPTY_INDEX)
        idx.setdefault("version", 1)
        idx.setdefault("domains", [])
        idx.setdefault("capabilities", [])
        return idx

    def books(self) -> dict:
        b = load_json(self.books_path, EMPTY_BOOKS)
        b.setdefault("version", 1)
        b.setdefault("books", [])
        return b

    def save_index(self, idx: dict) -> None:
        idx["updated_at"] = now_iso()
        rebuild_domains(idx)
        atomic_write(self.index_path, json.dumps(idx, indent=2, ensure_ascii=False) + "\n")
        atomic_write(self.md_path, render_markdown(idx))


def rebuild_domains(idx: dict) -> None:
    """Keep domains[] in sync with capabilities (preserves extra fields on existing domains)."""
    existing = {}
    for d in idx.get("domains", []):
        if isinstance(d, dict) and d.get("id"):
            existing[d["id"]] = d
        elif isinstance(d, str):
            existing[slugify(d)] = {"id": slugify(d), "name": d}
    grouped: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for c in idx.get("capabilities", []):
        dom_name = c.get("domain") or "general"
        did = slugify(dom_name) or "general"
        grouped.setdefault(did, []).append(c.get("id"))
        names.setdefault(did, dom_name)
    domains = []
    for did in sorted(grouped):
        d = dict(existing.get(did, {}))
        d["id"] = did
        d.setdefault("name", names[did])
        d["capability_ids"] = sorted(grouped[did])
        d["capability_count"] = len(grouped[did])
        domains.append(d)
    idx["domains"] = domains


def _md_cell(v) -> str:
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v)
    return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ")


def render_markdown(idx: dict) -> str:
    caps = idx.get("capabilities", [])
    lines = [
        "# Capability Index",
        "",
        f"- **Version:** {idx.get('version', 1)}",
        f"- **Updated:** {idx.get('updated_at') or 'never'}",
        f"- **Domains:** {len(idx.get('domains', []))}",
        f"- **Capabilities:** {len(caps)}",
        "",
        "Canonical list of jobs-to-be-done. One capability = one skill. Search this index before",
        "creating a skill; if a similar job exists, merge into it instead of creating a duplicate.",
        "",
    ]
    if not caps:
        lines += ["_No capabilities registered yet._", ""]
        return "\n".join(lines)
    by_domain: dict[str, list[dict]] = {}
    for c in caps:
        by_domain.setdefault(c.get("domain") or "general", []).append(c)
    for dom in sorted(by_domain, key=str.lower):
        lines += [f"## {dom}", "",
                  "| ID | Job | Skill | Trigger | Source books | Status | Last updated |",
                  "|----|-----|-------|---------|--------------|--------|--------------|"]
        for c in sorted(by_domain[dom], key=lambda x: str(x.get("id"))):
            lines.append("| " + " | ".join(_md_cell(x) for x in (
                c.get("id"), c.get("job_title"), f"`{c.get('skill_id')}`" if c.get("skill_id") else "",
                c.get("trigger"), c.get("source_books", []), c.get("status"), c.get("last_updated"),
            )) + " |")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# fuzzy matching (shared with validate_skills.py)
# ---------------------------------------------------------------------------


def tokens(text: str) -> set[str]:
    out = set()
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if t in STOPWORDS or len(t) < 2:
            continue
        # crude stemming
        for suf in ("ing", "ies", "es", "s", "ed"):
            if len(t) > 4 and t.endswith(suf):
                t = t[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.add(t)
    return out


def similarity(query: str, fields: list[tuple[str, float]]) -> float:
    """Weighted blend of token overlap (query coverage) and sequence similarity. 0..1."""
    qt = tokens(query)
    if not qt:
        return 0.0
    best = 0.0
    total_w = sum(w for _, w in fields) or 1.0
    weighted = 0.0
    qn = " ".join(sorted(qt))
    for text, w in fields:
        ft = tokens(text)
        if not ft:
            continue
        inter = len(qt & ft)
        # Overlap coefficient: a short job title fully contained in a long
        # skill description still counts as a strong match.
        overlap = inter / min(len(qt), len(ft))
        jacc = inter / len(qt | ft)
        seq = difflib.SequenceMatcher(None, qn, " ".join(sorted(ft))).ratio()
        score = 0.65 * overlap + 0.2 * jacc + 0.15 * seq
        if inter == 0:
            score *= 0.5
        weighted += w * score
        best = max(best, score)
    return round(max(best * 0.7 + (weighted / total_w) * 0.3, 0.0), 4)


def search_capabilities(idx: dict, query: str, limit: int = 10, threshold: float = 0.2) -> list[dict]:
    results = []
    q_slug = slugify(query)
    for c in idx.get("capabilities", []):
        score = similarity(query, [
            (c.get("job_title", ""), 3.0),
            (c.get("trigger", ""), 2.0),
            (str(c.get("id", "")).replace("-", " "), 2.0),
            (str(c.get("skill_id", "")).replace("-", " "), 2.0),
            (c.get("domain", ""), 0.5),
            (" ".join(c.get("keywords", []) or []), 1.5),
        ])
        if q_slug and q_slug in {c.get("id"), c.get("skill_id")}:
            score = 1.0
        if score >= threshold:
            results.append({
                "score": score,
                "id": c.get("id"),
                "domain": c.get("domain"),
                "job_title": c.get("job_title"),
                "skill_id": c.get("skill_id"),
                "trigger": c.get("trigger"),
                "source_books": c.get("source_books", []),
                "status": c.get("status"),
            })
    results.sort(key=lambda r: (-r["score"], str(r["id"])))
    return results[:limit]


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


SEMANTIC_REVIEW_SCORE = 0.15
SEMANTIC_REVIEW_NOTE = (
    "Keyword scores only surface loose candidates. The agent, not the raw keyword "
    "score, decides whether two capabilities truly overlap. Review every candidate "
    "with needs_semantic_review=true (score >= 0.15) before labeling a capability net-new."
)


def cmd_search(reg: Registry, args) -> int:
    idx = reg.index()
    top = args.top if args.top is not None else args.limit
    matches = search_capabilities(idx, args.query, top, args.threshold)
    for m in matches:
        m["needs_semantic_review"] = bool(m["score"] >= SEMANTIC_REVIEW_SCORE)
    out = {
        "query": args.query,
        "capabilities_indexed": len(idx.get("capabilities", [])),
        "match_count": len(matches),
        "top": top,
        "likely_overlap": bool(matches and matches[0]["score"] >= args.overlap_score),
        "needs_semantic_review": any(m["needs_semantic_review"] for m in matches),
        "semantic_review_score": SEMANTIC_REVIEW_SCORE,
        "decision_note": SEMANTIC_REVIEW_NOTE,
        "matches": matches,
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_upsert(reg: Registry, args) -> int:
    idx = reg.index()
    cid = slugify(args.id)
    if not cid:
        die("--id must contain letters or digits")
    caps = idx["capabilities"]
    existing = next((c for c in caps if c.get("id") == cid), None)
    ts = now_iso()
    if existing is None:
        cap = {
            "id": cid,
            "domain": args.domain,
            "job_title": args.job,
            "skill_id": args.skill_id,
            "trigger": args.trigger,
            "source_books": [args.book] if args.book else [],
            "last_updated": ts,
            "status": args.status or "active",
        }
        caps.append(cap)
        action = "created"
    else:
        cap = existing
        # update descriptive fields, but never overwrite source_books
        cap["domain"] = args.domain or cap.get("domain")
        cap["job_title"] = args.job or cap.get("job_title")
        cap["skill_id"] = args.skill_id or cap.get("skill_id")
        cap["trigger"] = args.trigger or cap.get("trigger")
        books = list(cap.get("source_books") or [])
        if args.book and args.book not in books:
            books.append(args.book)
        cap["source_books"] = books
        if args.status:
            cap["status"] = args.status
        cap.setdefault("status", "active")
        cap["last_updated"] = ts
        action = "updated"
    reg.save_index(idx)
    print(json.dumps({"action": action, "capability": cap, "index": str(reg.index_path),
                      "markdown": str(reg.md_path)}, indent=2, ensure_ascii=False))
    return 0


def cmd_record_book(reg: Registry, args) -> int:
    books = reg.books()
    slug = slugify(args.slug)
    if not slug:
        die("--slug must contain letters or digits")
    created = split_list(args.created)
    updated = split_list(args.updated)
    entry = next((b for b in books["books"] if b.get("slug") == slug), None)
    ts = now_iso()
    if entry is None:
        entry = {
            "slug": slug,
            "title": args.title,
            "author": args.author or "Unknown",
            "input_path": args.input or "",
            "processed_at": ts,
            "chapters_total": args.chapters_total,
            "chapters_core": args.chapters_core,
            "skills_created": created,
            "skills_updated": updated,
        }
        books["books"].append(entry)
        action = "created"
    else:
        entry["title"] = args.title or entry.get("title")
        entry["author"] = args.author or entry.get("author")
        entry["input_path"] = args.input or entry.get("input_path", "")
        entry["processed_at"] = ts
        if args.chapters_total is not None:
            entry["chapters_total"] = args.chapters_total
        if args.chapters_core is not None:
            entry["chapters_core"] = args.chapters_core
        for key, vals in (("skills_created", created), ("skills_updated", updated)):
            merged = list(entry.get(key) or [])
            for v in vals:
                if v not in merged:
                    merged.append(v)
            entry[key] = merged
        action = "updated"
    atomic_write(reg.books_path, json.dumps(books, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"action": action, "book": entry, "books_logged": len(books["books"])},
                     indent=2, ensure_ascii=False))
    return 0


def cmd_stats(reg: Registry, args) -> int:
    idx = reg.index()
    books = reg.books()
    caps = idx.get("capabilities", [])
    skills = {c.get("skill_id") for c in caps if c.get("skill_id")}
    by_status: dict[str, int] = {}
    for c in caps:
        by_status[c.get("status") or "unknown"] = by_status.get(c.get("status") or "unknown", 0) + 1
    multi = [c.get("id") for c in caps if len(c.get("source_books") or []) > 1]
    out = {
        "books_processed": len(books.get("books", [])),
        "domains": len(idx.get("domains", [])),
        "capabilities": len(caps),
        "skills": len(skills),
        "capabilities_by_status": by_status,
        "capabilities_with_multiple_sources": len(multi),
        "skills_created_total": sum(len(b.get("skills_created") or []) for b in books.get("books", [])),
        "skills_updated_total": sum(len(b.get("skills_updated") or []) for b in books.get("books", [])),
        "index_updated_at": idx.get("updated_at"),
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print("Book-to-Skills registry stats")
        for k, v in out.items():
            if isinstance(v, dict):
                v = ", ".join(f"{a}={b}" for a, b in v.items()) or "-"
            print(f"  {k.replace('_', ' '):<38} {v if v is not None else '-'}")
    return 0


def cmd_render(reg: Registry, args) -> int:
    idx = reg.index()
    rebuild_domains(idx)
    atomic_write(reg.md_path, render_markdown(idx))
    print(f"wrote {reg.md_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="registry_manager.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--registry-dir", default=str(DEFAULT_REGISTRY),
                    help=f"Registry directory (default: {DEFAULT_REGISTRY})")
    sub = ap.add_subparsers(dest="command", required=True)

    s = sub.add_parser("search", help="Find existing capabilities similar to a query")
    s.add_argument("--query", "-q", required=True)
    s.add_argument("--top", type=int, default=None,
                   help="Number of loose candidates to return for semantic review (default 5)")
    s.add_argument("--limit", type=int, default=5,
                   help="Alias for --top (default 5)")
    s.add_argument("--threshold", type=float, default=0.0,
                   help="Minimum score to report (default 0.0 so the top loose candidates are not hidden)")
    s.add_argument("--overlap-score", type=float, default=0.5,
                   help="Score at/above which the top match is flagged as likely overlap (default 0.5)")
    s.set_defaults(func=cmd_search)

    u = sub.add_parser("upsert-capability", help="Create or update a capability (source_books are appended)")
    u.add_argument("--id", required=True)
    u.add_argument("--domain", required=True)
    u.add_argument("--job", required=True)
    u.add_argument("--skill-id", required=True)
    u.add_argument("--trigger", required=True)
    u.add_argument("--book", required=True, help="Book slug to add to source_books")
    u.add_argument("--status", choices=["active", "draft", "deprecated", "merged"])
    u.set_defaults(func=cmd_upsert)

    r = sub.add_parser("record-book", help="Log a processed book")
    r.add_argument("--slug", required=True)
    r.add_argument("--title", required=True)
    r.add_argument("--author", default="")
    r.add_argument("--input", default="")
    r.add_argument("--chapters-total", type=int, required=True)
    r.add_argument("--chapters-core", type=int, required=True)
    r.add_argument("--created", default="", help="Comma-separated skill ids created")
    r.add_argument("--updated", default="", help="Comma-separated skill ids updated")
    r.set_defaults(func=cmd_record_book)

    st = sub.add_parser("stats", help="Summary counts")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_stats)

    rm = sub.add_parser("render-md", help="Regenerate capability-index.md")
    rm.set_defaults(func=cmd_render)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    reg = Registry(Path(args.registry_dir).expanduser())
    reg.dir.mkdir(parents=True, exist_ok=True)
    return args.func(reg, args)


if __name__ == "__main__":
    sys.exit(main())
