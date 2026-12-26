#!/usr/bin/env python3
"""export_skill.py - export Book-to-Skills skills as portable open Agent Skills.

Validates format + prompt-injection scan + portability, refreshes provenance.json,
then writes a clean standalone folder (--out-dir) and/or a .zip (--zip) that drops
into ~/.claude/skills/, .agents/skills/, Codex, Copilot CLI, Gemini CLI, OpenCode,
or the Grok Bot shared library.

Usage:
    python3 scripts/export_skill.py library/design-agent-orchestration --out-dir dist-skills --zip
    python3 scripts/export_skill.py --all --out-dir /tmp/exported --zip

Exit code 0 when every requested skill exported, 1 when any skill failed a gate, 2 on usage errors.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_skills as vs  # noqa: E402

DEFAULT_LIBRARY = vs.PROJECT_ROOT / "library"
EXPORT_NAMES = {"SKILL.md", "provenance.json"}


def skill_dirs(args) -> list[Path]:
    dirs: list[Path] = []
    if args.all:
        lib = Path(args.library).expanduser()
        if not lib.is_dir():
            print(f"error: library not found: {lib}", file=sys.stderr)
            sys.exit(2)
        dirs.extend(sorted(p for p in lib.iterdir() if p.is_dir() and (p / "SKILL.md").is_file()))
    for raw in args.skills:
        p = Path(raw).expanduser()
        if p.is_file() and p.name.lower() == "skill.md":
            p = p.parent
        if p.is_dir() and (p / "SKILL.md").is_file():
            dirs.append(p)
        elif p.is_dir():
            dirs.extend(sorted(c for c in p.iterdir() if c.is_dir() and (c / "SKILL.md").is_file()))
        else:
            print(f"error: not a skill folder: {raw}", file=sys.stderr)
            sys.exit(2)
    seen, out = set(), []
    for d in dirs:
        r = d.resolve()
        if r not in seen:
            seen.add(r)
            out.append(d)
    return out


def copy_skill(src: Path, dest: Path) -> list[str]:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    copied = []
    for f in sorted(src.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(src)
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        if len(rel.parts) == 1 and rel.name not in EXPORT_NAMES:
            continue
        if rel.parts[0] not in ("references", "scripts", "assets") and len(rel.parts) > 1:
            # keep references/, scripts/, assets/; skip other nested folders (state, caches)
            if rel.parts[0] != "references":
                continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, target)
        copied.append(str(rel))
    return copied


def zip_dir(folder: Path, zip_path: Path) -> None:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                zf.write(f, arcname=str(Path(folder.name) / f.relative_to(folder)))


def install_lines(name: str, location: str) -> list[str]:
    return [
        f"Claude Code:  mkdir -p ~/.claude/skills && cp -R {location} ~/.claude/skills/   # loads {name} from ~/.claude/skills/{name}/SKILL.md",
        f"Codex:        mkdir -p ~/.agents/skills && cp -R {location} ~/.agents/skills/   # or unzip {name}.zip into ~/.agents/skills/",
        f"Copilot CLI:  mkdir -p ~/.copilot/skills && cp -R {location} ~/.copilot/skills/   # project scope: .github/skills/{name}/",
        f"Grok Bot:     publish {location} to the shared skill library (UpdateSkill, scope user) or copy it into the skills folder",
    ]


def export_one(src: Path, out_dir: Path | None, make_zip: bool, zip_dir_path: Path | None) -> dict:
    result = vs.validate_file(src / "SKILL.md", None, 0.45)
    gates = vs.run_gates(src, result["ok"])
    gate_summary = {
        "format_check": gates["format_check"],
        "injection_scan": gates["injection_scan"]["status"],
        "portability_check": gates["portability_check"]["status"],
    }
    problems = list(result["errors"])
    problems += [f"injection_scan: {f['file']}:{f['line']} {f['pattern']}: {f['excerpt']}" for f in gates["injection_scan"]["findings"]]
    problems += [f"portability_check: {f['file']}:{f['line']} {f['pattern']}: {f['excerpt']}" for f in gates["portability_check"]["errors"]]
    fresh, fresh_note = vs.provenance_is_fresh(src)
    report = {"skill": src.name, "source": str(src), "gates": gate_summary,
              "provenance_before": fresh_note, "warnings": result["warnings"]}
    if problems or "fail" in gate_summary.values():
        report["exported"] = False
        report["problems"] = problems
        return report
    prov = vs.build_provenance(src, gate_summary)
    (src / "provenance.json").write_text(json.dumps(prov, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report["provenance_refreshed"] = not fresh
    outputs = []
    folder_out = None
    if out_dir is not None:
        folder_out = out_dir / src.name
        report["files"] = copy_skill(src, folder_out)
        outputs.append(str(folder_out))
    if make_zip:
        zbase = zip_dir_path or out_dir
        if zbase is None:
            zbase = src.parent
        zbase.mkdir(parents=True, exist_ok=True)
        staging = folder_out
        tmp_stage = None
        if staging is None:
            import tempfile
            tmp_stage = Path(tempfile.mkdtemp(prefix="export-skill-"))
            staging = tmp_stage / src.name
            report["files"] = copy_skill(src, staging)
        zp = zbase / f"{src.name}.zip"
        zip_dir(staging, zp)
        outputs.append(str(zp))
        if tmp_stage is not None:
            shutil.rmtree(tmp_stage)
    report["exported"] = True
    report["outputs"] = outputs
    loc = str(folder_out) if folder_out else (outputs[0] if outputs else str(src))
    report["install"] = install_lines(src.name, loc)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="export_skill.py", description="Export skills as portable open Agent Skills folders and zips.")
    ap.add_argument("skills", nargs="*", help="Skill folder(s), SKILL.md file(s), or a folder of skills")
    ap.add_argument("--all", action="store_true", help=f"Export every skill in the library (default {DEFAULT_LIBRARY})")
    ap.add_argument("--library", default=str(DEFAULT_LIBRARY), help="Library root used by --all")
    ap.add_argument("--out-dir", help="Write clean standalone skill folders here")
    ap.add_argument("--zip", action="store_true", help="Also write <skill>.zip archives")
    ap.add_argument("--zip-dir", help="Directory for zip archives (default: --out-dir)")
    ap.add_argument("--json", action="store_true", help="Print a JSON report")
    args = ap.parse_args(argv)
    if not args.all and not args.skills:
        print("error: give a skill folder or --all", file=sys.stderr)
        return 2
    if not args.out_dir and not args.zip:
        print("error: choose --out-dir and/or --zip", file=sys.stderr)
        return 2
    dirs = skill_dirs(args)
    if not dirs:
        print("error: no skills found", file=sys.stderr)
        return 2
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
    zip_dir_path = Path(args.zip_dir).expanduser() if args.zip_dir else None
    reports = [export_one(d, out_dir, args.zip, zip_dir_path) for d in dirs]
    failed = [r for r in reports if not r["exported"]]
    if args.json:
        print(json.dumps({"exported": len(reports) - len(failed), "failed": len(failed), "results": reports}, indent=2, ensure_ascii=False))
    else:
        for r in reports:
            if r["exported"]:
                print(f"[EXPORTED] {r['skill']}  gates: " + " ".join(f"{k}={v}" for k, v in r["gates"].items()))
                for o in r["outputs"]:
                    print(f"    -> {o}")
                for line in r["install"]:
                    print(f"    {line}")
            else:
                print(f"[BLOCKED]  {r['skill']}  gates: " + " ".join(f"{k}={v}" for k, v in r["gates"].items()))
                for p in r.get("problems", []):
                    print(f"    {p}")
        print(f"\n{len(reports) - len(failed)}/{len(reports)} exported, {len(failed)} blocked")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
