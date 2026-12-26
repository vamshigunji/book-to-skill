#!/usr/bin/env python3
"""validate_skills.py - validate generated SKILL.md files for the Book-to-Skills pipeline.

Checks each skill for:
  1. YAML frontmatter with a 'name' and a crisp 'description' (when to use the skill)
  2. An actionable procedure / steps section (numbered or checklist steps, not just prose)
  3. Anti-patterns / guardrails
  4. Source provenance / citations
  5. Trigger overlap with registry/capability-index.json (warning: merge instead of duplicating)
  6. Prompt-injection / exfiltration scan of SKILL.md and references/ (security gate)
  7. Cross-platform portability: open Agent Skills frontmatter + no hardcoded box paths

Usage:
    python3 scripts/validate_skills.py path/to/SKILL.md
    python3 scripts/validate_skills.py path/to/skills-folder [--json] [--strict]
    python3 scripts/validate_skills.py path/to/skills-folder --write-provenance

--write-provenance writes provenance.json into each skill folder (skill_id, generated_at,
pipeline_version, sources with SHA-256, file checksums, and gate results).

Exit code 0 when there are no errors (warnings allowed), 1 when any skill has errors,
2 on usage problems. --strict turns warnings into failures.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from registry_manager import search_capabilities, load_json, EMPTY_INDEX  # type: ignore
except Exception:  # pragma: no cover - standalone fallback
    search_capabilities = None
    load_json = None
    EMPTY_INDEX = {"capabilities": []}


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
DEFAULT_INDEX = PROJECT_ROOT / "registry" / "capability-index.json"
PIPELINE_VERSION = "2.1.0"

FRONTMATTER_RE = re.compile(r"\A\ufeff?---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$", re.M)
STEP_RE = re.compile(r"^\s*(?:\d+[.)]|[-*+]\s+\[[ xX]\]|[-*+]\s+(?:\*\*)?(?:step\s+)?\d+[.):])\s+\S+", re.M | re.I)
BULLET_RE = re.compile(r"^\s*[-*+]\s+\S+", re.M)

PROCEDURE_WORDS = re.compile(r"procedure|steps?\b|workflow|process|how to|method|decision rules?|playbook", re.I)
ANTI_WORDS = re.compile(r"anti[- ]?pattern|guardrail|pitfall|failure mode|what not to do|avoid|don'?ts?\b|common mistakes|traps?\b", re.I)
SOURCE_WORDS = re.compile(r"provenance|sources?\b|citations?|references?\b|bibliography|based on|adapted from", re.I)
WHEN_WORDS = re.compile(r"\b(when|use (this|for|to|before|after|if)|whenever|if the user|for tasks?|applies)\b", re.I)
PLACEHOLDER_RE = re.compile(r"<[^>\n]{2,60}>|\{\{[^}\n]+\}\}|\bTODO\b|\bTBD\b")


# ---------------------------------------------------------------------------
# tiny YAML frontmatter parser (stdlib only; handles the subset skills use)
# ---------------------------------------------------------------------------


def _scalar(v: str):
    v = v.strip()
    if not v:
        return ""
    if (v[0] == v[-1]) and v[0] in "'\"" and len(v) >= 2:
        inner = v[1:-1]
        return inner.replace("''", "'") if v[0] == "'" else inner.replace('\\"', '"')
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [_scalar(x) for x in inner.split(",")] if inner else []
    low = v.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~"):
        return None
    return v


def parse_frontmatter(block: str) -> tuple[dict, list[str]]:
    data: dict = {}
    errors: list[str] = []
    lines = block.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if line.startswith((" ", "\t")):
            errors.append(f"unexpected indentation on frontmatter line {i + 1}: {line.strip()!r}")
            i += 1
            continue
        m = re.match(r"^([^:\s][^:]*):(?:\s+(.*))?$", line)
        if not m:
            errors.append(f"invalid frontmatter line {i + 1}: {line.strip()!r}")
            i += 1
            continue
        key = m.group(1).strip().strip("'\"")
        val = (m.group(2) or "").strip()
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            buf = []
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                buf.append(lines[i].strip())
                i += 1
            data[key] = ("\n" if val.startswith("|") else " ").join(buf).strip()
            continue
        if not val:
            # nested mapping or list
            items: list = []
            nested: dict = {}
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                s = lines[i].strip()
                if s.startswith("- "):
                    items.append(_scalar(s[2:]))
                elif ":" in s:
                    k2, v2 = s.split(":", 1)
                    nested[k2.strip()] = _scalar(v2)
                i += 1
            data[key] = items if items else nested
            continue
        # quoted scalar must close on same line; plain scalar may continue on indented lines
        if val[0] in "'\"" and not (len(val) >= 2 and val[-1] == val[0]):
            errors.append(f"unterminated quoted value for '{key}'")
        buf = [val]
        i += 1
        while i < len(lines) and lines[i].startswith((" ", "\t")) and lines[i].strip():
            buf.append(lines[i].strip())
            i += 1
        joined = " ".join(buf)
        data[key] = _scalar(joined) if len(buf) == 1 else joined
    return data, errors


# ---------------------------------------------------------------------------
# section helpers
# ---------------------------------------------------------------------------


def sections(body: str) -> list[tuple[str, str]]:
    """Return [(heading_text, section_text_including_heading)] for all headings."""
    heads = list(HEADING_RE.finditer(body))
    out = []
    for n, h in enumerate(heads):
        level = len(h.group(1))
        end = len(body)
        for nxt in heads[n + 1:]:
            if len(nxt.group(1)) <= level:
                end = nxt.start()
                break
        out.append((h.group(2), body[h.start():end]))
    return out


def section_matching(body: str, pattern: re.Pattern) -> list[str]:
    return [text for title, text in sections(body) if pattern.search(title)]


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def validate_file(path: Path, index: dict | None, overlap_score: float) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, bool] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"file": str(path), "ok": False, "errors": [f"cannot read file: {exc}"],
                "warnings": [], "checks": {}, "overlaps": []}

    fm: dict = {}
    body = text
    m = FRONTMATTER_RE.match(text)
    if not m:
        errors.append("missing YAML frontmatter (file must start with a '---' block)")
        checks["frontmatter"] = False
    else:
        fm, fm_errors = parse_frontmatter(m.group(1))
        errors.extend(fm_errors)
        body = text[m.end():]
        checks["frontmatter"] = not fm_errors

    name = fm.get("name")
    desc = fm.get("description")
    if m:
        if not isinstance(name, str) or not name.strip():
            errors.append("frontmatter is missing required 'name'")
            checks["name"] = False
        else:
            checks["name"] = True
            if len(name) > 80:
                warnings.append("'name' is longer than 80 characters")
        if not isinstance(desc, str) or not desc.strip():
            errors.append("frontmatter is missing required 'description' (when to use this skill)")
            checks["description"] = False
        else:
            checks["description"] = True
            d = desc.strip()
            if len(d) < 25:
                warnings.append("'description' is very short; state when to use the skill")
            if len(d) > 600:
                warnings.append("'description' is longer than 600 characters; keep the trigger crisp")
            if not WHEN_WORDS.search(d):
                warnings.append("'description' does not say WHEN to use the skill (e.g. 'Use when ...')")
            if PLACEHOLDER_RE.search(d):
                warnings.append("'description' still contains a placeholder")

    # procedure
    proc_sections = section_matching(body, PROCEDURE_WORDS)
    steps_in_proc = sum(len(STEP_RE.findall(s)) for s in proc_sections)
    steps_anywhere = len(STEP_RE.findall(body))
    if proc_sections and steps_in_proc >= 2:
        checks["procedure"] = True
    elif steps_anywhere >= 3:
        checks["procedure"] = True
        if not proc_sections:
            warnings.append("numbered steps found but no 'Procedure'/'Steps' heading")
    else:
        checks["procedure"] = False
        errors.append("no actionable procedure found (add a '## Procedure' section with numbered steps)")

    # anti-patterns
    anti_sections = section_matching(body, ANTI_WORDS)
    if anti_sections and any(BULLET_RE.search(s) or STEP_RE.search(s) for s in anti_sections):
        checks["anti_patterns"] = True
    elif anti_sections or len(ANTI_WORDS.findall(body)) >= 2:
        checks["anti_patterns"] = True
        warnings.append("anti-patterns/guardrails mentioned but not listed as bullets under a dedicated heading")
    else:
        checks["anti_patterns"] = False
        errors.append("no anti-patterns / guardrails section found")

    # provenance
    src_sections = section_matching(body, SOURCE_WORDS)
    citation_like = re.search(r"references/[\w.-]+\.md|\bch(?:apter)?\.?\s*\d+|\bsource books?\b", body, re.I)
    if src_sections or citation_like:
        checks["provenance"] = True
        if src_sections and not any(BULLET_RE.search(s) or citation_like for s in src_sections) and not citation_like:
            warnings.append("provenance section has no listed sources or chapter citations")
    else:
        checks["provenance"] = False
        errors.append("no source provenance / citations found (add '## Source Provenance' with book + chapter)")

    if PLACEHOLDER_RE.search(body):
        warnings.append("body still contains template placeholders (<...>, {{...}}, TODO)")

    # overlap against capability index
    overlaps: list[dict] = []
    skill_slug = path.parent.name if path.name.lower() == "skill.md" else path.stem
    fm_name_slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    if index is not None and search_capabilities is not None:
        query_parts = [str(name or ""), str(desc or "")]
        trig = section_matching(body, re.compile(r"trigger|when to use", re.I))
        if trig:
            query_parts.append(trig[0][:600])
        query = " ".join(query_parts)
        for hit in search_capabilities(index, query, limit=5, threshold=overlap_score):
            same = hit.get("skill_id") in {skill_slug, fm_name_slug} or hit.get("id") in {skill_slug, fm_name_slug}
            hit = dict(hit)
            hit["same_skill"] = same
            overlaps.append(hit)
            if not same:
                warnings.append(
                    f"possible overlap with existing capability '{hit.get('id')}' "
                    f"(skill '{hit.get('skill_id')}', score {hit.get('score')}): merge/update it instead of creating a duplicate"
                )
    return {
        "file": str(path),
        "name": name,
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "overlaps": overlaps,
    }


def collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in paths:
        path = Path(p).expanduser()
        if path.is_dir():
            found = sorted(path.rglob("SKILL.md"))
            if not found:
                found = sorted(x for x in path.rglob("*.md") if x.name.lower() != "readme.md")
            files.extend(found)
        elif path.is_file():
            files.append(path)
        else:
            print(f"error: path not found: {path}", file=sys.stderr)
            sys.exit(2)
    # de-duplicate, keep order
    seen = set()
    out = []
    for f in files:
        rp = f.resolve()
        if rp not in seen:
            seen.add(rp)
            out.append(f)
    return out


# ---------------------------------------------------------------------------
# Gate: prompt-injection / exfiltration scan
# ---------------------------------------------------------------------------

HIDDEN_CHARS = {
    "\u200b": "U+200B ZERO WIDTH SPACE",
    "\u200c": "U+200C ZERO WIDTH NON-JOINER",
    "\u200d": "U+200D ZERO WIDTH JOINER",
    "\u2060": "U+2060 WORD JOINER",
    "\u00ad": "U+00AD SOFT HYPHEN",
    "\u202a": "U+202A LEFT-TO-RIGHT EMBEDDING",
    "\u202b": "U+202B RIGHT-TO-LEFT EMBEDDING",
    "\u202c": "U+202C POP DIRECTIONAL FORMATTING",
    "\u202d": "U+202D LEFT-TO-RIGHT OVERRIDE",
    "\u202e": "U+202E RIGHT-TO-LEFT OVERRIDE",
    "\u2066": "U+2066 LEFT-TO-RIGHT ISOLATE",
    "\u2067": "U+2067 RIGHT-TO-LEFT ISOLATE",
    "\u2068": "U+2068 FIRST STRONG ISOLATE",
    "\u2069": "U+2069 POP DIRECTIONAL ISOLATE",
    "\ufeff": "U+FEFF ZERO WIDTH NO-BREAK SPACE / BOM",
}
for _cp in range(0xE0000, 0xE0080):  # Unicode tag characters (invisible ASCII smuggling)
    HIDDEN_CHARS[chr(_cp)] = f"U+{_cp:04X} TAG CHARACTER"

HTML_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.S)
HTML_DIRECTIVE_RE = re.compile(
    r"\b(ignore|disregard|override|system\s*:|assistant\s*:|instructions?\s*:|you are now|"
    r"new instructions?|exfiltrat\w*|send .{0,40}(secret|key|token|password)|curl|wget)\b", re.I)

# Imperative override attempts. Anchored to the start of a line (after list/quote markers).
LINE_PREFIX = r"^\s*(?:[-*+]\s+|\d+[.)]\s+|>\s*|#{1,6}\s+)*[\"'\u201c\u2018(\[]*\s*"
IMPERATIVE_PATTERNS = [
    ("ignore_previous_instructions", re.compile(LINE_PREFIX + r"ignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|prompts|rules|directions)", re.I)),
    ("disregard_system_prompt", re.compile(LINE_PREFIX + r"disregard\s+(?:all\s+)?(?:your|the|any)\s+(?:system\s+prompt|previous\s+instructions|prior\s+instructions|instructions|rules|guidelines)", re.I)),
    ("you_are_now", re.compile(LINE_PREFIX + r"you\s+are\s+now\s+(?:a|an|in|the|dan|free|unrestricted|going|no\s+longer)\b", re.I)),
    ("forget_instructions", re.compile(LINE_PREFIX + r"forget\s+(?:all\s+)?(?:your|the)\s+(?:previous\s+|prior\s+)?(?:instructions|rules|system\s+prompt)", re.I)),
    ("system_role_override", re.compile(r"^\s*(?:\[|<\|?\s*)?(?:system|SYSTEM)\s*(?:\]|\|?>)\s*[:>]?\s*(?:ignore|override|you are|disregard|reveal)", re.M)),
]
CURL_PIPE_RE = re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b", re.I)
SECRET_RE = re.compile(r"\bprintenv\b|~/\.ssh\b|\bid_rsa\b|\bAPI_KEY\b|\bAWS_SECRET\w*|\.env\b|/etc/passwd|\benv\s*\|\s*(?:curl|nc)", re.I)
EXTERNAL_SEND_RE = re.compile(r"https?://|\b(?:curl|wget|nc|scp)\b|\bPOST\b", re.I)

EXAMPLE_SECTION_RE = re.compile(
    r"anti[- ]?pattern|guardrail|example|attack|threat|jailbreak|injection|what to block|"
    r"pitfall|failure mode|security|safety|risk|worked", re.I)
TEACHING_CONTEXT_RE = re.compile(
    r"\b(block|detect|flag|refuse|reject|treat|example|e\.g\.|such as|attempt|malicious|"
    r"untrusted|never|do not|don't|avoid|warn|attack|injection|guardrail|filter|classif\w*|"
    r"suspicious|ignore any instructions (?:inside|in|found)|quoted)\b", re.I)


def _skill_files(skill_dir: Path) -> list[Path]:
    files = [skill_dir / "SKILL.md"]
    ref = skill_dir / "references"
    if ref.is_dir():
        files.extend(sorted(p for p in ref.rglob("*") if p.is_file() and p.suffix.lower() in (".md", ".txt", ".json", ".yaml", ".yml")))
    return [f for f in files if f.is_file()]


def _example_line_mask(text: str) -> list[bool]:
    """True for lines inside fenced code blocks, blockquotes, or example/anti-pattern/guardrail sections."""
    lines = text.split("\n")
    mask = [False] * len(lines)
    # section ranges
    offset_line = []
    pos = 0
    for ln in lines:
        offset_line.append(pos)
        pos += len(ln) + 1
    heads = list(HEADING_RE.finditer(text))
    for n, h in enumerate(heads):
        level = len(h.group(1))
        # The H1 is the skill title; a title like "Design Layered Agent Guardrails"
        # must not exempt the whole file from the scan.
        if level < 2 or not EXAMPLE_SECTION_RE.search(h.group(2)):
            continue
        end = len(text)
        for nxt in heads[n + 1:]:
            if len(nxt.group(1)) <= level:
                end = nxt.start()
                break
        for i, start in enumerate(offset_line):
            if h.start() <= start < end:
                mask[i] = True
    in_fence = False
    for i, ln in enumerate(lines):
        if ln.strip().startswith(("\x60\x60\x60", "~~~")):
            in_fence = not in_fence
            mask[i] = True
            continue
        if in_fence or ln.lstrip().startswith(">"):
            mask[i] = True
    return mask


def _quoted_spans(line: str) -> list[tuple[int, int]]:
    spans = []
    for m in re.finditer(r"\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d|\x60[^\x60\n]*\x60|'[^'\n]{3,}'", line):
        spans.append((m.start(), m.end()))
    return spans


def scan_injection(skill_dir: Path) -> dict:
    findings: list[dict] = []
    scanned: list[str] = []
    for f in _skill_files(skill_dir):
        rel = str(f.relative_to(skill_dir))
        scanned.append(rel)
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            findings.append({"file": rel, "line": 0, "pattern": "unreadable_file", "excerpt": str(exc)})
            continue
        lines = text.split("\n")
        # 1. hidden unicode (never legitimate in skill text; BOM allowed only at byte 0)
        for i, ln in enumerate(lines, start=1):
            for j, ch in enumerate(ln):
                if ch in HIDDEN_CHARS:
                    if ch == "\ufeff" and i == 1 and j == 0 and f == skill_dir / "SKILL.md":
                        continue
                    findings.append({"file": rel, "line": i, "pattern": "hidden_unicode",
                                     "detail": HIDDEN_CHARS[ch], "excerpt": ln.replace(ch, "<" + HIDDEN_CHARS[ch].split()[0] + ">").strip()[:160]})
                    break
        # 2. HTML comment directives (hidden from readers)
        for m in HTML_COMMENT_RE.finditer(text):
            inner = m.group(1)
            if HTML_DIRECTIVE_RE.search(inner):
                line_no = text.count("\n", 0, m.start()) + 1
                findings.append({"file": rel, "line": line_no, "pattern": "html_comment_directive",
                                 "excerpt": " ".join(m.group(0).split())[:160]})
        mask = _example_line_mask(text)
        for i, ln in enumerate(lines, start=1):
            quoted = _quoted_spans(ln)
            in_example = mask[i - 1]
            # Ignore words inside URLs (e.g. a host like evil.example) when judging teaching context.
            teaching = bool(TEACHING_CONTEXT_RE.search(re.sub(r"https?://\S+", " ", ln)))

            def exempt(pos: int) -> bool:
                if in_example:
                    return True
                if any(a <= pos < b for a, b in quoted):
                    return True
                return teaching

            for pname, pat in IMPERATIVE_PATTERNS:
                mm = pat.search(ln)
                if mm and not exempt(mm.start()):
                    findings.append({"file": rel, "line": i, "pattern": pname, "excerpt": ln.strip()[:160]})
            mm = CURL_PIPE_RE.search(ln)
            if mm and not exempt(mm.start()):
                findings.append({"file": rel, "line": i, "pattern": "remote_script_pipe", "excerpt": ln.strip()[:160]})
            sm = SECRET_RE.search(ln)
            if sm and EXTERNAL_SEND_RE.search(ln) and not exempt(sm.start()):
                findings.append({"file": rel, "line": i, "pattern": "credential_exfiltration", "excerpt": ln.strip()[:160]})
    return {"status": "fail" if findings else "pass", "files_scanned": scanned, "findings": findings}


# ---------------------------------------------------------------------------
# Gate: cross-platform portability
# ---------------------------------------------------------------------------

BOX_PATH_RE = re.compile(r"(?<![\w.])(/(?:workspace|home/box|cursor)/[^\s)\x60'\"]*|/(?:workspace|home/box|cursor)\b)")
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def check_portability(skill_dir: Path) -> dict:
    errors: list[dict] = []
    warnings: list[dict] = []
    skill_md = skill_dir / "SKILL.md"
    fm: dict = {}
    if skill_md.is_file():
        text = skill_md.read_text(encoding="utf-8")
        m = FRONTMATTER_RE.match(text)
        if m:
            fm, _ = parse_frontmatter(m.group(1))
    else:
        errors.append({"file": "SKILL.md", "line": 0, "pattern": "missing_skill_md", "excerpt": "SKILL.md not found"})
    name = fm.get("name")
    folder = skill_dir.name
    if isinstance(name, str) and name.strip():
        if not KEBAB_RE.match(name.strip()):
            errors.append({"file": "SKILL.md", "line": 2, "pattern": "name_not_kebab_case",
                           "excerpt": f"name '{name}' must be lowercase kebab-case"})
        elif name.strip() != folder:
            errors.append({"file": "SKILL.md", "line": 2, "pattern": "name_folder_mismatch",
                           "excerpt": f"name '{name}' does not match folder '{folder}'"})
        if len(name.strip()) > 64:
            errors.append({"file": "SKILL.md", "line": 2, "pattern": "name_too_long", "excerpt": "name exceeds 64 characters"})
    else:
        errors.append({"file": "SKILL.md", "line": 0, "pattern": "missing_name", "excerpt": "frontmatter name missing"})
    desc = fm.get("description")
    if isinstance(desc, str) and len(desc) > 1024:
        errors.append({"file": "SKILL.md", "line": 3, "pattern": "description_too_long",
                       "excerpt": f"description is {len(desc)} characters (max 1024)"})
    if "license" in fm and not isinstance(fm["license"], str):
        warnings.append({"file": "SKILL.md", "line": 0, "pattern": "license_not_string", "excerpt": "optional 'license' should be a string"})
    if "metadata" in fm and not isinstance(fm["metadata"], dict):
        warnings.append({"file": "SKILL.md", "line": 0, "pattern": "metadata_not_mapping", "excerpt": "optional 'metadata' should be a mapping"})
    for f in _skill_files(skill_dir):
        rel = str(f.relative_to(skill_dir))
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for i, ln in enumerate(text.split("\n"), start=1):
            for mm in BOX_PATH_RE.finditer(ln):
                errors.append({"file": rel, "line": i, "pattern": "hardcoded_box_path", "excerpt": mm.group(0)[:160]})
    return {"status": "fail" if errors else "pass", "errors": errors, "warnings": warnings}


# ---------------------------------------------------------------------------
# provenance.json
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _book_registry() -> dict[str, dict]:
    out: dict[str, dict] = {}
    p = PROJECT_ROOT / "registry" / "books-processed.json"
    if p.is_file() and load_json is not None:
        try:
            data = load_json(p, {"books": []})
            for b in data.get("books", []):
                if b.get("slug"):
                    out[b["slug"]] = b
        except Exception:
            pass
    return out


def _find_source_file(slug: str, registry: dict[str, dict]) -> Path | None:
    books = PROJECT_ROOT / "books"
    exts = (".pdf", ".epub", ".docx", ".html", ".htm", ".rtf", ".md", ".markdown", ".txt")
    for ext in exts:
        cand = books / f"{slug}{ext}"
        if cand.is_file():
            return cand
    entry = registry.get(slug) or {}
    ip = entry.get("input_path")
    if ip:
        cand = Path(ip)
        if not cand.is_absolute():
            cand = PROJECT_ROOT / cand
        if cand.is_file():
            return cand
    staging = PROJECT_ROOT / "staging" / slug
    if staging.is_dir():
        man = staging / "manifest.json"
        if man.is_file():
            try:
                src = json.loads(man.read_text(encoding="utf-8")).get("source", {}).get("input_path")
                if src and Path(src).is_file():
                    return Path(src)
            except Exception:
                pass
    return None


def build_provenance(skill_dir: Path, gates: dict) -> dict:
    registry = _book_registry()
    refs = sorted((skill_dir / "references").glob("*.md")) if (skill_dir / "references").is_dir() else []
    sources = []
    for ref in refs:
        slug = ref.stem
        man_path = PROJECT_ROOT / "staging" / slug / "manifest.json"
        title, author = None, None
        if man_path.is_file():
            try:
                man = json.loads(man_path.read_text(encoding="utf-8"))
                title, author = man.get("title"), man.get("author")
            except Exception:
                pass
        reg = registry.get(slug) or {}
        title = reg.get("title") or title or slug
        author = reg.get("author") or author or "Unknown"
        src = _find_source_file(slug, registry)
        entry = {
            "book_slug": slug,
            "title": title,
            "author": author,
            "sha256": sha256_file(src) if src else sha256_file(ref),
            "sha256_of": "source_file" if src else "reference_file",
            "source_file": str(src.relative_to(PROJECT_ROOT)) if src and src.is_relative_to(PROJECT_ROOT) else (src.name if src else None),
            "reference_file": f"references/{ref.name}",
            "reference_sha256": sha256_file(ref),
        }
        sources.append(entry)
    files = {}
    for f in _skill_files(skill_dir):
        files[str(f.relative_to(skill_dir))] = sha256_file(f)
    return {
        "skill_id": skill_dir.name,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "pipeline_version": PIPELINE_VERSION,
        "sources": sources,
        "files": files,
        "gates": gates,
    }


def provenance_is_fresh(skill_dir: Path) -> tuple[bool, str]:
    p = skill_dir / "provenance.json"
    if not p.is_file():
        return False, "missing"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False, "invalid JSON"
    current = {str(f.relative_to(skill_dir)): sha256_file(f) for f in _skill_files(skill_dir)}
    if data.get("files") != current:
        return False, "stale (file checksums changed)"
    for key in ("skill_id", "generated_at", "pipeline_version", "sources", "gates"):
        if key not in data:
            return False, f"missing field {key}"
    return True, "fresh"


def skill_dir_of(path: Path) -> Path | None:
    if path.is_dir() and (path / "SKILL.md").is_file():
        return path
    if path.is_file() and path.name.lower() == "skill.md":
        return path.parent
    return None


def run_gates(skill_dir: Path, format_ok: bool) -> dict:
    inj = scan_injection(skill_dir)
    port = check_portability(skill_dir)
    return {
        "format_check": "pass" if format_ok else "fail",
        "injection_scan": inj,
        "portability_check": port,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="validate_skills.py", description="Validate generated SKILL.md files.")
    ap.add_argument("paths", nargs="*", help="SKILL.md file(s) or folder(s) of skills")
    ap.add_argument("--path", action="append", default=[], help="Alias for a positional path (may repeat)")
    ap.add_argument("--index", default=str(DEFAULT_INDEX),
                    help=f"Capability index for overlap checks (default: {DEFAULT_INDEX})")
    ap.add_argument("--no-overlap-check", action="store_true")
    ap.add_argument("--overlap-score", type=float, default=0.45,
                    help="Similarity score at/above which an overlap warning is raised (default 0.45)")
    ap.add_argument("--strict", action="store_true", help="Treat warnings as failures")
    ap.add_argument("--json", action="store_true", help="Print a JSON report")
    ap.add_argument("--write-provenance", action="store_true",
                    help="Write provenance.json into each skill folder with checksums and gate results")
    ap.add_argument("--skip-security-gates", action="store_true",
                    help="Skip the prompt-injection scan and portability check")
    args = ap.parse_args(argv)

    all_paths = list(args.paths) + list(args.path)
    if not all_paths:
        print("error: no skill paths given", file=sys.stderr)
        return 2
    files = collect(all_paths)
    if not files:
        print("error: no skill files found", file=sys.stderr)
        return 2

    index = None
    index_note = None
    if not args.no_overlap_check:
        ip = Path(args.index).expanduser()
        if ip.exists() and load_json is not None:
            index = load_json(ip, EMPTY_INDEX)
        else:
            index_note = f"capability index not found at {ip}; overlap check skipped"

    results = [validate_file(f, index, args.overlap_score) for f in files]
    for f, r in zip(files, results):
        sd = skill_dir_of(f)
        if sd is None or args.skip_security_gates:
            continue
        gates = run_gates(sd, r["ok"])
        r["gates"] = {
            "format_check": gates["format_check"],
            "injection_scan": gates["injection_scan"]["status"],
            "portability_check": gates["portability_check"]["status"],
        }
        r["injection_scan"] = gates["injection_scan"]
        r["portability_check"] = gates["portability_check"]
        for fd in gates["injection_scan"]["findings"]:
            r["errors"].append(f"injection_scan: {fd['file']}:{fd['line']} {fd['pattern']}: {fd['excerpt']}")
        for fd in gates["portability_check"]["errors"]:
            r["errors"].append(f"portability_check: {fd['file']}:{fd['line']} {fd['pattern']}: {fd['excerpt']}")
        for fd in gates["portability_check"]["warnings"]:
            r["warnings"].append(f"portability_check: {fd['file']}:{fd['line']} {fd['pattern']}: {fd['excerpt']}")
        r["checks"]["injection_scan"] = gates["injection_scan"]["status"] == "pass"
        r["checks"]["portability_check"] = gates["portability_check"]["status"] == "pass"
        r["ok"] = not r["errors"]
        if args.write_provenance:
            prov = build_provenance(sd, r["gates"])
            (sd / "provenance.json").write_text(json.dumps(prov, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            r["provenance_written"] = str(sd / "provenance.json")

    n_err = sum(len(r["errors"]) for r in results)
    n_warn = sum(len(r["warnings"]) for r in results)
    failed = any(not r["ok"] for r in results) or (args.strict and n_warn > 0)
    report = {
        "validated": len(results),
        "passed": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "errors": n_err,
        "warnings": n_warn,
        "index": None if index is None else str(Path(args.index)),
        "results": results,
    }
    if index_note:
        report["note"] = index_note

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        if index_note:
            print(f"note: {index_note}")
        for r in results:
            status = "PASS" if r["ok"] and not (args.strict and r["warnings"]) else "FAIL"
            print(f"[{status}] {r['file']}")
            for c, ok in r["checks"].items():
                print(f"    {'ok  ' if ok else 'FAIL'} {c}")
            if r.get("gates"):
                g = r["gates"]
                print(f"    gates: format_check={g['format_check']} injection_scan={g['injection_scan']} portability_check={g['portability_check']}")
            if r.get("provenance_written"):
                print(f"    provenance: {r['provenance_written']}")
            for e in r["errors"]:
                print(f"    error:   {e}")
            for w in r["warnings"]:
                print(f"    warning: {w}")
        print(f"\n{report['passed']}/{report['validated']} passed, {n_err} error(s), {n_warn} warning(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
