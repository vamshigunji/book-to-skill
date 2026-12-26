#!/usr/bin/env python3
"""book_index.py - Local SQLite FTS5 primary-text index for Book-to-Skills.

Indexes the exact original text of every ingested book as paragraph/section
passages (~250-450 words) so multi-book merges and critic verification passes can
pull Author A's exact words next to Author B's exact words, instead of merging
summaries of summaries.

Database: <project>/registry/books.db (override with --db, placed before the subcommand)
    books         one row per indexed book (slug, title, author, counts, indexed_at)
    passages      exact passage text + provenance (book_slug, chapter_num, chapter_title, passage_idx)
    passages_fts  FTS5 full-text index over passage text (porter stemming), kept in sync by triggers

Subcommands:
    index      --slug S [--title T] [--author A] [--staging-dir DIR]
               [--target-words 350] [--min-words 250] [--max-words 450]
    query      [--q "search terms"] [--queries "synonym 1" "synonym 2" ...] [--books slug1,slug2]
               [--limit 8] [--json] [--mode any|all|auto|phrase]
               [--snippet-tokens 48] [--full]
    passage    --slug S --chapter N --passage I [--json]      fetch one exact passage
    list-books [--json]
    stats      [--json]
    remove     --slug S                                       drop one book from the index

Dependencies: Python 3.9+ standard library (sqlite3 built with FTS5).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

SCHEMA_VERSION = 1
GENERATOR = "book_index.py/1.0"


def _project_root() -> Path:
    """Project root that holds registry/. Works from scripts/ and from skill-bundle/scripts/."""
    env = os.environ.get("BOOK_TO_SKILLS_ROOT")
    if env:
        return Path(env).expanduser()
    here = Path(__file__).resolve().parent
    for cand in (here.parent, here.parent.parent, Path("/workspace/book-to-skills")):
        if (cand / "registry").is_dir():
            return cand
    return here.parent


PROJECT_ROOT = _project_root()
DEFAULT_DB = PROJECT_ROOT / "registry" / "books.db"
DEFAULT_STAGING = PROJECT_ROOT / "staging"


class IndexError_(Exception):
    pass


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def emit(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# database
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS books (
    book_slug      TEXT PRIMARY KEY,
    book_title     TEXT,
    author         TEXT,
    source_path    TEXT,
    staging_dir    TEXT,
    chapters_count INTEGER NOT NULL DEFAULT 0,
    passages_count INTEGER NOT NULL DEFAULT 0,
    words_count    INTEGER NOT NULL DEFAULT 0,
    indexed_at     TEXT,
    index_runs     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS passages (
    id            INTEGER PRIMARY KEY,
    book_slug     TEXT NOT NULL REFERENCES books(book_slug) ON DELETE CASCADE,
    book_title    TEXT,
    author        TEXT,
    chapter_num   INTEGER NOT NULL,
    chapter_title TEXT,
    chapter_file  TEXT,
    passage_idx   INTEGER NOT NULL,
    word_count    INTEGER NOT NULL,
    text          TEXT NOT NULL,
    UNIQUE (book_slug, chapter_num, passage_idx)
);
CREATE INDEX IF NOT EXISTS passages_book_idx ON passages(book_slug, chapter_num, passage_idx);
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
    text,
    chapter_title,
    content='passages',
    content_rowid='id',
    tokenize='porter unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS passages_ai AFTER INSERT ON passages BEGIN
    INSERT INTO passages_fts(rowid, text, chapter_title) VALUES (new.id, new.text, new.chapter_title);
END;
CREATE TRIGGER IF NOT EXISTS passages_ad AFTER DELETE ON passages BEGIN
    INSERT INTO passages_fts(passages_fts, rowid, text, chapter_title)
    VALUES ('delete', old.id, old.text, old.chapter_title);
END;
CREATE TRIGGER IF NOT EXISTS passages_au AFTER UPDATE ON passages BEGIN
    INSERT INTO passages_fts(passages_fts, rowid, text, chapter_title)
    VALUES ('delete', old.id, old.text, old.chapter_title);
    INSERT INTO passages_fts(rowid, text, chapter_title) VALUES (new.id, new.text, new.chapter_title);
END;
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = sqlite3.connect(str(db_path), timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
    except sqlite3.OperationalError as e:
        if "fts5" in str(e).lower() or "no such module" in str(e).lower():
            raise IndexError_(f"this Python's sqlite3 lacks FTS5 support: {e}")
        raise IndexError_(f"cannot open index database {db_path}: {e}")
    con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('generator', ?)", (GENERATOR,))
    con.commit()
    return con


# ---------------------------------------------------------------------------
# passage splitting
# ---------------------------------------------------------------------------

HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]*[A-Z0-9])")


def split_blocks(text: str) -> list[str]:
    """Split a chapter into paragraph blocks; headings start a new block and stay with it."""
    blocks: list[str] = []
    buf: list[str] = []

    def flush():
        if buf:
            b = "\n".join(buf).strip()
            if b:
                blocks.append(b)
            buf.clear()

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not line.strip():
            flush()
            continue
        if HEADING_RE.match(line):
            flush()
            buf.append(line.strip())
            continue
        buf.append(line.rstrip())
    flush()
    return blocks


def split_long_block(block: str, max_words: int) -> list[str]:
    """Split an oversized paragraph at sentence boundaries into pieces <= max_words."""
    if word_count(block) <= max_words:
        return [block]
    sentences = [s for s in SENTENCE_SPLIT_RE.split(block) if s.strip()]
    pieces: list[str] = []
    cur: list[str] = []
    cur_w = 0
    for s in sentences:
        w = word_count(s)
        if w > max_words:  # a single huge sentence: hard-split on words
            if cur:
                pieces.append(" ".join(cur))
                cur, cur_w = [], 0
            words = s.split()
            for i in range(0, len(words), max_words):
                pieces.append(" ".join(words[i:i + max_words]))
            continue
        if cur and cur_w + w > max_words:
            pieces.append(" ".join(cur))
            cur, cur_w = [], 0
        cur.append(s.strip())
        cur_w += w
    if cur:
        pieces.append(" ".join(cur))
    return pieces


def build_passages(text: str, target: int, min_words: int, max_words: int) -> list[str]:
    units: list[str] = []
    for b in split_blocks(text):
        units.extend(split_long_block(b, max_words))

    passages: list[str] = []
    cur: list[str] = []
    cur_w = 0
    for u in units:
        w = word_count(u)
        is_heading_start = bool(HEADING_RE.match(u))
        if cur:
            # close the passage before a new section heading once it is big enough,
            # or whenever adding this block would exceed max_words
            if (is_heading_start and cur_w >= min_words) or cur_w + w > max_words:
                passages.append("\n\n".join(cur))
                cur, cur_w = [], 0
        cur.append(u)
        cur_w += w
        if cur_w >= target and not is_heading_start:
            passages.append("\n\n".join(cur))
            cur, cur_w = [], 0
    if cur:
        tail = "\n\n".join(cur)
        # merge a short tail into the previous passage if it still fits
        if passages and cur_w < min_words and word_count(passages[-1]) + cur_w <= max_words:
            passages[-1] = passages[-1] + "\n\n" + tail
        else:
            passages.append(tail)
    return passages


# ---------------------------------------------------------------------------
# index
# ---------------------------------------------------------------------------


def check_slug(slug: str) -> str:
    if not slug or slug != Path(slug).name or slug in (".", ".."):
        raise IndexError_(f"invalid slug: {slug!r}")
    return slug


def cmd_index(args) -> int:
    slug = check_slug(args.slug)
    if not (0 < args.min_words <= args.target_words <= args.max_words):
        raise IndexError_("require 0 < --min-words <= --target-words <= --max-words")
    staging = Path(args.staging_dir).expanduser() if args.staging_dir else DEFAULT_STAGING
    book_dir = staging / slug
    manifest_path = book_dir / "manifest.json"
    if not manifest_path.is_file():
        raise IndexError_(f"no manifest for slug '{slug}': {manifest_path} (run scripts/ingest_book.py first)")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise IndexError_(f"invalid JSON in {manifest_path}: {e}")

    title = args.title or manifest.get("title") or slug
    author = args.author or manifest.get("author") or "Unknown"
    chapters = manifest.get("chapters") or []

    rows: list[tuple] = []
    chapters_indexed = 0
    missing: list[str] = []
    seen_files: set[Path] = set()
    for ch in chapters:
        rel = ch.get("file")
        if not rel:
            continue
        path = book_dir / rel
        seen_files.add(path.resolve())
        if not path.is_file():
            missing.append(rel)
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        passages = build_passages(text, args.target_words, args.min_words, args.max_words)
        if not passages:
            continue
        chapters_indexed += 1
        for i, p in enumerate(passages, start=1):
            rows.append((slug, title, author, int(ch.get("index") or chapters_indexed),
                         ch.get("title"), rel, i, word_count(p), p))

    # chapter files on disk that the manifest does not list
    chap_dir = book_dir / "chapters"
    unlisted = []
    if chap_dir.is_dir():
        unlisted = sorted(str(p.relative_to(book_dir)) for p in chap_dir.glob("*.md")
                          if p.resolve() not in seen_files)
    if not rows:
        raise IndexError_(f"no chapter text found for '{slug}' in {book_dir}")

    db_path = Path(args.db).expanduser()
    con = connect(db_path)
    try:
        with con:  # one transaction: replace only this book's rows
            prev = con.execute("SELECT index_runs FROM books WHERE book_slug = ?", (slug,)).fetchone()
            before = con.execute("SELECT COUNT(*) FROM passages WHERE book_slug = ?", (slug,)).fetchone()[0]
            con.execute("DELETE FROM passages WHERE book_slug = ?", (slug,))
            runs = (prev["index_runs"] if prev else 0) + 1
            words = sum(r[7] for r in rows)
            con.execute(
                """INSERT INTO books(book_slug, book_title, author, source_path, staging_dir,
                                     chapters_count, passages_count, words_count, indexed_at, index_runs)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(book_slug) DO UPDATE SET
                     book_title=excluded.book_title, author=excluded.author,
                     source_path=excluded.source_path, staging_dir=excluded.staging_dir,
                     chapters_count=excluded.chapters_count, passages_count=excluded.passages_count,
                     words_count=excluded.words_count, indexed_at=excluded.indexed_at,
                     index_runs=excluded.index_runs""",
                (slug, title, author, (manifest.get("source") or {}).get("input_path"), str(book_dir),
                 chapters_indexed, len(rows), words, now_iso(), runs),
            )
            con.executemany(
                """INSERT INTO passages(book_slug, book_title, author, chapter_num, chapter_title,
                                        chapter_file, passage_idx, word_count, text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
        fts_ok = check_fts_integrity(con)
    finally:
        con.close()

    sizes = [r[7] for r in rows]
    result = {
        "db": str(db_path),
        "book_slug": slug,
        "book_title": title,
        "author": author,
        "reindexed": bool(prev),
        "index_runs": runs,
        "passages_replaced": before,
        "chapters_indexed": chapters_indexed,
        "passages_indexed": len(rows),
        "words_indexed": sum(sizes),
        "passage_words": {"min": min(sizes), "max": max(sizes),
                          "avg": round(sum(sizes) / len(sizes), 1)},
        "missing_chapter_files": missing,
        "unlisted_chapter_files": unlisted,
        "fts_integrity_ok": fts_ok,
    }
    if args.json:
        emit(result)
    else:
        verb = "Re-indexed" if prev else "Indexed"
        print(f"{verb} '{title}' by {author} ({slug}) into {db_path}")
        if prev:
            print(f"  replaced:  {before} previous passage(s) (run #{runs})")
        print(f"  chapters:  {chapters_indexed}")
        print(f"  passages:  {len(rows)} (words per passage: min {min(sizes)}, "
              f"avg {result['passage_words']['avg']}, max {max(sizes)})")
        print(f"  words:     {result['words_indexed']:,}")
        for m in missing:
            print(f"  warning: chapter file missing: {m}", file=sys.stderr)
        for u in unlisted:
            print(f"  warning: chapter file not listed in manifest (not indexed): {u}", file=sys.stderr)
    return 0


def check_fts_integrity(con: sqlite3.Connection) -> bool:
    try:
        con.execute("INSERT INTO passages_fts(passages_fts, rank) VALUES ('integrity-check', 1)")
        return True
    except sqlite3.DatabaseError:
        try:
            con.execute("INSERT INTO passages_fts(passages_fts) VALUES ('rebuild')")
            con.commit()
            con.execute("INSERT INTO passages_fts(passages_fts, rank) VALUES ('integrity-check', 1)")
            return True
        except sqlite3.DatabaseError:
            return False


# ---------------------------------------------------------------------------
# query
# ---------------------------------------------------------------------------

TOKEN_RE = re.compile(r'"[^"]*"|\S+')


def fts_terms(q: str) -> list[str]:
    terms = []
    for t in TOKEN_RE.findall(q):
        if t.startswith('"') and t.endswith('"') and len(t) >= 2:
            inner = t[1:-1].replace('"', '""').strip()
            if inner:
                terms.append(f'"{inner}"')
            continue
        cleaned = re.sub(r'[^\w\-]', ' ', t, flags=re.UNICODE).strip(" -")
        for part in cleaned.split():
            if part.upper() in ("AND", "OR", "NOT", "NEAR"):
                continue
            terms.append('"' + part.replace('"', '""') + '"')
    return terms


def build_match(q: str, mode: str) -> list[tuple[str, str]]:
    """Return candidate FTS MATCH expressions, most precise first."""
    raw = q.strip()
    terms = fts_terms(raw)
    if not terms:
        raise IndexError_("empty query")
    if mode == "phrase":
        return [("phrase", '"' + " ".join(t.strip('"') for t in terms).replace('""', '"') + '"')]
    if mode == "all":
        return [("all", " AND ".join(terms))]
    if mode == "any":
        return [("any", " OR ".join(terms))]
    # auto: honour explicit FTS syntax if the user wrote it and it parses; else all-terms, then any-term
    out = []
    if re.search(r'\b(AND|OR|NOT|NEAR)\b|["*:()]', raw):
        out.append(("raw", raw))
    if len(terms) > 1:
        out.append(("all", " AND ".join(terms)))
    out.append(("any", " OR ".join(terms)))
    return out


def run_search(con, match: str, books: list[str], limit: int, snippet_tokens: int):
    sql = """
        SELECT p.id, p.book_slug, p.book_title, p.author, p.chapter_num, p.chapter_title,
               p.chapter_file, p.passage_idx, p.word_count, p.text,
               bm25(passages_fts, 1.0, 0.5) AS rank,
               snippet(passages_fts, 0, '[', ']', ' … ', ?) AS snippet
        FROM passages_fts
        JOIN passages p ON p.id = passages_fts.rowid
        WHERE passages_fts MATCH ?
    """
    params: list = [snippet_tokens, match]
    if books:
        sql += f" AND p.book_slug IN ({','.join('?' for _ in books)})"
        params.extend(books)
    sql += " ORDER BY rank, p.book_slug, p.chapter_num, p.passage_idx LIMIT ?"
    params.append(limit)
    return con.execute(sql, params).fetchall()


def _passage_key(row) -> tuple:
    return (row["book_slug"], row["id"])


def cmd_query(args) -> int:
    if args.limit < 1:
        raise IndexError_("--limit must be at least 1")
    queries: list[str] = []
    if getattr(args, "q", None):
        queries.append(args.q)
    for q in getattr(args, "queries", None) or []:
        for part in str(q).split(","):
            part = part.strip()
            if part and part not in queries:
                queries.append(part)
    if not queries:
        raise IndexError_("provide --q \"<terms>\" or --queries \"<term>\" [\"<synonym>\" ...]")
    db_path = Path(args.db).expanduser()
    if not db_path.is_file():
        raise IndexError_(f"index database not found: {db_path} (run: book_index.py index --slug <slug>)")
    books = [b.strip() for b in (args.books or "").split(",") if b.strip()]
    con = connect(db_path)
    try:
        known = {r[0] for r in con.execute("SELECT book_slug FROM books")}
        unknown = [b for b in books if b not in known]
        # Run every query (the primary --q plus any --queries synonyms), then
        # deduplicate passages by (book_slug, passage id), keeping the best
        # (lowest) BM25 score seen for that passage across the queries.
        merged: dict = {}
        used_matches = []
        errors = []
        any_ok = False
        fetch = max(args.limit * 4, args.limit)
        for q in queries:
            candidates = build_match(q, args.mode)
            rows = []
            used = None
            for label, match in candidates:
                try:
                    rows = run_search(con, match, books, fetch, args.snippet_tokens)
                except sqlite3.OperationalError as e:
                    errors.append(f"{q} [{label}]: {e}")
                    continue
                used = {"query": q, "mode": label, "match": match}
                if rows:
                    break
            if used is None:
                continue
            any_ok = True
            used_matches.append(used)
            for r in rows:
                key = _passage_key(r)
                prev = merged.get(key)
                if prev is None or r["rank"] < prev["rank"]:
                    merged[key] = {"row": r, "rank": r["rank"], "matched_queries": [q]}
                elif q not in prev["matched_queries"]:
                    prev["matched_queries"].append(q)
                elif prev is not None and q not in merged[key]["matched_queries"]:
                    merged[key]["matched_queries"].append(q)
        if not any_ok:
            raise IndexError_("query failed: " + "; ".join(errors))

        ordered = sorted(
            merged.values(),
            key=lambda item: (item["rank"], item["row"]["book_slug"], item["row"]["chapter_num"], item["row"]["passage_idx"]),
        )[: args.limit]
        used = used_matches[0] if len(used_matches) == 1 else {
            "mode": args.mode,
            "matches": used_matches,
        }

        results = []
        for n, item_m in enumerate(ordered, start=1):
            r = item_m["row"]
            item = {
                "rank": n,
                "bm25": round(r["rank"], 4),
                "book_slug": r["book_slug"],
                "book_id": r["book_slug"],
                "passage_id": r["id"],
                "book_title": r["book_title"],
                "author": r["author"],
                "chapter_num": r["chapter_num"],
                "chapter_title": r["chapter_title"],
                "chapter_file": r["chapter_file"],
                "passage_idx": r["passage_idx"],
                "word_count": r["word_count"],
                "snippet": r["snippet"],
                "text": r["text"],
                "matched_queries": item_m["matched_queries"],
            }
            results.append(item)
        by_book: dict = {}
        for it in results:
            by_book.setdefault(it["book_slug"], []).append(it)
        out = {
            "query": queries[0] if len(queries) == 1 else queries,
            "queries": queries,
            "match": used,
            "books_filter": books,
            "unknown_books": unknown,
            "result_count": len(results),
            "books_in_results": sorted(by_book),
            "results": results,
            "by_book": by_book,
        }
    finally:
        con.close()

    if args.json:
        emit(out)
        return 0
    scope = ", ".join(books) if books else "all indexed books"
    label = " | ".join(queries)
    mode_label = used.get("mode")
    match_label = used.get("match") or "; ".join(f'{m["query"]}: {m["match"]}' for m in used.get("matches", []))
    print(f'Query: "{label}"  [{mode_label}: {match_label}]  scope: {scope}')
    if unknown:
        print(f"  warning: not indexed: {', '.join(unknown)}")
    if not results:
        print("  no matching passages")
        return 0
    print(f"  {len(results)} passage(s) from {len(by_book)} book(s), BM25 best first (lower bm25 = better)")
    for slug, items in by_book.items():
        head = items[0]
        print(f"\n=== {head['book_title']} by {head['author']} ({slug}) — {len(items)} passage(s) ===")
        for it in items:
            print(f"\n--- #{it['rank']}  bm25 {it['bm25']}  |  chapter {it['chapter_num']}: "
                  f"{it['chapter_title']}  |  passage {it['passage_idx']}  |  {it['word_count']} words")
            print(it["text"] if args.full else it["snippet"])
    return 0


def cmd_passage(args) -> int:
    db_path = Path(args.db).expanduser()
    if not db_path.is_file():
        raise IndexError_(f"index database not found: {db_path}")
    con = connect(db_path)
    try:
        r = con.execute(
            """SELECT book_slug, book_title, author, chapter_num, chapter_title, chapter_file,
                      passage_idx, word_count, text
               FROM passages WHERE book_slug = ? AND chapter_num = ? AND passage_idx = ?""",
            (args.slug, args.chapter, args.passage),
        ).fetchone()
    finally:
        con.close()
    if r is None:
        raise IndexError_(f"no passage {args.passage} in chapter {args.chapter} of '{args.slug}'")
    d = dict(r)
    if args.json:
        emit(d)
    else:
        print(f"{d['book_title']} by {d['author']} ({d['book_slug']}) | chapter {d['chapter_num']}: "
              f"{d['chapter_title']} | passage {d['passage_idx']} | {d['word_count']} words\n")
        print(d["text"])
    return 0


# ---------------------------------------------------------------------------
# list-books / stats / remove
# ---------------------------------------------------------------------------


def books_rows(con) -> list[dict]:
    return [dict(r) for r in con.execute(
        """SELECT book_slug, book_title, author, chapters_count, passages_count, words_count,
                  indexed_at, index_runs
           FROM books ORDER BY book_slug""")]


def cmd_list_books(args) -> int:
    db_path = Path(args.db).expanduser()
    if not db_path.is_file():
        if args.json:
            emit({"db": str(db_path), "books": [], "note": "index database does not exist yet"})
        else:
            print(f"No index database yet at {db_path}")
        return 0
    con = connect(db_path)
    try:
        rows = books_rows(con)
    finally:
        con.close()
    if args.json:
        emit({"db": str(db_path), "book_count": len(rows), "books": rows})
        return 0
    print(f"Indexed books in {db_path}: {len(rows)}")
    if rows:
        print(f"  {'slug':<32} {'chapters':>8} {'passages':>8} {'words':>9}  title / author")
        for b in rows:
            print(f"  {b['book_slug']:<32} {b['chapters_count']:>8} {b['passages_count']:>8} "
                  f"{b['words_count']:>9,}  {b['book_title']} / {b['author']}")
    return 0


def cmd_stats(args) -> int:
    db_path = Path(args.db).expanduser()
    if not db_path.is_file():
        out = {"db": str(db_path), "exists": False, "books": 0, "chapters": 0, "passages": 0, "words": 0}
    else:
        con = connect(db_path)
        try:
            b = con.execute("SELECT COUNT(*), COALESCE(SUM(chapters_count),0) FROM books").fetchone()
            p = con.execute("SELECT COUNT(*), COALESCE(SUM(word_count),0), MIN(word_count), MAX(word_count), "
                            "AVG(word_count) FROM passages").fetchone()
            fts = con.execute("SELECT COUNT(*) FROM passages_fts").fetchone()[0]
            out = {
                "db": str(db_path),
                "exists": True,
                "db_size_bytes": db_path.stat().st_size,
                "books": b[0],
                "chapters": b[1],
                "passages": p[0],
                "fts_rows": fts,
                "words": p[1],
                "passage_words": {"min": p[2], "max": p[3], "avg": round(p[4], 1) if p[4] is not None else None},
                "per_book": books_rows(con),
            }
        finally:
            con.close()
    if args.json:
        emit(out)
        return 0
    print(f"Index: {db_path}" + ("" if out["exists"] else " (not created yet)"))
    print(f"  books:    {out['books']}")
    print(f"  chapters: {out['chapters']}")
    print(f"  passages: {out['passages']}")
    print(f"  words:    {out['words']:,}")
    if out.get("passage_words", {}).get("avg") is not None:
        pw = out["passage_words"]
        print(f"  passage words: min {pw['min']}, avg {pw['avg']}, max {pw['max']}")
    return 0


def cmd_remove(args) -> int:
    slug = check_slug(args.slug)
    db_path = Path(args.db).expanduser()
    if not db_path.is_file():
        raise IndexError_(f"index database not found: {db_path}")
    con = connect(db_path)
    try:
        with con:
            n = con.execute("SELECT COUNT(*) FROM passages WHERE book_slug = ?", (slug,)).fetchone()[0]
            con.execute("DELETE FROM passages WHERE book_slug = ?", (slug,))
            b = con.execute("DELETE FROM books WHERE book_slug = ?", (slug,)).rowcount
    finally:
        con.close()
    if not b:
        raise IndexError_(f"book '{slug}' is not indexed")
    emit({"db": str(db_path), "removed": slug, "passages_removed": n})
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="book_index.py",
                                 description="Local SQLite FTS5 primary-text index of processed books.")
    ap.add_argument("--db", default=str(DEFAULT_DB), help=f"SQLite database (default: {DEFAULT_DB})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("index", help="index (or re-index) one ingested book from staging/<slug>/")
    p.add_argument("--slug", required=True)
    p.add_argument("--title")
    p.add_argument("--author")
    p.add_argument("--staging-dir", help=f"staging root (default: {DEFAULT_STAGING})")
    p.add_argument("--target-words", type=int, default=350)
    p.add_argument("--min-words", type=int, default=250)
    p.add_argument("--max-words", type=int, default=450)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("query", help="BM25-ranked search returning exact primary-text passages")
    p.add_argument("--q", help="search terms")
    p.add_argument("--queries", nargs="+", metavar="QUERY",
                   help="one or more synonym/concept queries (LLM query expansion); "
                        "comma-separated values inside one argument are also split")
    p.add_argument("--books", help="comma-separated book slugs to restrict the search")
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--json", action="store_true")
    p.add_argument("--mode", choices=("auto", "any", "all", "phrase"), default="any",
                   help="FTS match mode (default: any = OR, so cross-book synonyms are not dropped; "
                        "use --mode all to require every term)")
    p.add_argument("--snippet-tokens", type=int, default=48)
    p.add_argument("--full", action="store_true", help="print full passage text instead of snippets")
    p.set_defaults(func=cmd_query)

    p = sub.add_parser("passage", help="fetch one exact passage by book, chapter, and passage index")
    p.add_argument("--slug", required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--passage", type=int, required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_passage)

    p = sub.add_parser("list-books", help="list indexed books with chapter and passage counts")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list_books)

    p = sub.add_parser("stats", help="index totals")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("remove", help="remove one book from the index")
    p.add_argument("--slug", required=True)
    p.set_defaults(func=cmd_remove)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except IndexError_ as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except sqlite3.DatabaseError as e:
        print(f"error: database error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
