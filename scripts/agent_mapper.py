#!/usr/bin/env python3
"""agent_mapper.py - /map-agents backend for the Book-to-Skills factory.

Maps book-extracted skills (and user-created skills) to agents, tracks the mapping
in registry/agent-skill-map.json (+ .md), and renders an idempotent "Assigned Book
Skills" block for an agent's description without touching its core persona.

Subcommands:
    scan-agents   [--agents-dir DIR] [--json]
    propose       [--agents-dir DIR] [--registry capability-index.json] [--workflows-dir DIR]
                  [--map-file FILE] [--threshold 0.2] [--max-agents 3] [--json]
    set-mapping   --agent-id ID --agent-name NAME --skills s1,s2 [--domains d1,d2]
                  [--reason "..."] [--triggers JSON_FILE] [--replace] [--remove s3,s4]
                  [--mark-synced] [--map-file FILE] [--registry FILE]
    render-prompt --agent-id ID [--agents-dir DIR] [--description-file FILE] [--json] [--map-file FILE]
    mark-synced   --agent-id ID [--map-file FILE]
    status        [--json] [--map-file FILE] [--registry FILE]

Global option: --registry-dir DIR (default <project>/registry)

This script never writes agent profiles. render-prompt only prints the new
description; applying it to the agent is a separate, explicit step.

Dependencies: Python 3.9+ standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import difflib
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

GENERATOR = "agent_mapper.py/1.0"
DEFAULT_AGENTS_DIR = Path("/home/box/agent-data/agents")
DEFAULT_WORKFLOWS_DIR = Path("/home/box/agent-data/workflows")
START = "<!-- BOOK-SKILLS:START -->"
END = "<!-- BOOK-SKILLS:END -->"
BLOCK_RE = re.compile(r"[ \t]*" + re.escape(START) + r".*?" + re.escape(END) + r"[ \t]*\n?", re.DOTALL)


def _project_root() -> Path:
    env = os.environ.get("BOOK_TO_SKILLS_ROOT")
    if env:
        return Path(env).expanduser()
    here = Path(__file__).resolve().parent
    for cand in (here.parent, here.parent.parent, Path("/workspace/book-to-skills")):
        if (cand / "registry").is_dir():
            return cand
    return here.parent


PROJECT_ROOT = _project_root()
DEFAULT_REGISTRY_DIR = PROJECT_ROOT / "registry"


class MapperError(Exception):
    pass


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def emit(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MapperError(f"file not found: {path}")
    except json.JSONDecodeError as e:
        raise MapperError(f"invalid JSON in {path}: {e}")


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------
# paths / registry
# ---------------------------------------------------------------------------


class Paths:
    def __init__(self, args):
        self.registry_dir = Path(args.registry_dir).expanduser() if args.registry_dir else DEFAULT_REGISTRY_DIR
        mf = getattr(args, "map_file", None)
        self.map_json = Path(mf).expanduser() if mf else self.registry_dir / "agent-skill-map.json"
        self.map_md = self.map_json.with_suffix(".md")
        reg = getattr(args, "registry", None)
        self.capability_index = Path(reg).expanduser() if reg else self.registry_dir / "capability-index.json"
        self.lock = self.map_json.parent / f".{self.map_json.name}.lock"

    @contextlib.contextmanager
    def locked(self):
        self.map_json.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock, "a+")
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()


def empty_map() -> dict:
    return {"version": 1, "updated_at": None, "mappings": [], "unmapped_domains": []}


def load_map(p: Paths) -> dict:
    if not p.map_json.is_file():
        return empty_map()
    data = read_json(p.map_json)
    if not isinstance(data, dict):
        raise MapperError(f"{p.map_json} must contain a JSON object")
    data.setdefault("version", 1)
    data.setdefault("updated_at", None)
    data.setdefault("mappings", [])
    data.setdefault("unmapped_domains", [])
    return data


def load_capabilities(p: Paths) -> list:
    if not p.capability_index.is_file():
        return []
    data = read_json(p.capability_index)
    caps = data.get("capabilities", []) if isinstance(data, dict) else data
    return [c for c in caps if isinstance(c, dict)]


def cap_skill_id(c: dict) -> str:
    return str(c.get("skill_id") or c.get("id") or "").strip()


def md_escape(s) -> str:
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def mapped_skill_ids(data: dict) -> set:
    return {s.get("skill_id") for m in data.get("mappings", []) for s in m.get("skills", [])}


def is_mapped(c: dict, mapped: set) -> bool:
    return cap_skill_id(c) in mapped or str(c.get("id")) in mapped


def compute_unmapped_domains(caps: list, data: dict) -> list:
    mapped = mapped_skill_ids(data)
    domains = []
    for c in caps:
        d = c.get("domain")
        if d and not is_mapped(c, mapped) and d not in domains:
            domains.append(d)
    return sorted(domains)


def render_md(data: dict, caps: list) -> str:
    mappings = data.get("mappings", [])
    lines = [
        "# Agent-to-Skill Mapping Registry",
        "",
        f"- **Updated:** {data.get('updated_at') or 'never'}",
        f"- **Agents mapped:** {len(mappings)}",
        f"- **Skills mapped:** {len(mapped_skill_ids(data))}",
        "",
        "| Agent | Agent ID | Domains | Skill | Trigger | Reason | Source books | Last synced |",
        "|-------|----------|---------|-------|---------|--------|--------------|-------------|",
    ]
    rows = 0
    for m in sorted(mappings, key=lambda x: (x.get("agent_name") or "").lower()):
        for s in (m.get("skills") or [{}]):
            rows += 1
            skill_cell = ("@@" + md_escape(s.get("skill_id")) + "@@") if s.get("skill_id") else ""
            lines.append("| " + " | ".join([
                md_escape(m.get("agent_name")),
                "@@" + md_escape(m.get("agent_id")) + "@@",
                md_escape(", ".join(m.get("domains") or [])),
                skill_cell,
                md_escape(s.get("trigger")),
                md_escape(s.get("reason")),
                md_escape(", ".join(s.get("source_books") or [])),
                md_escape(m.get("last_synced_at") or "not synced"),
            ]) + " |")
    if not rows:
        lines.append("| _(no mappings yet)_ | | | | | | | |")
    lines += ["", "## Unmapped domains", ""]
    ud = data.get("unmapped_domains") or []
    lines += [f"- {d}" for d in ud] or ["_None._"]
    mapped = mapped_skill_ids(data)
    unmapped_skills = [cap_skill_id(c) for c in caps if not is_mapped(c, mapped)]
    lines += ["", "## Skills not yet mapped to any agent", ""]
    lines += ["- @@" + s + "@@" for s in unmapped_skills] or ["_None._"]
    lines.append("")
    return "\n".join(lines).replace("@@", chr(96))


def save_map(p: Paths, data: dict) -> None:
    caps = load_capabilities(p)
    data["unmapped_domains"] = compute_unmapped_domains(caps, data)
    data["updated_at"] = now_iso()
    atomic_write(p.map_json, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    atomic_write(p.map_md, render_md(data, caps))


# ---------------------------------------------------------------------------
# agents
# ---------------------------------------------------------------------------


def scan_agents(agents_dir: Path):
    if not agents_dir.is_dir():
        raise MapperError(f"agents directory not found: {agents_dir}")
    agents, problems = [], []
    for d in sorted(agents_dir.iterdir()):
        if not d.is_dir():
            continue
        prof = d / "profile.json"
        if not prof.is_file():
            problems.append({"agent_id": d.name, "problem": "no profile.json"})
            continue
        try:
            p = json.loads(prof.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            problems.append({"agent_id": d.name, "problem": f"unreadable profile.json: {e}"})
            continue
        desc = p.get("description") or ""
        agents.append({
            "agent_id": d.name,
            "name": p.get("name") or "",
            "title": p.get("title") or "",
            "description": desc,
            "description_chars": len(desc),
            "has_book_skills_block": START in desc,
            "profile_path": str(prof),
        })
    agents.sort(key=lambda a: (a["name"].lower(), a["agent_id"]))
    return agents, problems


def cmd_scan_agents(args) -> int:
    agents_dir = Path(args.agents_dir).expanduser()
    agents, problems = scan_agents(agents_dir)
    if args.json:
        emit({"agents_dir": str(agents_dir), "agent_count": len(agents),
              "agents": [{k: v for k, v in a.items() if k != "description"} |
                         {"description_preview": " ".join(a["description"].split())[:160]} for a in agents],
              "problems": problems})
        return 0
    print(f"Agents in {agents_dir}: {len(agents)}")
    for a in agents:
        flag = "  [has BOOK-SKILLS block]" if a["has_book_skills_block"] else ""
        title = f" - {a['title']}" if a["title"] else ""
        print(f"  {a['agent_id']}  {a['name']}{title}{flag}")
        preview = " ".join(a["description"].split())[:120]
        if preview:
            print(f"      {preview}")
    for pr in problems:
        print(f"  warning: {pr['agent_id']}: {pr['problem']}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# skills + scoring
# ---------------------------------------------------------------------------

STOP = set("""a an the and or of to in on for with by from at as is are be this that these those it its into
your you use used using when whenever user users asks ask wants want needs need if then than so such via
not no do does can should will would about over under per each any all more most other their them they
""".split())


def stem(w: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "ied", "ers", "er", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf in ("ies", "ied") else "")
    return w


def tokens(text: str) -> list:
    out = []
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if len(w) < 3 or w in STOP or w.isdigit():
            continue
        out.append(stem(w))
    return out


def parse_frontmatter(text: str) -> dict:
    lines = text.splitlines()
    fm: dict = {}
    if not lines or lines[0].strip() != "---":
        return fm
    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if m:
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            fm[m.group(1)] = v
    return fm


def load_skills(p: Paths, workflows_dir: Path) -> list:
    skills: dict = {}
    for c in load_capabilities(p):
        sid = cap_skill_id(c)
        if not sid:
            continue
        skills[sid] = {
            "skill_id": sid,
            "capability_id": c.get("id"),
            "domain": c.get("domain") or "",
            "job_title": c.get("job_title") or "",
            "trigger": c.get("trigger") or "",
            "source_books": list(c.get("source_books") or []),
            "description": "",
            "origin": "capability-index",
        }
    if workflows_dir.is_dir():
        for sk in sorted(workflows_dir.glob("*/SKILL.md")):
            try:
                fm = parse_frontmatter(sk.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            sid = (fm.get("name") or sk.parent.name).strip()
            if sid in skills:
                skills[sid]["description"] = fm.get("description", "")
                skills[sid]["origin"] = "capability-index+workflow"
            else:
                skills[sid] = {
                    "skill_id": sid, "capability_id": None, "domain": "", "job_title": sid.replace("-", " "),
                    "trigger": fm.get("description", ""), "source_books": [],
                    "description": fm.get("description", ""), "origin": "workflow",
                }
            skills[sid]["path"] = str(sk)
    return list(skills.values())


def agent_profile_tokens(agent: dict):
    """Weighted tokens for an agent. Name/title and the persona's opening weigh more than the body."""
    weights: dict = {}
    name_toks = set(tokens(agent.get("name", "")) + tokens(agent.get("title", "")))
    for t in name_toks:
        weights[t] = 3.0
    desc = agent.get("description", "") or ""
    # ignore a previously injected BOOK-SKILLS block so mapped skills don't bias future proposals
    desc = BLOCK_RE.sub("", desc)
    opening = " ".join(desc.split())[:300]
    for t in tokens(opening):
        weights[t] = max(weights.get(t, 0.0), 2.0)
    counts: dict = {}
    for t in tokens(desc):
        counts[t] = counts.get(t, 0) + 1
    for t, n in counts.items():
        weights[t] = max(weights.get(t, 0.0), 1.0) + min(0.5, 0.1 * (n - 1))
    return weights, name_toks


def skill_terms(skill: dict) -> dict:
    terms: dict = {}
    for field, w in (("domain", 3.0), ("job_title", 2.5), ("skill_id", 2.5), ("capability_id", 1.5),
                     ("trigger", 1.5), ("description", 1.0)):
        val = skill.get(field) or ""
        if field in ("skill_id", "capability_id"):
            val = str(val).replace("-", " ")
        for t in tokens(str(val)):
            terms[t] = max(terms.get(t, 0.0), w)
    return terms


def score_pair(skill: dict, agent_w: dict, name_toks: set, idf: dict):
    terms = skill_terms(skill)
    if not terms:
        return 0.0, [], []
    total = sum(w * idf.get(t, 1.0) for t, w in terms.items())
    got = 0.0
    matched, name_hits = [], []
    for t, w in terms.items():
        if t in agent_w:
            # name hit = full credit, persona opening = 0.75, body-only mention = 0.5
            factor = 1.0 if t in name_toks else (0.75 if agent_w[t] >= 2.0 else 0.5)
            got += w * idf.get(t, 1.0) * factor
            matched.append(t)
            if t in name_toks:
                name_hits.append(t)
    score = got / total if total else 0.0
    return round(min(score, 1.0), 4), sorted(matched), sorted(name_hits)


PIPELINE_META_SKILLS = {
    "learn",
    "map-agents",
    "book-triage-and-tree",
    "book-method-extractor",
    "skill-merge-and-reconcile",
    "skill-stress-tester",
}
KEYWORD_RECOMMENDATION_FLOOR = 0.40
PROPOSE_NOTE = (
    "Keyword overlap is not a role decision. Proposed entries are loose keyword "
    "candidates only when the score is at least 0.40; weaker matches are listed "
    "under unmatched_needs_semantic_review. The agent must judge role fit "
    "semantically and get user approval before mapping any skill to an agent."
)


def _skill_slug(skill_id: str) -> str:
    s = (skill_id or "").strip().lower().replace("_", "-").replace(" ", "-")
    while "--" in s:
        s = s.replace("--", "-")
    return s.strip("-")


def cmd_propose(args) -> int:
    p = Paths(args)
    agents, problems = scan_agents(Path(args.agents_dir).expanduser())
    skills = load_skills(p, Path(args.workflows_dir).expanduser())
    excluded_meta = []
    if not getattr(args, "include_meta", False):
        kept = []
        for sk in skills:
            if _skill_slug(sk["skill_id"]) in PIPELINE_META_SKILLS:
                excluded_meta.append(sk["skill_id"])
            else:
                kept.append(sk)
        skills = kept
    floor = max(float(args.threshold), KEYWORD_RECOMMENDATION_FLOOR)
    data = load_map(p)
    current: dict = {}
    for m in data.get("mappings", []):
        for s in m.get("skills", []):
            current.setdefault(s.get("skill_id"), []).append(m.get("agent_id"))

    profiles = {a["agent_id"]: agent_profile_tokens(a) for a in agents}
    # IDF across agents: words common to many agents ("specialist", "manager") count less
    df: dict = {}
    for w, _ in profiles.values():
        for t in w:
            df[t] = df.get(t, 0) + 1
    n_agents = max(1, len(agents))
    idf = {t: math.log(1 + n_agents / d) for t, d in df.items()}

    proposed, unmapped = [], []
    for sk in sorted(skills, key=lambda s: s["skill_id"]):
        scored = []
        for a in agents:
            w, name_toks = profiles[a["agent_id"]]
            sc, matched, name_hits = score_pair(sk, w, name_toks, idf)
            if sc > 0:
                scored.append({
                    "agent_id": a["agent_id"], "agent_name": a["name"], "score": sc,
                    "matched_keywords": matched, "matched_in_agent_name": name_hits,
                })
        scored.sort(key=lambda x: (-x["score"], x["agent_name"]))
        strong = [s for s in scored if s["score"] >= floor and
                  (s["matched_in_agent_name"] or len(s["matched_keywords"]) >= 2)]
        base = {k: sk[k] for k in ("skill_id", "domain", "job_title", "trigger", "source_books", "origin")}
        base["currently_mapped_to"] = current.get(sk["skill_id"], [])
        if strong:
            best = strong[0]["score"]
            chosen = [s for s in strong if s["score"] >= best * 0.8][: args.max_agents]
            for c in chosen:
                c["candidate_label"] = "loose_keyword_candidate"
            proposed.append(base | {
                "agents": chosen,
                "candidate_label": "loose_keyword_candidate",
                "needs_semantic_review": True,
            })
        else:
            unmapped.append(base | {
                "status": "unmatched_needs_semantic_review",
                "needs_semantic_review": True,
                "best_candidates": scored[:3],
                "loose_candidates": scored[:5],
                "suggestion": (f"semantic review needed; consider a new domain specialist agent for '{sk['domain']}'"
                               if sk["domain"] else "semantic review needed; consider a new specialist agent for this skill"),
            })
    out = {
        "agents_scanned": len(agents),
        "skills_considered": len(skills),
        "threshold": args.threshold,
        "recommendation_floor": floor,
        "excluded_meta_skills": excluded_meta,
        "include_meta": bool(getattr(args, "include_meta", False)),
        "decision_note": PROPOSE_NOTE,
        "proposed_mappings": proposed,
        "loose_candidates": proposed,
        "unmapped_skills": unmapped,
        "unmatched_needs_semantic_review": unmapped,
        "agent_problems": problems,
    }
    if args.json:
        emit(out)
        return 0
    print(f"Scanned {len(agents)} agent(s), {len(skills)} skill(s); keyword recommendation floor {floor}")
    if excluded_meta:
        print(f"Excluded pipeline meta-skills ({len(excluded_meta)}): {', '.join(excluded_meta)}")
    print(PROPOSE_NOTE)
    print(f"\nLoose keyword candidates ({len(proposed)}) — not recommendations; semantic review required:")
    for pm in proposed:
        print(f"  {pm['skill_id']}  [{pm['domain'] or pm['origin']}]")
        for a in pm["agents"]:
            print(f"      -> {a['agent_name']} ({a['agent_id']})  score {a['score']}  "
                  f"keywords: {', '.join(a['matched_keywords'])}")
    print(f"\nUnmatched, needs semantic review ({len(unmapped)}):")
    for u in unmapped:
        best = ", ".join(f"{b['agent_name']} {b['score']}" for b in u["best_candidates"]) or "none"
        print(f"  {u['skill_id']}  [{u['domain'] or u['origin']}]  loose candidates: {best}  - {u['suggestion']}")
    return 0


# ---------------------------------------------------------------------------
# set-mapping
# ---------------------------------------------------------------------------


def split_csv(s) -> list:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def cmd_set_mapping(args) -> int:
    p = Paths(args)
    skills = split_csv(args.skills)
    remove = split_csv(args.remove)
    if not skills and not remove and not args.replace:
        raise MapperError("nothing to do: pass --skills and/or --remove")
    triggers = {}
    if args.triggers:
        triggers = read_json(Path(args.triggers).expanduser())
        if not isinstance(triggers, dict):
            raise MapperError("--triggers must be a JSON object {skill_id: trigger}")
    by_skill: dict = {}
    for c in load_capabilities(p):
        by_skill[cap_skill_id(c)] = c
        if c.get("id"):
            by_skill.setdefault(str(c["id"]), c)
    workflows = Path(args.workflows_dir).expanduser()

    with p.locked():
        data = load_map(p)
        entry = next((m for m in data["mappings"] if m.get("agent_id") == args.agent_id), None)
        created = entry is None
        if entry is None:
            entry = {"agent_id": args.agent_id, "agent_name": args.agent_name, "domains": [],
                     "skills": [], "last_synced_at": None}
            data["mappings"].append(entry)
        entry["agent_name"] = args.agent_name or entry.get("agent_name")
        if args.replace:
            entry["skills"] = []
        existing = {s.get("skill_id"): s for s in entry.get("skills", [])}
        added, updated = [], []
        for sid in skills:
            cap = by_skill.get(sid, {})
            trig = triggers.get(sid) or cap.get("trigger") or ""
            if not trig:
                wf = workflows / sid / "SKILL.md"
                if wf.is_file():
                    trig = parse_frontmatter(wf.read_text(encoding="utf-8", errors="replace")).get("description", "")
            books = list(cap.get("source_books") or [])
            if sid in existing:
                s = existing[sid]
                if trig:
                    s["trigger"] = trig
                if args.reason:
                    s["reason"] = args.reason
                for b in books:
                    if b not in s.setdefault("source_books", []):
                        s["source_books"].append(b)
                if sid not in updated:
                    updated.append(sid)
            else:
                s = {"skill_id": sid, "trigger": trig, "reason": args.reason or "", "source_books": books}
                entry.setdefault("skills", []).append(s)
                existing[sid] = s
                added.append(sid)
        removed = []
        if remove:
            before = len(entry.get("skills", []))
            entry["skills"] = [s for s in entry.get("skills", []) if s.get("skill_id") not in remove]
            if len(entry["skills"]) < before:
                removed = remove
        doms = split_csv(args.domains)
        if args.replace:
            entry["domains"] = []
        auto = [by_skill[s].get("domain") for s in skills if s in by_skill and by_skill[s].get("domain")]
        if removed:
            # drop domains that only belonged to removed skills (unless re-added explicitly)
            gone = {by_skill[s].get("domain") for s in removed if s in by_skill}
            still = {by_skill[s.get("skill_id")].get("domain") for s in entry.get("skills", [])
                     if s.get("skill_id") in by_skill}
            entry["domains"] = [d for d in entry.get("domains", [])
                                if d not in gone or d in still or d in doms]
        for d in doms + auto:
            if d and d not in entry.setdefault("domains", []):
                entry["domains"].append(d)
        if args.mark_synced:
            entry["last_synced_at"] = now_iso()
        data["mappings"].sort(key=lambda m: (m.get("agent_name") or "").lower())
        save_map(p, data)
        result_entry = dict(entry)
        unmapped_domains = list(data["unmapped_domains"])
    emit({
        "agent_id": args.agent_id, "created": created, "added": added, "updated": updated,
        "removed": removed, "replaced": bool(args.replace), "mapping": result_entry,
        "unmapped_domains": unmapped_domains, "map_file": str(p.map_json), "map_md": str(p.map_md),
    })
    return 0


def cmd_mark_synced(args) -> int:
    p = Paths(args)
    with p.locked():
        data = load_map(p)
        entry = next((m for m in data["mappings"] if m.get("agent_id") == args.agent_id), None)
        if entry is None:
            raise MapperError(f"agent '{args.agent_id}' has no mapping")
        entry["last_synced_at"] = now_iso()
        save_map(p, data)
    emit({"agent_id": args.agent_id, "last_synced_at": entry["last_synced_at"]})
    return 0


# ---------------------------------------------------------------------------
# render-prompt
# ---------------------------------------------------------------------------


def build_block(entry: dict) -> str:
    B = chr(96)
    lines = [START, "## Assigned Book Skills",
             "Load these skills from the shared library when their trigger applies:"]
    for s in entry.get("skills", []):
        trig = " ".join(str(s.get("trigger") or "use when relevant").split())
        books = ", ".join(s.get("source_books") or []) or "n/a"
        lines.append(f"- {B}{s.get('skill_id')}{B}: {trig} (sources: {books})")
    lines.append(END)
    return "\n".join(lines)


def inject_block(description: str, block):
    """Return (new_description, action). Replaces an existing block in place, else appends."""
    desc = description or ""
    matches = list(BLOCK_RE.finditer(desc))
    if block is None:
        if not matches:
            return desc, "unchanged"
        new = BLOCK_RE.sub("", desc).rstrip()
        return new + ("\n" if desc.endswith("\n") else ""), "removed"
    if matches:
        pieces = []
        last = 0
        for i, m in enumerate(matches):
            pieces.append(desc[last:m.start()])
            if i == 0:
                pieces.append(block + "\n")
            last = m.end()
        pieces.append(desc[last:])
        new = "".join(pieces)
        if new == desc:
            action = "unchanged"
        else:
            action = "replaced" if len(matches) == 1 else "replaced+deduplicated"
        return new, action
    base = desc.rstrip()
    new = (base + "\n\n" if base else "") + block + "\n"
    return new, "added"


def cmd_render_prompt(args) -> int:
    p = Paths(args)
    data = load_map(p)
    entry = next((m for m in data["mappings"] if m.get("agent_id") == args.agent_id), None)
    agents_dir = Path(args.agents_dir).expanduser()
    prof_path = agents_dir / args.agent_id / "profile.json"
    agent_name = None
    if args.description_file:
        src = Path(args.description_file).expanduser()
        current = src.read_text(encoding="utf-8")
        source = str(src)
    else:
        if not prof_path.is_file():
            raise MapperError(f"profile not found: {prof_path}")
        prof = read_json(prof_path)
        current = prof.get("description") or ""
        agent_name = prof.get("name")
        source = str(prof_path)
    if entry is None and START not in current:
        raise MapperError(f"agent '{args.agent_id}' has no mapping in {p.map_json}; run set-mapping first")
    block = build_block(entry) if entry and entry.get("skills") else None
    new, action = inject_block(current, block)
    again, _ = inject_block(new, block)
    diff = list(difflib.unified_diff(current.splitlines(), new.splitlines(),
                                     fromfile="current_description", tofile="new_description", lineterm="", n=1))
    summary = {
        "action": action,
        "skills_in_block": len(entry.get("skills", [])) if entry else 0,
        "blocks_before": len(BLOCK_RE.findall(current)),
        "blocks_after": len(BLOCK_RE.findall(new)),
        "persona_preserved": BLOCK_RE.sub("", current).strip() == BLOCK_RE.sub("", new).strip(),
        "changed": new != current,
        "idempotent_on_rerun": again == new,
        "chars_before": len(current),
        "chars_after": len(new),
        "diff_lines_added": sum(1 for l in diff if l.startswith("+") and not l.startswith("+++")),
        "diff_lines_removed": sum(1 for l in diff if l.startswith("-") and not l.startswith("---")),
    }
    out = {
        "agent_id": args.agent_id,
        "agent_name": agent_name or (entry or {}).get("agent_name"),
        "source": source,
        "current_description": current,
        "new_description": new,
        "summary": summary,
        "diff": diff,
        "note": "Nothing was written to the agent profile. Apply new_description to the agent only after approval.",
    }
    if args.json:
        emit(out)
        return 0
    print(f"Agent: {out['agent_name']} ({args.agent_id})")
    print(f"  action: {action}; skills in block: {summary['skills_in_block']}; "
          f"blocks {summary['blocks_before']} -> {summary['blocks_after']}")
    print(f"  persona preserved: {summary['persona_preserved']}; idempotent on rerun: {summary['idempotent_on_rerun']}; "
          f"+{summary['diff_lines_added']} / -{summary['diff_lines_removed']} lines")
    if diff:
        print("\n".join(diff))
    print("\n----- new_description -----")
    print(new)
    return 0


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def cmd_status(args) -> int:
    p = Paths(args)
    data = load_map(p)
    caps = load_capabilities(p)
    mappings = data.get("mappings", [])
    mapped = mapped_skill_ids(data)
    unmapped = [{"skill_id": cap_skill_id(c), "domain": c.get("domain"), "job_title": c.get("job_title")}
                for c in caps if not is_mapped(c, mapped)]
    out = {
        "map_file": str(p.map_json),
        "updated_at": data.get("updated_at"),
        "agents_mapped": len(mappings),
        "skills_mapped": len(mapped),
        "capability_index_skills": len(caps),
        "unmapped_skills": unmapped,
        "unmapped_domains": data.get("unmapped_domains") or compute_unmapped_domains(caps, data),
        "agents": [{"agent_id": m.get("agent_id"), "agent_name": m.get("agent_name"),
                    "skills": [s.get("skill_id") for s in m.get("skills", [])],
                    "last_synced_at": m.get("last_synced_at")} for m in mappings],
    }
    if args.json:
        emit(out)
        return 0
    print(f"Agent-skill map: {p.map_json}")
    print(f"  agents mapped:  {out['agents_mapped']}")
    print(f"  skills mapped:  {out['skills_mapped']} (of {len(caps)} in capability index)")
    for a in out["agents"]:
        print(f"    {a['agent_name']} ({a['agent_id']}): {', '.join(a['skills']) or '-'}  "
              f"[synced: {a['last_synced_at'] or 'not synced'}]")
    print(f"  unmapped skills: {len(unmapped)}")
    for u in unmapped:
        print(f"    {u['skill_id']}  [{u['domain'] or '-'}]  {u['job_title'] or ''}")
    if out["unmapped_domains"]:
        print(f"  unmapped domains: {', '.join(out['unmapped_domains'])}")
    return 0



# ---------------------------------------------------------------------------
# Skill Packs + Bottom-Up Persona Synthesis
# ---------------------------------------------------------------------------

PACK_MIN_SKILLS = 4
PACK_RECOMMENDED_MAX = 8
PACK_HARD_CAP = 10
PERSONA_TEMPLATE = PROJECT_ROOT / "templates" / "persona-synthesis-template.md"
EXPERIMENTAL_NOTE = ("Experimental: Bottom-Up Persona Synthesis requires explicit user approval "
                     "before CreateAgent. Prefer assign-pack to an existing agent.")


def slugify_id(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return s


def packs_path(args, p: Paths) -> Path:
    pf = getattr(args, "packs_file", None)
    return Path(pf).expanduser() if pf else p.registry_dir / "skill-packs.json"


def load_packs(path: Path) -> dict:
    if not path.is_file():
        return {"version": 1, "updated_at": None, "packs": []}
    data = read_json(path)
    if not isinstance(data, dict):
        raise MapperError(f"{path} must contain a JSON object")
    data.setdefault("version", 1)
    data.setdefault("updated_at", None)
    data.setdefault("packs", [])
    return data


def save_packs(path: Path, data: dict) -> None:
    data["updated_at"] = now_iso()
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def split_pipe(s) -> list:
    return [x.strip() for x in (s or "").split("|") if x.strip()]


def capability_lookup(p: Paths) -> dict:
    by_skill: dict = {}
    for c in load_capabilities(p):
        by_skill[cap_skill_id(c)] = c
        if c.get("id"):
            by_skill.setdefault(str(c["id"]), c)
    return by_skill


def pack_source_books(pack: dict, by_skill: dict) -> list:
    books: list = []
    for sid in pack.get("skills") or []:
        for b in (by_skill.get(sid) or {}).get("source_books") or []:
            if b not in books:
                books.append(b)
    return books


def pack_skill_warnings(skills: list) -> list:
    w = []
    n = len(skills)
    if n > PACK_HARD_CAP:
        w.append(f"HARD WARNING: pack has {n} skills, above the {PACK_HARD_CAP}-skill anti-bloat cap; split it into smaller packs")
    elif n > PACK_RECOMMENDED_MAX:
        w.append(f"pack has {n} skills; the recommended range is {PACK_MIN_SKILLS}-{PACK_RECOMMENDED_MAX}")
    if n < PACK_MIN_SKILLS:
        w.append(f"pack has {n} skill(s); persona synthesis needs at least {PACK_MIN_SKILLS} cohesive skills")
    return w


def cmd_create_pack(args) -> int:
    p = Paths(args)
    path = packs_path(args, p)
    pack_id = slugify_id(args.id)
    if not pack_id:
        raise MapperError("--id must contain letters or digits")
    skills: list = []
    for s in split_csv(args.skills):
        if s not in skills:
            skills.append(s)
    if not skills:
        raise MapperError("--skills must list at least one skill slug")
    warnings = pack_skill_warnings(skills)
    job_voice = (args.job_voice or "").strip()
    if not job_voice:
        warnings.append("--job-voice is empty: add explicit Job + Audience/Voice framing so books are not "
                        "mixed by broad topic alone")
    by_skill = capability_lookup(p)
    unknown = [s for s in skills if s not in by_skill]

    with p.locked():
        data = load_packs(path)
        pack = next((x for x in data["packs"] if x.get("pack_id") == pack_id), None)
        created = pack is None
        ts = now_iso()
        if pack is None:
            pack = {"pack_id": pack_id, "assigned_agent_id": None, "assigned_agent_name": None,
                    "mental_model_principles": [], "tradeoff_rules": [], "created_at": ts}
            data["packs"].append(pack)
        pack["name"] = args.name
        pack["domain"] = args.domain
        pack["job_and_voice"] = job_voice
        pack["skills"] = skills
        if args.principles is not None:
            pack["mental_model_principles"] = split_pipe(args.principles)
        if args.tradeoffs is not None:
            pack["tradeoff_rules"] = split_pipe(args.tradeoffs)
        pack.setdefault("mental_model_principles", [])
        pack.setdefault("tradeoff_rules", [])
        pack.setdefault("assigned_agent_id", None)
        pack.setdefault("assigned_agent_name", None)
        pack.setdefault("created_at", ts)
        pack["updated_at"] = ts
        # keep a stable field order
        ordered = {k: pack.get(k) for k in ("pack_id", "name", "domain", "job_and_voice", "skills",
                                            "mental_model_principles", "tradeoff_rules",
                                            "assigned_agent_id", "assigned_agent_name",
                                            "created_at", "updated_at")}
        data["packs"][data["packs"].index(pack)] = ordered
        data["packs"].sort(key=lambda x: x.get("pack_id") or "")
        save_packs(path, data)
    if unknown:
        warnings.append("skills not found in capability-index.json: " + ", ".join(unknown))
    out = {"packs_file": str(path), "created": created, "pack": ordered,
           "skill_count": len(skills), "source_books": pack_source_books(ordered, by_skill),
           "warnings": warnings}
    emit(out)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


def cmd_list_packs(args) -> int:
    p = Paths(args)
    path = packs_path(args, p)
    data = load_packs(path)
    by_skill = capability_lookup(p)
    rows = []
    for pack in data["packs"]:
        rows.append({
            "pack_id": pack.get("pack_id"),
            "name": pack.get("name"),
            "domain": pack.get("domain"),
            "job_and_voice": pack.get("job_and_voice"),
            "skill_count": len(pack.get("skills") or []),
            "skills": list(pack.get("skills") or []),
            "source_books": pack_source_books(pack, by_skill),
            "assigned_agent_id": pack.get("assigned_agent_id"),
            "assigned_agent": pack.get("assigned_agent_name") or "unassigned",
            "updated_at": pack.get("updated_at"),
        })
    if args.json:
        emit({"packs_file": str(path), "pack_count": len(rows), "packs": rows})
        return 0
    print(f"Skill packs in {path}: {len(rows)}")
    for r in rows:
        agent = r["assigned_agent"] if r["assigned_agent"] == "unassigned" else f"{r['assigned_agent']} ({r['assigned_agent_id']})"
        print(f"  {r['pack_id']}  {r['name']}  [{r['domain']}]  skills: {r['skill_count']}  "
              f"books: {', '.join(r['source_books']) or '-'}  agent: {agent}")
        if r["job_and_voice"]:
            print(f"      job/voice: {r['job_and_voice']}")
    return 0


def cmd_assign_pack(args) -> int:
    p = Paths(args)
    path = packs_path(args, p)
    by_skill = capability_lookup(p)
    warnings: list = []
    with p.locked():
        packs = load_packs(path)
        pack = next((x for x in packs["packs"] if x.get("pack_id") == args.pack), None)
        if pack is None:
            raise MapperError(f"unknown pack '{args.pack}' in {path}")
        data = load_map(p)
        entry = next((m for m in data["mappings"] if m.get("agent_id") == args.agent_id), None)
        created = entry is None
        if entry is None:
            entry = {"agent_id": args.agent_id, "agent_name": args.agent_name, "domains": [],
                     "skills": [], "last_synced_at": None}
            data["mappings"].append(entry)
        entry["agent_name"] = args.agent_name or entry.get("agent_name")
        existing = {s.get("skill_id"): s for s in entry.get("skills", [])}
        added, kept = [], []
        for sid in pack.get("skills") or []:
            cap = by_skill.get(sid, {})
            if sid in existing:
                s = existing[sid]
                for b in cap.get("source_books") or []:
                    if b not in s.setdefault("source_books", []):
                        s["source_books"].append(b)
                kept.append(sid)
                continue
            s = {"skill_id": sid, "trigger": cap.get("trigger") or "",
                 "reason": f"Skill pack '{pack.get('pack_id')}'",
                 "source_books": list(cap.get("source_books") or [])}
            entry.setdefault("skills", []).append(s)
            existing[sid] = s
            added.append(sid)
        for d in [pack.get("domain")] + [by_skill[s].get("domain") for s in pack.get("skills") or [] if s in by_skill]:
            if d and d not in entry.setdefault("domains", []):
                entry["domains"].append(d)
        packs_on_agent = entry.setdefault("skill_packs", [])
        if pack["pack_id"] not in packs_on_agent:
            packs_on_agent.append(pack["pack_id"])
        total = len(entry.get("skills", []))
        if total > PACK_HARD_CAP:
            warnings.append(f"HARD WARNING: agent '{entry['agent_name']}' now has {total} mapped skills, above the "
                            f"{PACK_HARD_CAP}-skill anti-bloat cap; review before rendering its prompt")
        elif total > PACK_RECOMMENDED_MAX:
            warnings.append(f"agent '{entry['agent_name']}' now has {total} mapped skills; "
                            f"{PACK_RECOMMENDED_MAX} or fewer keeps routing focused")
        prev_agent = pack.get("assigned_agent_id")
        if prev_agent and prev_agent != args.agent_id:
            warnings.append(f"pack was previously assigned to {pack.get('assigned_agent_name')} ({prev_agent}); "
                            "that agent's mapping was left unchanged")
        pack["assigned_agent_id"] = args.agent_id
        pack["assigned_agent_name"] = args.agent_name
        pack["updated_at"] = now_iso()
        data["mappings"].sort(key=lambda m: (m.get("agent_name") or "").lower())
        save_map(p, data)
        save_packs(path, packs)
        result_entry = dict(entry)
    out = {"pack_id": pack["pack_id"], "assigned_agent_id": args.agent_id, "assigned_agent_name": args.agent_name,
           "mapping_created": created, "skills_added": added, "skills_already_mapped": kept,
           "agent_skill_count": len(result_entry.get("skills", [])), "mapping": result_entry,
           "warnings": warnings, "packs_file": str(path), "map_file": str(p.map_json), "map_md": str(p.map_md),
           "next_step": f"render-prompt --agent-id {args.agent_id} (then apply only after approval)"}
    emit(out)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


def pack_match_agents(pack: dict, by_skill: dict, agents: list) -> list:
    """Score agents against the pack's domain, name, job/voice and skills."""
    pseudo = {
        "skill_id": pack.get("pack_id", "").replace("-pack", ""),
        "domain": pack.get("domain", ""),
        "job_title": (pack.get("name", "") + " " + " ".join(s.replace("-", " ") for s in pack.get("skills") or [])),
        "trigger": pack.get("job_and_voice", ""),
        "description": "",
    }
    profiles = {a["agent_id"]: agent_profile_tokens(a) for a in agents}
    df: dict = {}
    for w, _ in profiles.values():
        for t in w:
            df[t] = df.get(t, 0) + 1
    n = max(1, len(agents))
    idf = {t: math.log(1 + n / d) for t, d in df.items()}
    domain_toks = set(tokens(pack.get("domain", "")))
    scored = []
    for a in agents:
        w, name_toks = profiles[a["agent_id"]]
        sc, matched, name_hits = score_pair(pseudo, w, name_toks, idf)
        domain_in_name = bool(domain_toks) and domain_toks <= name_toks
        scored.append({"agent_id": a["agent_id"], "agent_name": a["name"], "score": sc,
                       "matched_keywords": matched, "matched_in_agent_name": name_hits,
                       "domain_in_agent_name": domain_in_name})
    scored.sort(key=lambda x: (-(x["score"] + (0.25 if x["domain_in_agent_name"] else 0)), x["agent_name"]))
    return scored


def render_persona(pack: dict, by_skill: dict, source_books: list, tradeoffs: list) -> str:
    B = chr(96)
    base = (pack.get("name") or pack.get("pack_id")).strip()
    name = base if base.lower().endswith("specialist") else f"{base} Specialist"
    domain = pack.get("domain") or "this domain"
    job_voice = pack.get("job_and_voice") or f"Job and audience not specified for {domain}; confirm before use."
    principles = pack.get("mental_model_principles") or []
    lines = [
        "> **Experimental — requires user approval before CreateAgent.**",
        "",
        f"You are the {name}. {job_voice}",
        "",
        "## Part 1: Mental Model & Taste",
        "",
        f"How you think about {domain}, judge quality, and talk. The step-by-step methods live in your skills; do not restate them here.",
        "",
    ]
    if principles:
        lines += [f"- {x}" for x in principles]
    else:
        lines.append("- <shared principle or taste drawn from the pack's books>")
    lines += ["", "## Part 2: Default Trade-Off & Mode-Switch Rules", ""]
    if tradeoffs:
        lines += [f"- {x}" for x in tradeoffs]
    else:
        lines.append("- <how to choose between competing approaches, and when to switch modes>")
    if len(source_books) > 1:
        lines.append(f"- When sources disagree ({', '.join(source_books)}), name the context that decides and follow that source; never blend them into one vague rule.")
    lines += ["", START, f"## Part 3: Assigned Skill Pack — {name}", "",
              "Load these skills from the shared library when their trigger applies:"]
    for sid in pack.get("skills") or []:
        cap = by_skill.get(sid, {})
        trig = " ".join(str(cap.get("trigger") or "use when relevant").split())
        books = ", ".join(cap.get("source_books") or []) or "n/a"
        lines.append(f"- {B}{sid}{B}: {trig} (sources: {books})")
    lines.append(END)
    return "\n".join(lines) + "\n"


def cmd_synthesize_persona(args) -> int:
    p = Paths(args)
    path = packs_path(args, p)
    packs = load_packs(path)
    pack = next((x for x in packs["packs"] if x.get("pack_id") == args.pack), None)
    if pack is None:
        raise MapperError(f"unknown pack '{args.pack}' in {path}")
    by_skill = capability_lookup(p)
    skills = list(pack.get("skills") or [])
    warnings: list = []
    blockers: list = []

    # 1) size / cohesion
    if len(skills) < PACK_MIN_SKILLS:
        blockers.append(f"pack has {len(skills)} skill(s); at least {PACK_MIN_SKILLS} cohesive skills are required")
    if len(skills) > PACK_HARD_CAP:
        warnings.append(f"HARD WARNING: pack has {len(skills)} skills, above the {PACK_HARD_CAP}-skill anti-bloat cap")
    elif len(skills) > PACK_RECOMMENDED_MAX:
        warnings.append(f"pack has {len(skills)} skills; the recommended range is {PACK_MIN_SKILLS}-{PACK_RECOMMENDED_MAX}")
    domain = (pack.get("domain") or "").strip().lower()
    known = [s for s in skills if s in by_skill]
    off_domain = [s for s in known if (by_skill[s].get("domain") or "").strip().lower() != domain]
    cohesive = len(skills) - len(off_domain)
    if off_domain:
        warnings.append(f"{len(off_domain)} skill(s) are outside domain '{pack.get('domain')}': {', '.join(off_domain)}")
        if cohesive < PACK_MIN_SKILLS:
            blockers.append(f"only {cohesive} skill(s) share the pack domain; the pack is not cohesive")
    unknown = [s for s in skills if s not in by_skill]
    if unknown:
        warnings.append("skills not found in capability-index.json (triggers/sources unknown): " + ", ".join(unknown))
    if not (pack.get("job_and_voice") or "").strip():
        warnings.append("job_and_voice is empty: add Job + Audience/Voice framing before creating an agent")

    # 2) existing agent match -> prefer assign-pack
    agents_dir = Path(args.agents_dir).expanduser()
    agents, _ = scan_agents(agents_dir) if agents_dir.is_dir() else ([], [])
    ranked = pack_match_agents(pack, by_skill, agents)
    strong = [r for r in ranked if r["domain_in_agent_name"] or
              (r["score"] >= args.threshold and (r["matched_in_agent_name"] or len(r["matched_keywords"]) >= 2))]
    recommendation = None
    if pack.get("assigned_agent_id"):
        recommendation = {"action": "assign-pack", "agent_id": pack.get("assigned_agent_id"),
                          "agent_name": pack.get("assigned_agent_name"), "reason": "pack is already assigned to this agent"}
        blockers.append(f"pack is already assigned to existing agent {pack.get('assigned_agent_name')} "
                        f"({pack.get('assigned_agent_id')})")
    elif strong:
        top = strong[0]
        recommendation = {"action": "assign-pack", "agent_id": top["agent_id"], "agent_name": top["agent_name"],
                          "score": top["score"],
                          "reason": "an existing agent already covers this domain; attaching the pack is the default, tried-and-tested path"}
        blockers.append(f"existing agent '{top['agent_name']}' ({top['agent_id']}) strongly matches this pack; "
                        f"prefer: assign-pack --pack {pack['pack_id']} --agent-id {top['agent_id']} "
                        f"--agent-name \"{top['agent_name']}\"")

    # 3) multi-book mode switch
    books = pack_source_books(pack, by_skill)
    tradeoffs = list(pack.get("tradeoff_rules") or [])
    if len(books) > 1 and not tradeoffs:
        warnings.append(f"MODE-SWITCH REMINDER: pack draws on {len(books)} books ({', '.join(books)}) but has no "
                        "tradeoff_rules; define how conflicts between these books are resolved before approval")

    eligible = not blockers or bool(args.force)
    if blockers and args.force:
        warnings += ["forced past: " + b for b in blockers]
    warnings.append(EXPERIMENTAL_NOTE)

    draft = render_persona(pack, by_skill, books, tradeoffs)
    base = (pack.get("name") or pack["pack_id"]).strip()
    suggested = base if base.lower().endswith("specialist") else f"{base} Specialist"
    out = {
        "pack_id": pack["pack_id"],
        "eligible": eligible,
        "forced": bool(args.force and blockers),
        "suggested_agent_name": suggested,
        "draft_description": draft,
        "warnings": warnings,
        "blockers": blockers,
        "recommendation": recommendation,
        "skill_count": len(skills),
        "cohesive_skill_count": cohesive,
        "source_books": books,
        "top_agent_matches": ranked[:3],
        "approval_required": True,
        "experimental": True,
    }
    if args.json:
        emit(out)
        return 0
    print(f"Pack: {pack['pack_id']}  eligible: {eligible}  skills: {len(skills)} (cohesive {cohesive})")
    print(f"Suggested agent name: {suggested}")
    if recommendation:
        print(f"Recommendation: {recommendation['action']} -> {recommendation['agent_name']} ({recommendation['agent_id']})")
    for b in blockers:
        print(f"  blocker: {b}")
    for w in warnings:
        print(f"  warning: {w}")
    print("\n----- draft_description -----\n" + draft)
    return 0

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="agent_mapper.py",
                                 description="/map-agents backend: map book skills to agents and render prompt blocks.")
    ap.add_argument("--registry-dir", help=f"registry directory (default: {DEFAULT_REGISTRY_DIR})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan-agents", help="list agents from */profile.json")
    p.add_argument("--agents-dir", default=str(DEFAULT_AGENTS_DIR))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_scan_agents)

    p = sub.add_parser("propose", help="propose skill-to-agent mappings by keyword overlap")
    p.add_argument("--agents-dir", default=str(DEFAULT_AGENTS_DIR))
    p.add_argument("--registry", help="capability-index.json (default: <registry-dir>/capability-index.json)")
    p.add_argument("--workflows-dir", default=str(DEFAULT_WORKFLOWS_DIR))
    p.add_argument("--map-file", help="agent-skill-map.json (default: <registry-dir>/agent-skill-map.json)")
    p.add_argument("--threshold", type=float, default=0.40,
                   help="Minimum keyword score to list as a loose candidate (raised to at least 0.40)")
    p.add_argument("--max-agents", type=int, default=3)
    p.add_argument("--include-meta", action="store_true",
                   help="Include internal Book-to-Skills pipeline meta-skills (excluded by default)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("set-mapping", help="upsert an agent's mapped skills")
    p.add_argument("--agent-id", required=True)
    p.add_argument("--agent-name", required=True)
    p.add_argument("--skills", default="")
    p.add_argument("--domains")
    p.add_argument("--reason")
    p.add_argument("--triggers", help="JSON file {skill_id: trigger} overriding index/workflow triggers")
    p.add_argument("--remove", help="comma-separated skill ids to unmap from this agent")
    p.add_argument("--replace", action="store_true", help="replace the agent's skill list instead of merging")
    p.add_argument("--mark-synced", action="store_true", help="set last_synced_at to now")
    p.add_argument("--map-file")
    p.add_argument("--registry")
    p.add_argument("--workflows-dir", default=str(DEFAULT_WORKFLOWS_DIR))
    p.set_defaults(func=cmd_set_mapping)

    p = sub.add_parser("mark-synced", help="record that an agent's prompt was updated")
    p.add_argument("--agent-id", required=True)
    p.add_argument("--map-file")
    p.set_defaults(func=cmd_mark_synced)

    p = sub.add_parser("render-prompt", help="render the agent's description with the idempotent BOOK-SKILLS block")
    p.add_argument("--agent-id", required=True)
    p.add_argument("--agents-dir", default=str(DEFAULT_AGENTS_DIR))
    p.add_argument("--description-file", help="read the current description from this file instead of profile.json")
    p.add_argument("--map-file")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_render_prompt)

    p = sub.add_parser("status", help="mapping totals and unmapped skills")
    p.add_argument("--json", action="store_true")
    p.add_argument("--map-file")
    p.add_argument("--registry")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("create-pack", help="create or update a Skill Pack")
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--domain", required=True)
    p.add_argument("--job-voice", default="")
    p.add_argument("--skills", required=True, help="comma-separated skill slugs (recommended 4-8, max 10)")
    p.add_argument("--principles", help="pipe-separated mental-model principles")
    p.add_argument("--tradeoffs", help="pipe-separated trade-off / mode-switch rules")
    p.add_argument("--packs-file")
    p.add_argument("--registry")
    p.set_defaults(func=cmd_create_pack)

    p = sub.add_parser("list-packs", help="list Skill Packs")
    p.add_argument("--packs-file")
    p.add_argument("--registry")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list_packs)

    p = sub.add_parser("assign-pack", help="attach a Skill Pack to an existing agent")
    p.add_argument("--pack", required=True)
    p.add_argument("--agent-id", required=True)
    p.add_argument("--agent-name", required=True)
    p.add_argument("--packs-file")
    p.add_argument("--map-file")
    p.add_argument("--registry")
    p.set_defaults(func=cmd_assign_pack)

    p = sub.add_parser("synthesize-persona", help="draft an experimental 3-part persona for a Skill Pack (approval required)")
    p.add_argument("--pack", required=True)
    p.add_argument("--packs-file")
    p.add_argument("--registry")
    p.add_argument("--agents-dir", default=str(DEFAULT_AGENTS_DIR))
    p.add_argument("--threshold", type=float, default=0.2)
    p.add_argument("--force", action="store_true", help="draft even if eligibility checks fail")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_synthesize_persona)

    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except MapperError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
