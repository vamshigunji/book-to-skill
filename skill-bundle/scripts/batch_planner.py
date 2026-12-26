#!/usr/bin/env python3
"""batch_planner.py - Large-book Map-Reduce & Rolling State Ledger for Book-to-Skills.

Lets a 1,000-2,000+ page book be extracted across many fresh-context agent runs.
All progress lives on disk, so every worker reads only one small batch plus a
compact ledger digest, and an interrupted run resumes exactly where it stopped.

State files (under <staging>/<book-slug>/state/):
    batches.json       the batch plan (consecutive chapters grouped under --max-words)
    book-ledger.json   rolling ledger: phase, glossary, discovered capabilities, batch status
    reduce-plan.json   card fragments clustered by tentative capability / domain
    ledger.lock        advisory lock serialising ledger read-modify-write cycles

Phases:
    A  map         parallel fresh-context workers each take a batch, write procedural
                   cards to staging/<slug>/cards/, and report glossary + capabilities
    B  reduce      cluster card fragments across the whole book from the ledger and
                   card headers only (never raw book text)
    C  synthesize  one fresh worker per skill writes/merges SKILL.md
    done

Subcommands:
    plan           --slug S [--max-words 8000] [--force]
    next-batches   --slug S [--limit 4] [--claim] [--reclaim-stale] [--stale-minutes 60]
                   [--retry-failed] [--digest-tokens 1500]
    complete-batch --slug S --batch-id batch-01 [--cards a.md,b.md] [--glossary-file g.json]
                   [--capabilities-file c.json] [--notes "..."]
    fail-batch     --slug S --batch-id batch-01 [--notes "..."]      (optional helper)
    reduce-plan    --slug S [--force]
    status         --slug S [--json]
    set-phase      --slug S --phase reduce|synthesize|done           (optional helper)

Dependencies: Python 3.9+ standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

try:
    import fcntl  # POSIX advisory locks
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None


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
DEFAULT_STAGING = PROJECT_ROOT / "staging"
GENERATOR = "batch_planner.py/1.0"
PHASES = ("map", "reduce", "synthesize", "done")
BATCH_STATES = ("pending", "in_progress", "done", "failed")
SKIP_LABELS = {"skip", "skipped", "philosophy", "exclude", "excluded"}
DEFAULT_MAX_WORDS = 8000
DEFAULT_DIGEST_TOKENS = 1500
MAX_GLOSSARY_DEF_CHARS = 240
HEADER_SCAN_LINES = 80  # reduce-plan reads at most this many lines from the top of each card


class PlannerError(Exception):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def now() -> _dt.datetime:
    return _dt.datetime.now().astimezone()


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def parse_iso(value):
    if not value or not isinstance(value, str):
        return None
    try:
        dt = _dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def slugify(text, max_len: int = 80) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:max_len].strip("-")


def approx_tokens(obj) -> int:
    """Rough token estimate (~4 chars/token) for JSON payloads."""
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return (len(s) + 3) // 4


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PlannerError(f"file not found: {path}")
    except json.JSONDecodeError as e:
        raise PlannerError(f"invalid JSON in {path}: {e}")


def atomic_write_json(path: Path, data) -> None:
    """Write JSON to a temp file in the same directory, fsync, then os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def emit(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


class BookState:
    def __init__(self, staging_dir: Path, slug: str):
        self.slug = slug
        self.book_dir = staging_dir / slug
        self.state_dir = self.book_dir / "state"
        self.manifest = self.book_dir / "manifest.json"
        self.batches = self.state_dir / "batches.json"
        self.ledger = self.state_dir / "book-ledger.json"
        self.reduce_plan = self.state_dir / "reduce-plan.json"
        self.cards_dir = self.book_dir / "cards"
        self.lock_path = self.state_dir / "ledger.lock"

    def require_book(self) -> None:
        if not self.manifest.is_file():
            raise PlannerError(
                f"no manifest for slug '{self.slug}': {self.manifest} "
                "(run scripts/ingest_book.py first)"
            )

    def require_plan(self) -> None:
        if not self.ledger.is_file() or not self.batches.is_file():
            raise PlannerError(
                f"no batch plan for slug '{self.slug}' (run: batch_planner.py plan --slug {self.slug})"
            )

    @contextlib.contextmanager
    def locked(self):
        """Serialise ledger read-modify-write across parallel workers."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+")
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()


def check_slug(slug: str) -> str:
    if not slug or slug != Path(slug).name or slug in (".", ".."):
        raise PlannerError(f"invalid slug: {slug!r}")
    return slug


# ---------------------------------------------------------------------------
# triage filtering
# ---------------------------------------------------------------------------


def chapter_triage(ch: dict) -> str:
    """Return a normalised triage label for a manifest chapter."""
    status = str(ch.get("triage_status") or "pending").strip().lower()
    label = str(ch.get("triage_label") or "").strip().lower()
    if status in SKIP_LABELS:
        return status  # an explicit skip/philosophy status always wins
    if status in ("", "pending", "untriaged"):
        return "pending"  # not triaged yet: the chapter is always included
    if label and label != "pending":
        return label
    return status


def select_chapters(manifest: dict):
    chapters = manifest.get("chapters") or []
    labels = [chapter_triage(c) for c in chapters]
    triaged = any(l not in ("pending", "") for l in labels)
    included, skipped = [], []
    for ch, lab in zip(chapters, labels):
        if triaged and lab in SKIP_LABELS:
            skipped.append({"index": ch.get("index"), "title": ch.get("title"),
                            "file": ch.get("file"), "triage": lab})
        else:
            included.append(ch)
    return included, skipped, triaged


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def group_batches(chapters: list, max_words: int) -> list:
    batches: list = []
    cur: list = []
    cur_words = 0

    def flush():
        nonlocal cur, cur_words
        if cur:
            batches.append({"chapters": cur, "word_count": cur_words})
            cur, cur_words = [], 0

    for ch in chapters:
        wc = int(ch.get("word_count") or 0)
        if wc > max_words:
            flush()
            batches.append({"chapters": [ch], "word_count": wc})
            continue
        if cur and cur_words + wc > max_words:
            flush()
        cur.append(ch)
        cur_words += wc
    flush()

    out = []
    width = max(2, len(str(len(batches))))
    for n, b in enumerate(batches, start=1):
        chs = b["chapters"]
        oversized = len(chs) == 1 and b["word_count"] > max_words
        warnings = []
        if oversized:
            warnings.append(
                f"chapter {chs[0].get('index')} has {b['word_count']:,} words, above --max-words "
                f"{max_words:,}; kept as its own batch. Consider re-ingesting with a smaller "
                "--chunk-words or splitting the chapter file before mapping."
            )
        out.append({
            "batch_id": f"batch-{n:0{width}d}",
            "chapters": [
                {"index": c.get("index"), "title": c.get("title"), "file": c.get("file"),
                 "word_count": int(c.get("word_count") or 0), "triage": chapter_triage(c)}
                for c in chs
            ],
            "chapter_files": [c.get("file") for c in chs],
            "word_count": b["word_count"],
            "oversized": oversized,
            "warnings": warnings,
        })
    return out


def cmd_plan(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    if args.max_words < 500:
        raise PlannerError("--max-words must be at least 500")
    manifest = read_json(bs.manifest)
    included, skipped, triaged = select_chapters(manifest)
    if not included:
        raise PlannerError("no chapters left to plan after triage filtering")

    with bs.locked():
        if bs.ledger.is_file() and not args.force:
            old = read_json(bs.ledger)
            started = any(v.get("status") != "pending" for v in (old.get("batch_status") or {}).values())
            if started:
                raise PlannerError(
                    "a ledger with progress already exists; re-planning would discard it. "
                    "Use `status` / `next-batches` to resume, or pass --force to re-plan."
                )
        batches = group_batches(included, args.max_words)
        ts = now_iso()
        plan = {
            "schema": "book-to-skills/batches@1",
            "generator": GENERATOR,
            "book_slug": bs.slug,
            "title": manifest.get("title"),
            "created_at": ts,
            "max_words_per_batch": args.max_words,
            "triaged": triaged,
            "chapters_included": len(included),
            "chapters_skipped": skipped,
            "total_words": sum(b["word_count"] for b in batches),
            "total_batches": len(batches),
            "batches": batches,
        }
        ledger = {
            "schema": "book-to-skills/book-ledger@1",
            "generator": GENERATOR,
            "book_slug": bs.slug,
            "title": manifest.get("title"),
            "created_at": ts,
            "updated_at": ts,
            "total_words": plan["total_words"],
            "total_batches": len(batches),
            "max_words_per_batch": args.max_words,
            "phase": "map",
            "glossary": {},
            "discovered_capabilities": [],
            "batch_status": {
                b["batch_id"]: {
                    "status": "pending",
                    "chapters": [c["index"] for c in b["chapters"]],
                    "chapter_files": list(b["chapter_files"]),
                    "word_count": b["word_count"],
                    "oversized": b["oversized"],
                    "claimed_at": None,
                    "completed_at": None,
                    "cards_written": [],
                    "notes": None,
                    "attempts": 0,
                }
                for b in batches
            },
            "history": [{"at": ts, "event": "planned",
                         "detail": f"{len(batches)} batches, max {args.max_words} words"}],
        }
        atomic_write_json(bs.batches, plan)
        atomic_write_json(bs.ledger, ledger)

    result = {
        "book_slug": bs.slug,
        "triaged": triaged,
        "chapters_included": len(included),
        "chapters_skipped": len(skipped),
        "total_words": plan["total_words"],
        "total_batches": len(batches),
        "max_words_per_batch": args.max_words,
        "oversized_batches": [b["batch_id"] for b in batches if b["oversized"]],
        "batches": [{"batch_id": b["batch_id"], "chapters": [c["index"] for c in b["chapters"]],
                     "word_count": b["word_count"], "oversized": b["oversized"]} for b in batches],
        "batches_file": str(bs.batches),
        "ledger_file": str(bs.ledger),
    }
    if args.json:
        emit(result)
    else:
        print(f"Planned {len(batches)} batch(es) for '{bs.slug}' "
              f"({plan['total_words']:,} words, max {args.max_words:,}/batch)")
        print(f"  triage:   {'applied' if triaged else 'pending (all chapters included)'}; "
              f"included {len(included)}, skipped {len(skipped)}")
        for b in batches:
            idx = [c["index"] for c in b["chapters"]]
            flag = "  [OVERSIZED]" if b["oversized"] else ""
            contiguous = all(isinstance(a, int) and isinstance(b, int) and b == a + 1 for a, b in zip(idx, idx[1:]))
            span = f"{idx[0]}" if len(idx) == 1 else (f"{idx[0]}-{idx[-1]}" if contiguous else ",".join(map(str, idx)))
            print(f"  {b['batch_id']}: chapters {span} ({len(idx)}), {b['word_count']:,} words{flag}")
        for b in batches:
            for w in b["warnings"]:
                print(f"  warning: {b['batch_id']}: {w}", file=sys.stderr)
        print(f"  batches:  {bs.batches}")
        print(f"  ledger:   {bs.ledger}")
    return 0


# ---------------------------------------------------------------------------
# digest
# ---------------------------------------------------------------------------


def build_digest(ledger: dict, budget_tokens: int) -> dict:
    """Compact cross-chapter context for fresh workers, kept under budget_tokens."""
    glossary = ledger.get("glossary") or {}
    caps = ledger.get("discovered_capabilities") or []
    digest = {
        "phase": ledger.get("phase"),
        "glossary": dict(glossary),
        "capabilities": [
            {"id": c.get("id"), "job_title": c.get("job_title"),
             "tentative_domain": c.get("tentative_domain")}
            for c in caps
        ],
        "glossary_total": len(glossary),
        "capabilities_total": len(caps),
        "truncated": False,
        "glossary_included": 0,
        "capabilities_included": 0,
        "approx_tokens": 0,
    }

    def size():
        return approx_tokens(digest)

    def gsize():
        return approx_tokens(digest["glossary"]) if digest["glossary"] else 0

    def csize():
        return approx_tokens(digest["capabilities"]) if digest["capabilities"] else 0

    # 1) shorten long definitions
    if size() > budget_tokens:
        for k, v in list(digest["glossary"].items()):
            if isinstance(v, str) and len(v) > 120:
                digest["glossary"][k] = v[:117].rstrip() + "..."
                digest["truncated"] = True
    # 2) trim from the end of whichever part is larger, so glossary terms and
    #    capability ids/titles both survive (insertion order keeps the earliest terms)
    while size() > budget_tokens and (digest["glossary"] or digest["capabilities"]):
        if digest["glossary"] and (gsize() >= csize() or not digest["capabilities"]):
            digest["glossary"].pop(next(reversed(digest["glossary"])))
        else:
            digest["capabilities"].pop()
        digest["truncated"] = True
    # 3) last resort: ids only
    if size() > budget_tokens:
        digest["capabilities"] = [{"id": c.get("id")} for c in digest["capabilities"]]
        digest["truncated"] = True
    digest["glossary_included"] = len(digest["glossary"])
    digest["capabilities_included"] = len(digest["capabilities"])
    digest["approx_tokens"] = size()
    # adding the counters can nudge it over; shave and re-measure
    while digest["approx_tokens"] > budget_tokens and (digest["glossary"] or digest["capabilities"]):
        if digest["glossary"] and (gsize() >= csize() or not digest["capabilities"]):
            digest["glossary"].pop(next(reversed(digest["glossary"])))
        else:
            digest["capabilities"].pop()
        digest["truncated"] = True
        digest["glossary_included"] = len(digest["glossary"])
        digest["capabilities_included"] = len(digest["capabilities"])
        digest["approx_tokens"] = size()
    return digest


# ---------------------------------------------------------------------------
# next-batches
# ---------------------------------------------------------------------------


def is_stale(entry: dict, stale_minutes: float) -> bool:
    claimed = parse_iso(entry.get("claimed_at"))
    if claimed is None:
        return True
    return (now() - claimed).total_seconds() >= stale_minutes * 60


def count_states(status: dict) -> dict:
    counts = {s: 0 for s in BATCH_STATES}
    for e in status.values():
        st = e.get("status", "pending")
        counts[st] = counts.get(st, 0) + 1
    return counts


def cmd_next_batches(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    bs.require_plan()
    if args.limit < 1:
        raise PlannerError("--limit must be at least 1")

    with bs.locked():
        ledger = read_json(bs.ledger)
        plan = read_json(bs.batches)
        by_id = {b["batch_id"]: b for b in plan.get("batches", [])}
        status = ledger.get("batch_status") or {}
        order = [b["batch_id"] for b in plan.get("batches", [])]

        reclaimed: list = []
        candidates: list = []  # (batch_id, reason)
        for bid in order:
            if status.get(bid, {}).get("status", "pending") == "pending":
                candidates.append((bid, "pending"))
        if args.retry_failed:
            for bid in order:
                if status.get(bid, {}).get("status") == "failed":
                    candidates.append((bid, "failed"))
        if args.reclaim_stale:
            for bid in order:
                e = status.get(bid, {})
                if e.get("status") == "in_progress" and is_stale(e, args.stale_minutes):
                    candidates.append((bid, "stale"))
        chosen = candidates[: args.limit]

        if args.claim and chosen:
            ts = now_iso()
            for bid, reason in chosen:
                e = status[bid]
                e["status"] = "in_progress"
                e["claimed_at"] = ts
                e["attempts"] = int(e.get("attempts") or 0) + 1
                if reason == "stale":
                    reclaimed.append(bid)
            ledger["updated_at"] = ts
            ledger.setdefault("history", []).append(
                {"at": ts, "event": "claimed", "detail": ", ".join(b for b, _ in chosen)})
            atomic_write_json(bs.ledger, ledger)

        out_batches = []
        for bid, reason in chosen:
            b = by_id.get(bid, {})
            e = status.get(bid, {})
            out_batches.append({
                "batch_id": bid,
                "status": e.get("status"),
                "picked_as": reason,
                "word_count": b.get("word_count", e.get("word_count")),
                "oversized": b.get("oversized", False),
                "warnings": b.get("warnings", []),
                "chapters": [
                    {"index": c.get("index"), "title": c.get("title"), "file": c.get("file"),
                     "path": str(bs.book_dir / str(c.get("file"))), "word_count": c.get("word_count")}
                    for c in b.get("chapters", [])
                ],
                "chapter_files": [str(bs.book_dir / str(f)) for f in b.get("chapter_files", [])],
                "cards_dir": str(bs.cards_dir),
            })

        counts = count_states(status)
        result = {
            "book_slug": bs.slug,
            "phase": ledger.get("phase"),
            "claimed": bool(args.claim and chosen),
            "reclaimed_stale": reclaimed,
            "batches": out_batches,
            "remaining_pending": counts["pending"],
            "counts": counts,
            "ledger_digest": build_digest(ledger, args.digest_tokens),
        }
        if not chosen:
            if ledger.get("phase") != "map":
                result["message"] = f"map phase complete; ledger phase is '{ledger.get('phase')}'"
            elif counts["in_progress"]:
                result["message"] = ("no pending batches; some are in_progress "
                                     "(use --reclaim-stale if a worker died)")
            elif counts["failed"]:
                result["message"] = "no pending batches; failed batches remain (use --retry-failed)"
    emit(result)
    return 0


# ---------------------------------------------------------------------------
# merging glossary / capabilities
# ---------------------------------------------------------------------------


def merge_glossary(ledger: dict, new: dict) -> dict:
    glossary = ledger.setdefault("glossary", {})
    lower = {k.lower(): k for k in glossary}
    added, kept = [], []
    for term, definition in new.items():
        term = str(term).strip()
        if not term:
            continue
        if isinstance(definition, dict):
            definition = definition.get("definition") or definition.get("short_definition") or ""
        definition = re.sub(r"\s+", " ", str(definition or "")).strip()
        if len(definition) > MAX_GLOSSARY_DEF_CHARS:
            definition = definition[: MAX_GLOSSARY_DEF_CHARS - 3].rstrip() + "..."
        key = lower.get(term.lower())
        if key is None:
            glossary[term] = definition
            lower[term.lower()] = term
            added.append(term)
        elif not glossary.get(key) and definition:
            glossary[key] = definition
            added.append(key)
        else:
            kept.append(key)  # first definition wins, keeps terminology stable
    return {"added": added, "kept_existing": kept}


def _as_list(v) -> list:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


def _extend_unique(dst: list, items: list) -> None:
    for it in items:
        if it is None:
            continue
        if isinstance(it, str) and it.isdigit():
            it = int(it)
        if it not in dst:
            dst.append(it)


def normalize_card_name(name: str) -> str:
    name = str(name).strip()
    if not name:
        return name
    return name if "/" in name else f"cards/{Path(name).name}"


def merge_capabilities(ledger: dict, new: list) -> dict:
    caps = ledger.setdefault("discovered_capabilities", [])
    index = {str(c.get("id")): c for c in caps}
    created, merged = [], []
    for item in new:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            continue
        cid = item.get("id") or item.get("capability_id")
        job = item.get("job_title") or item.get("title") or item.get("job")
        dom = item.get("tentative_domain") or item.get("domain")
        if not cid and job:
            cid = f"{dom}-{job}" if dom else job
        if not cid:
            continue
        cid = slugify(cid)
        chapters = _as_list(item.get("chapters"))
        cards = [normalize_card_name(c) for c in _as_list(item.get("card_files") or item.get("cards")) if c]
        if cid in index:
            c = index[cid]
            _extend_unique(c.setdefault("chapters", []), chapters)
            _extend_unique(c.setdefault("card_files", []), cards)
            if not c.get("job_title") and job:
                c["job_title"] = job
            if not c.get("tentative_domain") and dom:
                c["tentative_domain"] = dom
            if cid not in merged:
                merged.append(cid)
        else:
            c = {
                "id": cid,
                "tentative_domain": dom or None,
                "job_title": job or cid.replace("-", " "),
                "chapters": [],
                "card_files": [],
            }
            _extend_unique(c["chapters"], chapters)
            _extend_unique(c["card_files"], cards)
            caps.append(c)
            index[cid] = c
            created.append(cid)
    return {"created": created, "merged": merged}


def load_glossary_file(path: str) -> dict:
    data = read_json(Path(path).expanduser())
    if isinstance(data, dict) and isinstance(data.get("glossary"), dict):
        data = data["glossary"]
    if isinstance(data, list):  # [{"term": ..., "definition": ...}]
        out = {}
        for d in data:
            if isinstance(d, dict) and d.get("term"):
                out[str(d["term"])] = d.get("definition") or d.get("short_definition") or ""
        data = out
    if not isinstance(data, dict):
        raise PlannerError(f"glossary file must be an object {{term: definition}}: {path}")
    return data


def load_capabilities_file(path: str) -> list:
    data = read_json(Path(path).expanduser())
    if isinstance(data, dict):
        for k in ("discovered_capabilities", "capabilities"):
            if isinstance(data.get(k), list):
                return data[k]
        if "id" in data or "capability_id" in data:
            return [data]
        raise PlannerError(f"capabilities file must be a list or have a 'capabilities' list: {path}")
    if not isinstance(data, list):
        raise PlannerError(f"capabilities file must be a JSON list: {path}")
    return data


def all_batches_done(status: dict) -> bool:
    return bool(status) and all(e.get("status") == "done" for e in status.values())


def resolve_batch_id(status: dict, bid: str) -> str:
    if bid in status:
        return bid
    if bid.isdigit():
        width = max(2, len(str(len(status))))
        cand = f"batch-{int(bid):0{width}d}"
        if cand in status:
            return cand
    raise PlannerError(f"unknown batch id '{bid}'. Known: {', '.join(status)}")


# ---------------------------------------------------------------------------
# complete-batch / fail-batch
# ---------------------------------------------------------------------------


def cmd_complete_batch(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    bs.require_plan()
    cards = [normalize_card_name(c) for c in (args.cards or "").split(",") if c.strip()]
    glossary = load_glossary_file(args.glossary_file) if args.glossary_file else {}
    caps_new = load_capabilities_file(args.capabilities_file) if args.capabilities_file else []

    with bs.locked():
        ledger = read_json(bs.ledger)
        status = ledger.setdefault("batch_status", {})
        bid = resolve_batch_id(status, args.batch_id)
        entry = status[bid]
        prev = entry.get("status")
        if not cards and bs.cards_dir.is_dir():
            cards = sorted(f"cards/{p.name}" for p in bs.cards_dir.glob(f"{bid}-*.md"))
        ts = now_iso()
        entry["status"] = "done"
        entry["completed_at"] = ts
        _extend_unique(entry.setdefault("cards_written", []), cards)
        if args.notes is not None:
            entry["notes"] = args.notes[:500]
        g = merge_glossary(ledger, glossary)
        c = merge_capabilities(ledger, caps_new)
        phase_before = ledger.get("phase")
        if ledger.get("phase") == "map" and all_batches_done(status):
            ledger["phase"] = "reduce"
        ledger["updated_at"] = ts
        ledger.setdefault("history", []).append(
            {"at": ts, "event": "completed", "detail": f"{bid} (was {prev}); cards={len(cards)}"})
        atomic_write_json(bs.ledger, ledger)
        counts = count_states(status)
        phase_after = ledger.get("phase")
        cards_written = list(entry.get("cards_written", []))

    missing = [x for x in cards if not (bs.book_dir / x).is_file()]
    result = {
        "book_slug": bs.slug,
        "batch_id": bid,
        "previous_status": prev,
        "status": "done",
        "cards_written": cards_written,
        "cards_missing_on_disk": missing,
        "glossary": g,
        "glossary_size": len(ledger.get("glossary") or {}),
        "capabilities": c,
        "capabilities_total": len(ledger.get("discovered_capabilities") or []),
        "counts": counts,
        "phase": phase_after,
        "phase_changed": phase_before != phase_after,
    }
    if prev == "done":
        result["warning"] = "batch was already done; results merged again (duplicates are ignored)"
    if prev == "pending":
        result["notice"] = "batch was completed without being claimed first"
    emit(result)
    return 0


def cmd_fail_batch(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    bs.require_plan()
    with bs.locked():
        ledger = read_json(bs.ledger)
        status = ledger.get("batch_status") or {}
        bid = resolve_batch_id(status, args.batch_id)
        e = status[bid]
        if e.get("status") == "done":
            raise PlannerError(f"{bid} is already done; refusing to mark it failed")
        e["status"] = "failed"
        if args.notes is not None:
            e["notes"] = args.notes[:500]
        ts = now_iso()
        ledger["updated_at"] = ts
        ledger.setdefault("history", []).append({"at": ts, "event": "failed", "detail": bid})
        atomic_write_json(bs.ledger, ledger)
    emit({"book_slug": bs.slug, "batch_id": bid, "status": "failed",
          "hint": "retry with: next-batches --retry-failed --claim"})
    return 0


# ---------------------------------------------------------------------------
# reduce-plan (card headers only)
# ---------------------------------------------------------------------------

FM_RE = re.compile(r"^---\s*$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
TABLE_ROW_RE = re.compile(r"^\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*$")
KV_RE = re.compile(r"^\s*(?:[-*]\s*)?\**([A-Za-z][A-Za-z _/()-]{0,40}?)\**\s*:\s*(.+?)\s*$")

FIELD_ALIASES = {
    "capability id": "capability_id", "capability": "capability_id", "id": "capability_id",
    "domain": "domain", "tentative domain": "tentative_domain",
    "job title": "job_title", "job": "job_title", "title": "title",
    "proposed skill id": "skill_id", "skill id": "skill_id",
    "chapters": "chapters", "chapter": "chapters", "chapter(s)": "chapters",
    "source chapters": "chapters",
    "batch": "batch", "batch id": "batch",
}


def _alias(key: str):
    k = key.strip().strip("*").strip().lower().replace("_", " ").replace("-", " ")
    k = re.sub(r"\s+", " ", k)
    return FIELD_ALIASES.get(k)


def _clean_val(v: str) -> str:
    v = v.strip().strip("`").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v.strip()


def scan_card_header(path: Path) -> dict:
    """Read only the top of a card and pull frontmatter, headings and metadata fields."""
    lines: list = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if i >= HEADER_SCAN_LINES:
                break
            lines.append(line.rstrip("\n"))
    info: dict = {"headings": []}
    body_start = 0
    if lines and FM_RE.match(lines[0]):
        for j in range(1, len(lines)):
            if FM_RE.match(lines[j]):
                body_start = j + 1
                break
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_ ()/-]*?)\s*:\s*(.*)$", lines[j])
            if m:
                key = _alias(m.group(1))
                val = _clean_val(m.group(2))
                if key and val and key not in info:
                    info[key] = val
        info["has_frontmatter"] = True
    for line in lines[body_start:]:
        h = HEADING_RE.match(line)
        if h:
            text = h.group(2).strip()
            info["headings"].append(text)
            m = re.match(r"(?i)^procedural card\s*[:\-]\s*(.+)$", text)
            if m and "job_title" not in info:
                info["job_title"] = _clean_val(m.group(1))
            continue
        t = TABLE_ROW_RE.match(line)
        if t:
            key = _alias(t.group(1))
            val = _clean_val(t.group(2))
            if key and val and not val.startswith("<") and key not in info:
                info[key] = val
            continue
        kv = KV_RE.match(line)
        if kv:
            key = _alias(kv.group(1))
            val = _clean_val(kv.group(2))
            if key and val and not val.startswith("<") and key not in info:
                info[key] = val
    if "domain" not in info and "tentative_domain" in info:
        info["domain"] = info["tentative_domain"]
    return info


def parse_chapters(value) -> list:
    if value is None:
        return []
    vals = value if isinstance(value, list) else re.findall(r"\d+", str(value))
    out: list = []
    for v in vals:
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n not in out:
            out.append(n)
    return out


def cmd_reduce_plan(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    bs.require_plan()
    with bs.locked():
        ledger = read_json(bs.ledger)
        status = ledger.get("batch_status") or {}
        counts = count_states(status)
        map_complete = all_batches_done(status)
        if not map_complete and not args.force:
            raise PlannerError(
                f"map phase not complete ({counts['done']}/{len(status)} batches done); "
                "finish all batches or pass --force for a partial reduce plan"
            )

        chapter_batch = {}
        for bid, e in status.items():
            for ch in e.get("chapters") or []:
                chapter_batch[ch] = bid

        ledger_caps = {c["id"]: c for c in ledger.get("discovered_capabilities") or [] if c.get("id")}
        card_to_caps: dict = {}
        for cid, c in ledger_caps.items():
            for cf in c.get("card_files") or []:
                card_to_caps.setdefault(Path(cf).name, []).append(cid)

        groups: dict = {}
        unassigned: list = []
        card_files = sorted(bs.cards_dir.glob("*.md")) if bs.cards_dir.is_dir() else []
        scanned = 0

        def group_for(cid: str, domain, job) -> dict:
            g = groups.get(cid)
            if g is None:
                g = groups[cid] = {
                    "capability_id": cid,
                    "tentative_domain": domain or None,
                    "job_title": job or None,
                    "proposed_skill_id": None,
                    "chapters": [],
                    "batches": [],
                    "card_files": [],
                    "sources": [],
                }
            if not g["tentative_domain"] and domain:
                g["tentative_domain"] = domain
            if not g["job_title"] and job:
                g["job_title"] = job
            return g

        for cid, c in ledger_caps.items():
            g = group_for(cid, c.get("tentative_domain"), c.get("job_title"))
            _extend_unique(g["chapters"], c.get("chapters") or [])
            g["sources"].append("ledger")

        for p in card_files:
            scanned += 1
            rel = f"cards/{p.name}"
            hdr = scan_card_header(p)
            raw_cid = hdr.get("capability_id")
            cid = slugify(raw_cid) if raw_cid and not raw_cid.startswith("<") else None
            linked = card_to_caps.get(p.name, [])
            if not cid and linked:
                cid = linked[0]
            domain = hdr.get("domain")
            job = hdr.get("job_title") or hdr.get("title")
            if job and job.startswith("<"):
                job = None
            if not cid and job:
                cid = slugify(f"{domain}-{job}" if domain and not domain.startswith("<") else job)
            if not cid:
                unassigned.append({"card_file": rel, "headings": hdr["headings"][:3],
                                   "reason": "no capability id, ledger link, or job title in header"})
                continue
            g = group_for(cid, None if (domain or "").startswith("<") else domain, job)
            skill = hdr.get("skill_id")
            if skill and not skill.startswith("<") and not g["proposed_skill_id"]:
                g["proposed_skill_id"] = slugify(skill)
            if rel not in g["card_files"]:
                g["card_files"].append(rel)
            # chapters come only from the card header; a batch filename prefix tells us the
            # batch (recorded below) but not which chapter inside it the card came from
            _extend_unique(g["chapters"], parse_chapters(hdr.get("chapters")))
            if "card-header" not in g["sources"]:
                g["sources"].append("card-header")
            for other in linked:
                if other != cid and other in groups and rel not in groups[other]["card_files"]:
                    groups[other]["card_files"].append(rel)

        # ledger-listed card files: attach them, and flag any that are missing on disk
        for cid, c in ledger_caps.items():
            g = groups[cid]
            for cf in c.get("card_files") or []:
                cf = normalize_card_name(cf)
                if (bs.book_dir / cf).is_file() and cf not in g["card_files"]:
                    g["card_files"].append(cf)
        missing_cards = sorted({normalize_card_name(cf) for c in ledger_caps.values()
                                for cf in (c.get("card_files") or [])
                                if not (bs.book_dir / normalize_card_name(cf)).is_file()})

        domains: dict = {}
        for cid in sorted(groups):
            g = groups[cid]
            g["chapters"] = sorted(g["chapters"], key=lambda x: (isinstance(x, str), x))
            from_cards = {m.group(1) for cf in g["card_files"]
                          for m in [re.match(r"(batch-\d+)", Path(cf).name)] if m}
            g["batches"] = sorted({chapter_batch[ch] for ch in g["chapters"] if ch in chapter_batch}
                                  | from_cards)
            g["fragment_count"] = len(g["card_files"])
            g["cross_batch"] = len(g["batches"]) > 1
            if not g["proposed_skill_id"]:
                g["proposed_skill_id"] = cid
            if not g["job_title"]:
                g["job_title"] = cid.replace("-", " ")
            dom = g["tentative_domain"] or "unassigned-domain"
            domains.setdefault(dom, {"domain": dom, "capabilities": []})["capabilities"].append(g)

        domain_list = [domains[k] for k in sorted(domains)]
        workers = []
        for d in domain_list:
            for g in d["capabilities"]:
                workers.append({
                    "worker": f"synth-{len(workers) + 1:02d}",
                    "capability_id": g["capability_id"],
                    "skill_id": g["proposed_skill_id"],
                    "domain": d["domain"],
                    "card_files": g["card_files"],
                    "check_registry": True,
                })

        ts = now_iso()
        plan = {
            "schema": "book-to-skills/reduce-plan@1",
            "generator": GENERATOR,
            "book_slug": bs.slug,
            "generated_at": ts,
            "phase": ledger.get("phase"),
            "map_complete": map_complete,
            "inputs": "book-ledger.json + card frontmatter/headings/metadata only (no raw book text)",
            "cards_scanned": scanned,
            "domains_total": len(domain_list),
            "capabilities_total": len(groups),
            "cross_batch_capabilities": sum(1 for g in groups.values() if g["cross_batch"]),
            "domains": domain_list,
            "unassigned_cards": unassigned,
            "missing_card_files": missing_cards,
            "synthesis_workers": workers,
            "ledger_digest": build_digest(ledger, DEFAULT_DIGEST_TOKENS),
        }
        atomic_write_json(bs.reduce_plan, plan)
        if map_complete and ledger.get("phase") == "map":
            ledger["phase"] = "reduce"
        plan["phase"] = ledger.get("phase")
        atomic_write_json(bs.reduce_plan, plan)
        ledger["updated_at"] = ts
        ledger.setdefault("history", []).append(
            {"at": ts, "event": "reduce-plan", "detail": f"{len(groups)} capabilities, {scanned} cards"})
        atomic_write_json(bs.ledger, ledger)

    summary = {k: plan[k] for k in ("book_slug", "phase", "map_complete", "cards_scanned",
                                    "domains_total", "capabilities_total", "cross_batch_capabilities")}
    summary["unassigned_cards"] = len(unassigned)
    summary["missing_card_files"] = missing_cards
    summary["synthesis_workers"] = len(workers)
    summary["reduce_plan_file"] = str(bs.reduce_plan)
    summary["groups"] = [
        {"domain": d["domain"], "capability_id": g["capability_id"], "job_title": g["job_title"],
         "fragments": g["fragment_count"], "batches": g["batches"]}
        for d in domain_list for g in d["capabilities"]
    ]
    emit(summary)
    return 0


# ---------------------------------------------------------------------------
# status / set-phase
# ---------------------------------------------------------------------------


def cmd_status(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    bs.require_plan()
    ledger = read_json(bs.ledger)
    status = ledger.get("batch_status") or {}
    counts = count_states(status)
    total = len(status)
    done = counts["done"]
    pct = round(100.0 * done / total, 1) if total else 0.0
    words_done = sum(int(e.get("word_count") or 0) for e in status.values() if e.get("status") == "done")
    cards_on_disk = len(list(bs.cards_dir.glob("*.md"))) if bs.cards_dir.is_dir() else 0
    cards_recorded = sorted({c for e in status.values() for c in (e.get("cards_written") or [])})
    by_state = {s: [b for b, e in status.items() if e.get("status") == s] for s in BATCH_STATES}
    phase = ledger.get("phase")
    if phase == "map":
        if by_state["pending"]:
            resume = f"continue Phase A (map): run next-batches --claim; next pending {by_state['pending'][0]}"
        elif by_state["in_progress"]:
            resume = "waiting on in_progress batches; if a worker died run next-batches --reclaim-stale --claim"
        elif by_state["failed"]:
            resume = "retry failed batches: next-batches --retry-failed --claim"
        else:
            resume = "all batches done; run reduce-plan"
    elif phase == "reduce":
        resume = ("Phase B (reduce): run reduce-plan" if not bs.reduce_plan.is_file()
                  else f"Phase B (reduce): cluster using state/{bs.reduce_plan.name}, then run set-phase --phase synthesize")
    elif phase == "synthesize":
        resume = "Phase C (synthesize): one fresh worker per capability in state/reduce-plan.json synthesis_workers"
    else:
        resume = "done"
    stale = [b for b, e in status.items()
             if e.get("status") == "in_progress" and is_stale(e, args.stale_minutes)]
    result = {
        "book_slug": bs.slug,
        "title": ledger.get("title"),
        "phase": phase,
        "total_batches": total,
        "counts": counts,
        "percent_complete": pct,
        "total_words": ledger.get("total_words"),
        "words_done": words_done,
        "glossary_size": len(ledger.get("glossary") or {}),
        "capabilities_discovered": len(ledger.get("discovered_capabilities") or []),
        "cards_recorded": len(cards_recorded),
        "cards_on_disk": cards_on_disk,
        "batches": by_state,
        "stale_in_progress": stale,
        "reduce_plan_exists": bs.reduce_plan.is_file(),
        "resume": resume,
        "updated_at": ledger.get("updated_at"),
        "ledger_file": str(bs.ledger),
    }
    if args.json:
        emit(result)
        return 0
    print(f"Book: {bs.slug}" + (f"  ({ledger.get('title')})" if ledger.get("title") else ""))
    print(f"  phase:        {phase}")
    print(f"  batches:      {done}/{total} done ({pct}%)  "
          f"in_progress={counts['in_progress']} pending={counts['pending']} failed={counts['failed']}")
    print(f"  words:        {words_done:,} / {int(ledger.get('total_words') or 0):,} mapped")
    print(f"  glossary:     {result['glossary_size']} term(s)")
    print(f"  capabilities: {result['capabilities_discovered']} discovered")
    print(f"  cards:        {len(cards_recorded)} recorded, {cards_on_disk} on disk")
    for s in BATCH_STATES:
        if by_state[s]:
            print(f"  {s:<12}  {', '.join(by_state[s])}")
    if stale:
        print(f"  stale (>{args.stale_minutes:g} min): {', '.join(stale)}")
    print(f"  resume:       {resume}")
    print(f"  updated:      {ledger.get('updated_at')}")
    return 0


def cmd_set_phase(args) -> int:
    bs = BookState(Path(args.staging_dir).expanduser(), check_slug(args.slug))
    bs.require_book()
    bs.require_plan()
    with bs.locked():
        ledger = read_json(bs.ledger)
        if args.phase in ("reduce", "synthesize", "done") and not all_batches_done(ledger.get("batch_status") or {}):
            raise PlannerError("cannot leave the map phase while batches are unfinished")
        old = ledger.get("phase")
        ledger["phase"] = args.phase
        ts = now_iso()
        ledger["updated_at"] = ts
        ledger.setdefault("history", []).append({"at": ts, "event": "phase", "detail": f"{old} -> {args.phase}"})
        atomic_write_json(bs.ledger, ledger)
    emit({"book_slug": bs.slug, "previous_phase": old, "phase": args.phase})
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="batch_planner.py",
        description="Large-book Map-Reduce batch planner and rolling state ledger.",
    )
    ap.add_argument("--staging-dir", default=str(DEFAULT_STAGING),
                    help="staging root (default: <project>/staging)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="group chapters into token-safe batches and init the ledger")
    p.add_argument("--slug", required=True)
    p.add_argument("--max-words", type=int, default=DEFAULT_MAX_WORDS)
    p.add_argument("--force", action="store_true", help="re-plan even if the ledger has progress")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("next-batches", help="list (and optionally claim) the next batches + ledger digest")
    p.add_argument("--slug", required=True)
    p.add_argument("--limit", type=int, default=4)
    p.add_argument("--claim", action="store_true", help="mark returned batches in_progress")
    p.add_argument("--reclaim-stale", action="store_true",
                   help="also offer in_progress batches older than --stale-minutes")
    p.add_argument("--stale-minutes", type=float, default=60.0)
    p.add_argument("--retry-failed", action="store_true", help="also offer failed batches")
    p.add_argument("--digest-tokens", type=int, default=DEFAULT_DIGEST_TOKENS)
    p.set_defaults(func=cmd_next_batches)

    p = sub.add_parser("complete-batch", help="mark a batch done and merge glossary/capabilities")
    p.add_argument("--slug", required=True)
    p.add_argument("--batch-id", required=True)
    p.add_argument("--cards", help="comma-separated card files written by this batch")
    p.add_argument("--glossary-file", help="JSON {term: definition} (or {glossary: {...}})")
    p.add_argument("--capabilities-file",
                   help="JSON list of {id, tentative_domain, job_title, chapters[], card_files[]}")
    p.add_argument("--notes")
    p.set_defaults(func=cmd_complete_batch)

    p = sub.add_parser("fail-batch", help="mark a batch failed so it can be retried")
    p.add_argument("--slug", required=True)
    p.add_argument("--batch-id", required=True)
    p.add_argument("--notes")
    p.set_defaults(func=cmd_fail_batch)

    p = sub.add_parser("reduce-plan", help="cluster card fragments by capability/domain from headers only")
    p.add_argument("--slug", required=True)
    p.add_argument("--force", action="store_true", help="build a partial plan before map completes")
    p.set_defaults(func=cmd_reduce_plan)

    p = sub.add_parser("status", help="progress summary and resume state")
    p.add_argument("--slug", required=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--stale-minutes", type=float, default=60.0)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("set-phase", help="move the ledger to reduce / synthesize / done")
    p.add_argument("--slug", required=True)
    p.add_argument("--phase", required=True, choices=PHASES)
    p.set_defaults(func=cmd_set_phase)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except PlannerError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
