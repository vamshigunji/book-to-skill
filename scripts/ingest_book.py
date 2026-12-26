#!/usr/bin/env python3
"""ingest_book.py - Stage 1 of the Book-to-Skills pipeline.

Ingest a .pdf, .epub, .docx, .html/.htm, .rtf, .md or .txt book and write a staging folder:

    <staging-root>/<book-slug>/
        manifest.json          book metadata + detected chapters (triage_status="pending")
        toc.md                 clean table of contents for Stage 2 triage
        chapters/01-<slug>.md  one file per detected chapter, or overlapping
        chapters/02-<slug>.md  size-bounded chunks when no chapter markers exist

Dependencies: Python 3.9+ standard library. PDFs use pdftotext (poppler-utils)
when available, falling back to pypdf or PyMuPDF if either is installed.
PDF bookmarks/outlines are read with pypdf (preferred) or PyMuPDF when installed.
EPUB parsing uses zipfile + xml.etree + html.parser only.
DOCX parsing uses zipfile + xml.etree (word/document.xml, heading styles from
word/styles.xml). HTML uses html.parser. RTF uses a stdlib control-word stripper.

Scanned-PDF detection: before staging, per-page word counts are checked. A PDF with
>= 3 pages whose average is < 25 words/page, or where > 80% of pages have < 10 words,
or whose text looks like garbled OCR, aborts with exit code 3 and a JSON error on
stderr that includes an OCR hint (ocrmypdf input.pdf output.pdf), unless
--allow-low-text is passed. The result is recorded as manifest["scanned_pdf_check"].

PDF split order:
    1. Top-level PDF bookmarks/outlines (>= 2 usable entries) -> one section per
       bookmark with its real title and exact start_page / end_page.
    2. Otherwise heading-regex detection (chapter markers).
    3. If that yields <= 2 giant sections, size-bounded chunks, and the manifest
       gets needs_toc_fallback: true plus toc_preview_pages: [1..10] so the
       orchestrating agent reads the first pages for a printed table of contents.

total_words is always the word count of the extracted book text. Section
word_count values are unique (overlap between size chunks is reported separately
as overlap_words_included), so the section word counts sum to total_words.

Examples:
    python3 scripts/ingest_book.py --input /path/book.pdf
    python3 scripts/ingest_book.py --input notes.epub --title "My Notes" --author "A. Author"
    python3 scripts/ingest_book.py --input plain.txt --slug plain --chunk-words 4000 --json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import html
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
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
DEFAULT_STAGING = PROJECT_ROOT / "staging"
SUPPORTED = {".pdf", ".epub", ".docx", ".html", ".htm", ".rtf", ".md", ".markdown", ".txt", ".text"}
GENERATOR = "ingest_book.py/2.1.0"

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def slugify(text: str, max_len: int = 60) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(text) > max_len:
        text = text[:max_len].rsplit("-", 1)[0] or text[:max_len]
    return text.strip("-")


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def die(msg: str, code: int = 2) -> "None":
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------------------
# text extraction per format
# ---------------------------------------------------------------------------


def read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def extract_pdf(path: Path) -> tuple[str, dict, str]:
    meta: dict = {}
    if shutil.which("pdftotext"):
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(path), "-"],
            capture_output=True, check=False,
        )
        if proc.returncode == 0:
            text = proc.stdout.decode("utf-8", errors="replace")
            if shutil.which("pdfinfo"):
                info = subprocess.run(["pdfinfo", str(path)], capture_output=True, check=False)
                for line in info.stdout.decode("utf-8", errors="replace").splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        if k.strip() in ("Title", "Author"):
                            meta[k.strip().lower()] = v.strip()
            return text, meta, "pdftotext"
        err = proc.stderr.decode("utf-8", errors="replace").strip()
    else:
        err = "pdftotext not found"
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(path))
        text = "\n\f\n".join((p.extract_text() or "") for p in reader.pages)
        if reader.metadata:
            meta["title"] = str(reader.metadata.title or "")
            meta["author"] = str(reader.metadata.author or "")
        return text, meta, "pypdf"
    except ImportError:
        pass
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        text = "\n\f\n".join(page.get_text() for page in doc)
        meta["title"] = str((doc.metadata or {}).get("title") or "")
        meta["author"] = str((doc.metadata or {}).get("author") or "")
        return text, meta, "pymupdf"
    except ImportError:
        pass
    die(f"could not extract PDF text ({err}); install poppler-utils, pypdf or pymupdf")
    raise AssertionError  # unreachable


class _HTMLText(HTMLParser):
    """Convert XHTML/HTML to lightweight markdown-ish plain text."""

    BLOCK = {"p", "div", "section", "article", "li", "blockquote", "tr", "br", "hr",
             "ul", "ol", "table", "pre", "figure", "figcaption", "header", "footer", "nav"}
    SKIP = {"script", "style", "head", "svg", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0
        self.heading: str | None = None
        self.in_title = False
        self.title = ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n")
            self.heading = "#" * int(tag[1])
            self.parts.append(self.heading + " ")
        elif tag in self.BLOCK:
            self.parts.append("\n\n" if tag != "br" else "\n")
        elif tag == "li":
            self.parts.append("\n- ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.heading = None
            self.parts.append("\n\n")
        elif tag in self.BLOCK:
            self.parts.append("\n\n")

    def handle_startendtag(self, tag, attrs):
        if tag.lower() == "br" and not self.skip_depth:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.skip_depth:
            return
        self.parts.append(data)

    def text(self) -> str:
        out = "".join(self.parts).replace("\xa0", " ")
        out = re.sub(r"[ \t\r\f\v]+", " ", out)
        out = re.sub(r" *\n *", "\n", out)
        out = re.sub(r"\n{3,}", "\n\n", out)
        # drop empty headings
        out = re.sub(r"(?m)^#{1,6}\s*$\n?", "", out)
        return out.strip() + "\n"


def html_to_text(markup: str) -> tuple[str, str]:
    p = _HTMLText()
    try:
        p.feed(markup)
        p.close()
    except Exception:  # malformed markup: fall back to tag stripping
        stripped = re.sub(r"<[^>]+>", " ", markup)
        return html.unescape(stripped), ""
    return p.text(), p.title.strip()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_xml(data: bytes) -> ET.Element | None:
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        # strip DOCTYPE (may reference external DTD) and retry
        cleaned = re.sub(rb"<!DOCTYPE[^>\[]*(\[[^\]]*\])?[^>]*>", b"", data, flags=re.S)
        try:
            return ET.fromstring(cleaned)
        except ET.ParseError:
            return None


def extract_epub(path: Path) -> tuple[str, dict, str, list[dict]]:
    """Return (text, metadata, extractor, toc_entries).

    toc_entries: [{"title": str, "href": spine-relative file key}] from EPUB3 nav or NCX.
    Each spine document is emitted with an HTML comment marker so chapter
    detection can use the EPUB's own structure.
    """
    meta: dict = {}
    toc: list[dict] = []
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die(f"{path} is not a valid EPUB (bad zip archive)")
    with zf:
        names = set(zf.namelist())
        opf_path = None
        if "META-INF/container.xml" in names:
            root = _parse_xml(zf.read("META-INF/container.xml"))
            if root is not None:
                for el in root.iter():
                    if _local(el.tag) == "rootfile" and el.get("full-path"):
                        opf_path = el.get("full-path")
                        break
        if not opf_path:
            opfs = [n for n in names if n.lower().endswith(".opf")]
            opf_path = opfs[0] if opfs else None
        if not opf_path or opf_path not in names:
            die("EPUB has no OPF package document")
        opf = _parse_xml(zf.read(opf_path))
        if opf is None:
            die("EPUB OPF package document is not well-formed XML")
        opf_dir = posixpath.dirname(opf_path)

        manifest: dict[str, dict] = {}
        spine: list[str] = []
        ncx_id = None
        for el in opf.iter():
            ln = _local(el.tag)
            if ln == "title" and "title" not in meta and (el.text or "").strip():
                meta["title"] = el.text.strip()
            elif ln == "creator" and "author" not in meta and (el.text or "").strip():
                meta["author"] = el.text.strip()
            elif ln == "language" and "language" not in meta and (el.text or "").strip():
                meta["language"] = el.text.strip()
            elif ln == "item" and el.get("id") and el.get("href"):
                manifest[el.get("id")] = {
                    "href": el.get("href"),
                    "type": el.get("media-type", ""),
                    "props": el.get("properties", ""),
                }
            elif ln == "spine":
                ncx_id = el.get("toc")
                for ref in el:
                    if _local(ref.tag) == "itemref" and ref.get("idref"):
                        if ref.get("linear", "yes").lower() == "no":
                            continue
                        spine.append(ref.get("idref"))

        def resolve(base_dir: str, href: str) -> str:
            href = urllib.parse.unquote(href.split("#", 1)[0])
            return posixpath.normpath(posixpath.join(base_dir, href)) if href else ""

        # TOC: EPUB3 nav document first, then NCX
        nav_item = next((m for m in manifest.values() if "nav" in m["props"].split()), None)
        if nav_item:
            nav_path = resolve(opf_dir, nav_item["href"])
            if nav_path in names:
                nav_root = _parse_xml(zf.read(nav_path))
                nav_dir = posixpath.dirname(nav_path)
                if nav_root is not None:
                    navs = [n for n in nav_root.iter() if _local(n.tag) == "nav"]
                    chosen = None
                    for n in navs:
                        types = " ".join(v for k, v in n.attrib.items() if _local(k) == "type")
                        if "toc" in types:
                            chosen = n
                            break
                    if chosen is None and navs:
                        chosen = navs[0]
                    if chosen is not None:
                        for a in chosen.iter():
                            if _local(a.tag) == "a" and a.get("href"):
                                title = " ".join("".join(a.itertext()).split())
                                toc.append({"title": title, "href": resolve(nav_dir, a.get("href"))})
        if not toc:
            ncx_item = manifest.get(ncx_id) if ncx_id else None
            if ncx_item is None:
                ncx_item = next((m for m in manifest.values() if m["href"].lower().endswith(".ncx")), None)
            if ncx_item:
                ncx_path = resolve(opf_dir, ncx_item["href"])
                if ncx_path in names:
                    ncx = _parse_xml(zf.read(ncx_path))
                    ncx_dir = posixpath.dirname(ncx_path)
                    if ncx is not None:
                        for np in ncx.iter():
                            if _local(np.tag) != "navpoint":
                                continue
                            title, src = "", ""
                            for child in np:
                                if _local(child.tag) == "navlabel":
                                    title = " ".join("".join(child.itertext()).split())
                                elif _local(child.tag) == "content":
                                    src = child.get("src", "")
                            if src:
                                toc.append({"title": title, "href": resolve(ncx_dir, src)})

        pieces: list[str] = []
        order = spine or [k for k, m in manifest.items()
                          if "html" in m["type"] or m["href"].lower().endswith((".xhtml", ".html", ".htm"))]
        for idref in order:
            item = manifest.get(idref)
            if not item:
                continue
            fpath = resolve(opf_dir, item["href"])
            if fpath not in names:
                continue
            if not ("html" in item["type"] or fpath.lower().endswith((".xhtml", ".html", ".htm"))):
                continue
            markup = zf.read(fpath).decode("utf-8", errors="replace")
            text, doc_title = html_to_text(markup)
            if not text.strip():
                continue
            pieces.append(f"<!-- spine:{fpath} -->\n{text}")
    return "\n\n".join(pieces), meta, "epub-stdlib", toc




# ---------------------------------------------------------------------------
# DOCX / HTML / RTF extraction (stdlib only)
# ---------------------------------------------------------------------------

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_heading_level(style_id: str, style_names: dict[str, str], outline: str | None) -> int | None:
    """Return 1..6 for heading styles / outline levels, 0 for a Title style, else None."""
    candidates = [style_id or "", style_names.get(style_id or "", "")]
    for c in candidates:
        c2 = c.strip().lower().replace(" ", "").replace("_", "").replace("-", "")
        m = re.fullmatch(r"(?:heading|berschrift|titre|ttulo|titolo)(\d)", c2)
        if m:
            return int(m.group(1))
        if c2 in ("title", "booktitle"):
            return 0
    if outline is not None and outline.isdigit() and int(outline) <= 5:
        return int(outline) + 1
    return None


def extract_docx(path: Path) -> tuple[str, dict, str]:
    """Extract DOCX text as markdown-ish text; Heading 1/2/... styles become # / ## headings."""
    meta: dict = {}
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die(f"{path} is not a valid DOCX (bad zip archive)")
    with zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            die(f"{path} is not a valid DOCX (word/document.xml missing)")
        style_names: dict[str, str] = {}
        if "word/styles.xml" in names:
            sroot = _parse_xml(zf.read("word/styles.xml"))
            if sroot is not None:
                for st in sroot.iter(W_NS + "style"):
                    sid = st.get(W_NS + "styleId")
                    nm = st.find(W_NS + "name")
                    if sid and nm is not None:
                        style_names[sid] = nm.get(W_NS + "val", "")
        if "docProps/core.xml" in names:
            croot = _parse_xml(zf.read("docProps/core.xml"))
            if croot is not None:
                for el in croot.iter():
                    ln = _local(el.tag)
                    if ln == "title" and (el.text or "").strip():
                        meta["title"] = el.text.strip()
                    elif ln == "creator" and (el.text or "").strip():
                        meta["author"] = el.text.strip()
        root = _parse_xml(zf.read("word/document.xml"))
        if root is None:
            die(f"{path}: word/document.xml is not well-formed XML")
        body = root.find(W_NS + "body")
        if body is None:
            body = root
        out: list[str] = []
        for para in body.iter(W_NS + "p"):
            buf: list[str] = []
            for node in para.iter():
                ln = _local(node.tag)
                if ln == "t":
                    buf.append(node.text or "")
                elif ln == "tab":
                    buf.append(" ")
                elif ln in ("br", "cr"):
                    buf.append("\n")
                elif ln == "nobreakhyphen":
                    buf.append("-")
            text = "".join(buf).strip()
            if not text:
                continue
            style_id = ""
            outline = None
            ppr = para.find(W_NS + "pPr")
            if ppr is not None:
                ps = ppr.find(W_NS + "pStyle")
                if ps is not None:
                    style_id = ps.get(W_NS + "val", "")
                ol = ppr.find(W_NS + "outlineLvl")
                if ol is not None:
                    outline = ol.get(W_NS + "val")
            lvl = _docx_heading_level(style_id, style_names, outline)
            text = " ".join(text.split("\n"))
            if lvl == 0:
                out.append(f"# {text}")
            elif lvl is not None:
                out.append(f"{'#' * min(lvl, 6)} {text}")
            else:
                out.append(text)
    return "\n\n".join(out) + "\n", meta, "docx-stdlib"


def extract_html(path: Path) -> tuple[str, dict, str]:
    markup = read_text_file(path)
    text, title = html_to_text(markup)
    meta: dict = {}
    if title:
        meta["title"] = " ".join(title.split())
    m = re.search(r'<meta\s+[^>]*name=["\']author["\'][^>]*content=["\']([^"\']+)["\']', markup, re.I)
    if not m:
        m = re.search(r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']author["\']', markup, re.I)
    if m:
        meta["author"] = html.unescape(m.group(1)).strip()
    return text, meta, "html-stdlib"


_RTF_DESTINATIONS = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer",
    "headerl", "headerr", "headerf", "footerl", "footerr", "footerf", "footnote",
    "annotation", "comment", "themedata", "colorschememapping", "datastore", "latentstyles",
    "listtable", "listoverridetable", "rsidtbl", "generator", "xmlnstbl", "mmathpr",
    "filetbl", "revtbl", "pgdsctbl", "fldinst", "nonshppict", "shppict", "blipuid",
    "panose", "falt", "fname", "listtext", "pntext", "pntxta", "pntxtb", "upr", "ud",
    "passwordhash", "background", "shp", "shpinst", "do", "atrfstart", "atrfend",
}
_RTF_SPECIAL = {
    "par": "\n\n", "line": "\n", "sect": "\n\n", "page": "\n\n", "tab": "\t",
    "emdash": "\u2014", "endash": "\u2013", "bullet": "\u2022", "lquote": "\u2018",
    "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d", "emspace": " ",
    "enspace": " ", "qmspace": " ", "~": "\u00a0", "-": "", "_": "-",
}


def _rtf_info(rtf: str) -> dict:
    meta: dict = {}
    for key in ("title", "author"):
        m = re.search(r"\{\\" + key + r"\s?((?:[^{}]|\{[^{}]*\})*)\}", rtf)
        if m:
            val = re.sub(r"\\'[0-9a-fA-F]{2}", "", m.group(1))
            val = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", val).replace("{", "").replace("}", "")
            val = " ".join(val.split())
            if val:
                meta[key] = val
    return meta


def rtf_to_text(rtf: str) -> str:
    """Lightweight RTF -> text converter. Paragraphs with an outline level become markdown headings."""
    out: list[str] = []
    stack: list[dict] = [{"skip": False, "uc": 1}]
    i, n = 0, len(rtf)
    skip_fallback = 0
    para_outline: int | None = None
    para_start = 0
    heading_applied = False

    def cur() -> dict:
        return stack[-1]

    def emit(s: str) -> None:
        if not cur()["skip"]:
            out.append(s)

    def mark_heading() -> None:
        nonlocal heading_applied
        if para_outline is None or heading_applied or cur()["skip"]:
            return
        body = "".join(out[para_start:])
        if body.strip():
            lead = len(body) - len(body.lstrip())
            out[para_start:] = [body[:lead] + "#" * (min(para_outline, 5) + 1) + " ", body.lstrip()]
            heading_applied = True

    while i < n:
        ch = rtf[i]
        if ch == "{":
            stack.append(dict(cur()))
            i += 1
            continue
        if ch == "}":
            if len(stack) > 1:
                stack.pop()
            i += 1
            continue
        if ch in "\r\n":
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = rtf[i + 1]
            if nxt in "\\{}":
                if skip_fallback:
                    skip_fallback -= 1
                else:
                    emit(nxt)
                i += 2
                continue
            if nxt == "'":
                hexd = rtf[i + 2: i + 4]
                i += 4
                if skip_fallback:
                    skip_fallback -= 1
                    continue
                try:
                    emit(bytes([int(hexd, 16)]).decode("cp1252", errors="replace"))
                except ValueError:
                    pass
                continue
            if nxt == "*":
                cur()["skip"] = True
                i += 2
                continue
            if not nxt.isalpha():
                sym = nxt
                i += 2
                if sym in _RTF_SPECIAL:
                    if skip_fallback:
                        skip_fallback -= 1
                    else:
                        emit(_RTF_SPECIAL[sym])
                continue
            m = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?").match(rtf, i)
            word = m.group(1)
            param = m.group(2)
            i = m.end()
            wl = word.lower()
            if wl in _RTF_DESTINATIONS:
                cur()["skip"] = True
                continue
            if wl == "uc" and param is not None:
                cur()["uc"] = max(0, int(param))
                continue
            if wl == "u" and param is not None:
                code = int(param)
                if code < 0:
                    code += 65536
                try:
                    emit(chr(code))
                except ValueError:
                    pass
                skip_fallback = cur()["uc"]
                continue
            if wl == "bin" and param is not None:
                i += max(0, int(param))
                continue
            if wl == "outlinelevel" and param is not None:
                para_outline = int(param)
                continue
            if wl == "pard":
                para_outline = None
                continue
            if wl in ("par", "sect", "page"):
                mark_heading()
                emit("\n\n")
                para_start = len(out)
                para_outline = None
                heading_applied = False
                continue
            if wl in _RTF_SPECIAL:
                if skip_fallback:
                    skip_fallback -= 1
                else:
                    emit(_RTF_SPECIAL[wl])
                continue
            continue
        if skip_fallback:
            skip_fallback -= 1
            i += 1
            continue
        emit(ch)
        i += 1
        if para_outline is not None and not heading_applied and ch.strip():
            mark_heading()
    mark_heading()
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def extract_rtf(path: Path) -> tuple[str, dict, str]:
    raw = path.read_bytes()
    if not raw.lstrip().startswith(b"{\\rtf"):
        die(f"{path} does not look like an RTF file (missing RTF header)")
    rtf = raw.decode("latin-1")
    meta = _rtf_info(rtf)
    return rtf_to_text(rtf), meta, "rtf-stdlib"


# ---------------------------------------------------------------------------
# Scanned / image-only PDF detection
# ---------------------------------------------------------------------------

SCANNED_EXIT_CODE = 3
OCR_HINT = "ocrmypdf input.pdf output.pdf"


def _garbled_ratio(text: str) -> float:
    """Share of non-space characters that are not letters, digits or common punctuation."""
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 0.0
    punct = set('.,;:!?"()[]{}-/\\%$#@&*+=<>_|' + chr(39) + "–—“”‘’…•")
    good = sum(1 for c in chars if c.isalnum() or c in punct)
    return 1.0 - good / len(chars)


def scanned_pdf_check(pages: list[str] | None, full_text: str) -> dict:
    if pages:
        per_page_words = [word_count(pg) for pg in pages]
        page_texts = pages
    else:
        parts = full_text.split("\f")
        if parts and not parts[-1].strip():
            parts.pop()
        page_texts = parts or [full_text]
        per_page_words = [word_count(pg) for pg in page_texts]
    n = len(per_page_words)
    total_words = sum(per_page_words)
    avg = round(total_words / n, 2) if n else 0.0
    empty_pages = sum(1 for w in per_page_words if w == 0)
    low_pages = sum(1 for w in per_page_words if w < 10)
    low_share = round(low_pages / n, 4) if n else 0.0
    joined = "\n".join(page_texts)
    garbled = round(_garbled_ratio(joined), 4)
    replacement = joined.count("\ufffd")
    reasons: list[str] = []
    if n >= 3:
        if avg < 25:
            reasons.append(f"average extractable words per page is {avg} (< 25)")
        if low_share > 0.80:
            reasons.append(f"{low_pages}/{n} pages ({low_share:.0%}) have fewer than 10 words (> 80%)")
        if total_words > 0 and (garbled > 0.30 or replacement > max(20, 0.02 * len(joined))):
            reasons.append(f"extracted text looks like garbled OCR (odd-character ratio {garbled})")
    return {
        "passed": not reasons,
        "pages": n,
        "avg_words_per_page": avg,
        "avg_chars_per_page": round(sum(len(pg.strip()) for pg in page_texts) / max(1, n), 2),
        "empty_pages": empty_pages,
        "low_text_pages": low_pages,
        "low_text_page_share": low_share,
        "garbled_char_ratio": garbled,
        "reasons": reasons,
        "thresholds": {"min_pages": 3, "min_avg_words_per_page": 25,
                       "low_text_page_words": 10, "max_low_text_page_share": 0.80},
    }

# ---------------------------------------------------------------------------
# PDF bookmarks / outlines and per-page text
# ---------------------------------------------------------------------------

TOC_PREVIEW_PAGE_COUNT = 10


def extract_pdf_pages(path: Path) -> list[str] | None:
    """Return one normalized text string per PDF page (index 0 == page 1).

    Uses pdftotext (pages separated by form feeds) when available, else pypdf,
    else PyMuPDF. Returns None if no page-level extractor is available.
    """
    pages: list[str] | None = None
    if shutil.which("pdftotext"):
        proc = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"],
                              capture_output=True, check=False)
        if proc.returncode == 0:
            raw = proc.stdout.decode("utf-8", errors="replace")
            pages = raw.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()  # pdftotext ends the last page with a form feed
    if pages is None:
        try:
            import pypdf  # type: ignore
            reader = pypdf.PdfReader(str(path))
            pages = [(pg.extract_text() or "") for pg in reader.pages]
        except Exception:
            pages = None
    if pages is None:
        try:
            import fitz  # type: ignore
            doc = fitz.open(str(path))
            pages = [page.get_text() for page in doc]
        except Exception:
            pages = None
    if pages is None:
        return None
    return [normalize(pg).replace("\f", "\n") for pg in pages]


def _clean_bookmark_title(title) -> str:
    title = str(title or "").replace("\x00", " ")
    title = "".join(ch for ch in title if ch.isprintable() or ch == " ")
    return " ".join(title.split())


def read_pdf_bookmarks(path: Path) -> tuple[list[dict], str | None, int | None]:
    """Read TOP-LEVEL PDF outline entries as [{"title", "page"}] (page is 1-based).

    Returns (entries, reader_name, page_count). reader_name is None when neither
    pypdf nor PyMuPDF is installed. Entries whose destination cannot be resolved
    to a page are dropped.
    """
    try:
        import pypdf  # type: ignore
    except ImportError:
        pypdf = None  # type: ignore
    if pypdf is not None:
        try:
            reader = pypdf.PdfReader(str(path))
            page_count = len(reader.pages)
            entries: list[dict] = []
            for item in reader.outline or []:
                if isinstance(item, list):
                    continue  # children of the previous top-level entry
                title = _clean_bookmark_title(getattr(item, "title", ""))
                try:
                    idx = reader.get_destination_page_number(item)
                except Exception:
                    idx = None
                if idx is None or idx < 0 or not title:
                    continue
                entries.append({"title": title, "page": int(idx) + 1})
            return entries, "pypdf", page_count
        except Exception as e:  # malformed outline: report and fall through
            print(f"warning: pypdf could not read PDF bookmarks ({e})", file=sys.stderr)
    try:
        import fitz  # type: ignore
    except ImportError:
        fitz = None  # type: ignore
    if fitz is not None:
        try:
            doc = fitz.open(str(path))
            entries = []
            for level, title, page, *_ in doc.get_toc(simple=False):
                if level != 1:
                    continue
                title = _clean_bookmark_title(title)
                if title and isinstance(page, int) and page >= 1:
                    entries.append({"title": title, "page": page})
            return entries, "pymupdf", doc.page_count
        except Exception as e:
            print(f"warning: PyMuPDF could not read PDF bookmarks ({e})", file=sys.stderr)
    return [], None, None


def usable_bookmarks(entries: list[dict], page_count: int | None) -> list[dict]:
    """Keep top-level bookmarks in page order; merge entries that start on the same page."""
    cleaned = []
    for e in entries:
        pg = e.get("page")
        if not isinstance(pg, int) or pg < 1:
            continue
        if page_count and pg > page_count:
            continue
        cleaned.append({"title": e["title"], "page": pg})
    cleaned.sort(key=lambda e: e["page"])  # stable: keeps outline order within a page
    merged: list[dict] = []
    for e in cleaned:
        if merged and merged[-1]["page"] == e["page"]:
            if e["title"].lower() != merged[-1]["title"].lower():
                merged[-1]["title"] = f"{merged[-1]['title']} / {e['title']}"
            continue
        merged.append(dict(e))
    return merged


def split_pdf_by_bookmarks(pages: list[str], marks: list[dict]) -> list[dict]:
    """Split page texts by top-level bookmark page ranges (inclusive, 1-based)."""
    n = len(pages)
    sections: list[dict] = []
    first = marks[0]["page"]
    if first > 1:
        pre = "\n".join(pages[: first - 1]).strip()
        if word_count(pre) >= 30:
            sections.append({"title": "Front Matter", "text": pre, "kind": "front-matter",
                             "start_page": 1, "end_page": first - 1})
    for i, m in enumerate(marks):
        start = m["page"]
        end = (marks[i + 1]["page"] - 1) if i + 1 < len(marks) else n
        end = max(start, min(end, n))
        body = "\n".join(pages[start - 1: end]).strip()
        sections.append({"title": m["title"], "text": body, "kind": "chapter",
                         "start_page": start, "end_page": end, "bookmark": m["title"]})
    return sections


def page_of_line(lines: list[str]) -> list[int]:
    """1-based PDF page number for each line (pdftotext separates pages with form feeds)."""
    out = []
    page = 1
    for l in lines:
        out.append(page)
        page += l.count("\f")
    return out

# ---------------------------------------------------------------------------
# normalisation
# ---------------------------------------------------------------------------

FRONT_MATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def parse_md_front_matter(text: str) -> tuple[dict, str]:
    m = FRONT_MATTER_RE.match(text)
    meta: dict = {}
    if not m:
        return meta, text
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip("'\"")
    return meta, text[m.end():]


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    text = text.replace("\u00ad", "")  # soft hyphens
    # de-hyphenate words broken across lines by PDF extraction: "nego-\ntiation"
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text


# ---------------------------------------------------------------------------
# chapter detection
# ---------------------------------------------------------------------------

WORD_NUM = (r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
            r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty")
NUM = rf"(?:\d{{1,3}}|[ivxlcdm]{{1,7}}|{WORD_NUM}(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?)"
CHAPTER_WORD = r"(?:chapter|kapitel|chapitre|cap[ií]tulo|part|book|unit|lesson|module|section)"

MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
PLAIN_CHAPTER_RE = re.compile(
    rf"^\s*(?:{CHAPTER_WORD})\s+{NUM}\b[\s:.–—-]*(.*)$", re.I)
PLAIN_NAMED_RE = re.compile(
    r"^\s*(prologue|epilogue|introduction|preface|foreword|conclusion|afterword|"
    r"appendix(?:\s+[a-z0-9]+)?|acknowledg(?:e)?ments|bibliography|glossary)\s*$", re.I)
SPINE_RE = re.compile(r"^<!-- spine:(.+?) -->\s*$")


def _clean_heading(h: str) -> str:
    h = re.sub(r"[*_\`]+", "", h).strip()
    return " ".join(h.split())


def detect_markdown_headings(lines: list[str]) -> list[tuple[int, str]]:
    """Pick the heading level that best represents chapters."""
    heads: dict[int, list[tuple[int, str]]] = {}
    in_code = False
    for i, line in enumerate(lines):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = MD_HEADING_RE.match(line)
        if m:
            heads.setdefault(len(m.group(1)), []).append((i, _clean_heading(m.group(2))))
    if not heads:
        return []
    # Prefer the shallowest level with >= 2 headings whose headings look like chapters,
    # otherwise the shallowest level with >= 2 headings. A single H1 title followed by
    # several H2 chapters should split on H2.
    levels = sorted(heads)
    chapterish = re.compile(rf"^(?:{CHAPTER_WORD}\b|\d+[.:)]|{WORD_NUM}\b)", re.I)
    for lvl in levels:
        hs = heads[lvl]
        if len(hs) >= 2 and sum(1 for _, t in hs if chapterish.match(t)) >= max(2, len(hs) // 2):
            return hs
    for lvl in levels:
        if len(heads[lvl]) >= 2:
            # If this level is a lone book title (1 heading) we already skipped it.
            return heads[lvl]
    return []


def detect_plain_headings(lines: list[str]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or len(s) > 120:
            continue
        # headings are normally preceded by a blank line (or start of file / page break)
        prev = lines[i - 1].strip() if i > 0 else ""
        # Allow a heading right after another heading-like line so printed
        # tables of contents (consecutive "Chapter N" lines) are detected and
        # can then be dropped as a TOC run.
        prev_is_heading = bool(prev) and len(prev) <= 120 and bool(
            PLAIN_CHAPTER_RE.match(prev) or PLAIN_NAMED_RE.match(prev))
        if prev and prev != "\f" and not prev_is_heading:
            continue
        m = PLAIN_CHAPTER_RE.match(s)
        if m:
            title = _clean_heading(s)
            # a heading followed on the next line by a subtitle: join short next line
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if (not m.group(1).strip() and nxt and len(nxt) < 80
                    and not nxt.endswith((".", ",", ";"))
                    and not PLAIN_CHAPTER_RE.match(nxt) and not PLAIN_NAMED_RE.match(nxt)):
                title = f"{title}: {_clean_heading(nxt)}"
            found.append((i, title))
            continue
        m2 = PLAIN_NAMED_RE.match(s)
        if m2:
            found.append((i, _clean_heading(s)))
    # de-duplicate running headers: same title repeated on many pages
    return found


CONTENTS_RE = re.compile(r"^\s*(table of )?contents\s*$", re.I)


def drop_toc_duplicates(lines: list[str], heads: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Remove headings that belong to a printed table of contents.

    A run of consecutive headings with no body text between them is treated as a
    TOC listing when it sits under a Contents heading, or when the chapter
    numbering restarts right after the run (the real Chapter 1 follows the TOC).
    """
    if len(heads) < 3:
        return heads

    def body_words(a: int, b: int) -> int:
        return word_count("\n".join(lines[heads[a][0] + 1: heads[b][0]]))

    def chapter_key(title: str) -> str:
        m = re.match(rf"^\s*(?:{CHAPTER_WORD})\s+({NUM})\b", title, re.I)
        return m.group(1).lower() if m else title.lower()

    keep = [True] * len(heads)
    i = 0
    while i < len(heads):
        j = i
        while j + 1 < len(heads) and body_words(j, j + 1) == 0:
            j += 1
        # The last heading of a zero-gap run is a real chapter when real body
        # text follows it, so keep it and treat only the earlier ones as TOC.
        if j > i and j + 1 < len(heads) and body_words(j, j + 1) >= 15:
            j -= 1
        run_len = j - i + 1
        if run_len >= 2:
            before = "\n".join(lines[max(0, heads[i][0] - 6): heads[i][0]])
            under_contents = any(CONTENTS_RE.match(l) for l in before.split("\n"))
            restarts = False
            if j + 1 < len(heads):
                later = {chapter_key(t) for _, t in heads[j + 1:]}
                restarts = chapter_key(heads[i][1]) in later and body_words(j, j + 1) < 15
            if under_contents or restarts:
                for k in range(i, j + 1):
                    keep[k] = False
        i = j + 1
    result = [h for h, k in zip(heads, keep) if k]
    return result if len(result) >= 2 else heads


def detect_spine_sections(lines: list[str], toc: list[dict]) -> list[tuple[int, str]]:
    titles = {}
    for t in toc:
        titles.setdefault(t["href"], t["title"])
    heads: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        m = SPINE_RE.match(line.strip())
        if not m:
            continue
        href = m.group(1)
        title = titles.get(href, "")
        if not title:
            # first heading inside the document
            for l in lines[i + 1: i + 40]:
                if SPINE_RE.match(l.strip()):
                    break
                hm = MD_HEADING_RE.match(l)
                if hm:
                    title = _clean_heading(hm.group(2))
                    break
        if not title:
            title = posixpath.splitext(posixpath.basename(href))[0].replace("_", " ").replace("-", " ")
        heads.append((i, title))
    return heads


# ---------------------------------------------------------------------------
# splitting
# ---------------------------------------------------------------------------


def split_by_headings(lines: list[str], heads: list[tuple[int, str]]) -> list[dict]:
    sections: list[dict] = []
    first = heads[0][0]
    pre = "\n".join(lines[:first]).strip()
    pre = SPINE_RE.sub("", pre)
    if word_count(pre) >= 30:
        sections.append({"title": "Front Matter", "text": pre, "kind": "front-matter"})
    for idx, (start, title) in enumerate(heads):
        end = heads[idx + 1][0] if idx + 1 < len(heads) else len(lines)
        body = "\n".join(lines[start:end])
        body = "\n".join(l for l in body.split("\n") if not SPINE_RE.match(l.strip())).strip()
        sections.append({"title": title, "text": body, "kind": "chapter"})
    return sections


def chunk_text(text: str, chunk_words: int, overlap_words: int) -> list[dict]:
    """Split into overlapping, size-bounded chunks on paragraph boundaries."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    # break very long paragraphs into sentence groups
    units: list[str] = []
    for p in paras:
        if word_count(p) <= chunk_words // 2:
            units.append(p)
            continue
        sents = re.split(r"(?<=[.!?])\s+", p)
        buf: list[str] = []
        for s in sents:
            buf.append(s)
            if word_count(" ".join(buf)) >= chunk_words // 4:
                units.append(" ".join(buf))
                buf = []
        if buf:
            units.append(" ".join(buf))
    chunks: list[dict] = []
    cur: list[str] = []
    cur_words = 0
    carried = 0  # overlap words copied from the previous chunk into the current chunk
    i = 0
    while i < len(units):
        u = units[i]
        uw = word_count(u)
        if cur and cur_words + uw > chunk_words:
            chunks.append({"title": f"Chunk {len(chunks) + 1}", "text": "\n\n".join(cur), "kind": "chunk",
                           "overlap_words_included": carried})
            # build overlap from the tail of current chunk
            tail: list[str] = []
            tw = 0
            for prev in reversed(cur):
                pw = word_count(prev)
                if tw + pw > overlap_words and tail:
                    break
                tail.insert(0, prev)
                tw += pw
                if tw >= overlap_words:
                    break
            if tw >= cur_words:  # never carry the whole chunk forward
                tail, tw = [], 0
            cur, cur_words = list(tail), tw
            carried = tw
            continue
        cur.append(u)
        cur_words += uw
        i += 1
    if cur:
        # if the trailing chunk is only overlap, merge it back
        if chunks and cur_words <= overlap_words and all(c in chunks[-1]["text"] for c in cur):
            pass
        else:
            chunks.append({"title": f"Chunk {len(chunks) + 1}", "text": "\n\n".join(cur), "kind": "chunk",
                           "overlap_words_included": carried})
    return chunks


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------



def _attach_pdf_pages(sections: list[dict], lines: list[str], text: str, pages: list[str]) -> None:
    """Attach start_page/end_page using cumulative unique word offsets.

    Size-chunking strips form feeds (str.strip treats them as whitespace), so page
    spans are recovered from per-page word counts, which match the full-text count.
    Overlap copied into the next chunk is excluded from that chunk's unique span.
    """
    if not pages or not sections:
        return
    bounds = []  # (start_word_inclusive, end_word_exclusive, page_number)
    cursor_w = 0
    for i, pg in enumerate(pages, start=1):
        w = word_count(pg)
        bounds.append((cursor_w, cursor_w + w, i))
        cursor_w += w

    def page_at(word_index: int) -> int:
        if word_index < 0:
            return 1
        for start, end, page in bounds:
            if start <= word_index < end:
                return page
        return bounds[-1][2]

    consumed = 0
    for sec in sections:
        file_words = word_count(sec["text"])
        overlap_included = int(sec.get("overlap_words_included") or 0) if sec.get("kind") == "chunk" else 0
        unique = max(0, file_words - overlap_included)
        if unique == 0:
            sec["start_page"] = page_at(consumed)
            sec["end_page"] = sec["start_page"]
            continue
        sec["start_page"] = page_at(consumed)
        sec["end_page"] = page_at(consumed + unique - 1)
        consumed += unique


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="ingest_book.py",
        description="Stage 1: ingest a PDF/EPUB/DOCX/HTML/RTF/MD/TXT book into staging/<book-slug>/.",
    )
    ap.add_argument("--input", "-i", required=True, help="Path to .pdf, .epub, .docx, .html, .htm, .rtf, .md or .txt")
    ap.add_argument("--title", help="Book title (default: metadata or filename)")
    ap.add_argument("--author", help="Book author (default: metadata or 'Unknown')")
    ap.add_argument("--slug", help="Book slug (default: slugified title)")
    ap.add_argument("--chunk-words", type=int, default=4500,
                    help="Target words per chunk when no chapters are detected, 3500-5000 recommended (default 4500)")
    ap.add_argument("--overlap-words", type=int, default=None,
                    help="Overlap between chunks (default: ~8%% of --chunk-words)")
    ap.add_argument("--staging-dir", default=str(DEFAULT_STAGING),
                    help=f"Staging root (default: {DEFAULT_STAGING})")
    ap.add_argument("--force", action="store_true", help="Replace an existing staging folder for this slug")
    ap.add_argument("--json", action="store_true", help="Print the manifest JSON to stdout")
    ap.add_argument("--allow-low-text", action="store_true",
                    help="Continue even if a PDF looks scanned/image-only (skips the OCR abort)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    src = Path(args.input).expanduser()
    if not src.is_file():
        die(f"input file not found: {src}")
    ext = src.suffix.lower()
    if ext not in SUPPORTED:
        die(f"unsupported file type '{ext}'. Supported: .pdf, .epub, .docx, .html, .htm, .rtf, .md, .txt")
    if args.chunk_words < 200:
        die("--chunk-words must be at least 200")
    overlap = args.overlap_words if args.overlap_words is not None else max(50, int(args.chunk_words * 0.08))
    if overlap < 0 or overlap >= args.chunk_words:
        die("--overlap-words must be >= 0 and smaller than --chunk-words")

    meta: dict = {}
    toc_entries: list[dict] = []
    is_markdown = ext in (".md", ".markdown")
    if ext == ".pdf":
        text, meta, extractor = extract_pdf(src)
        fmt = "pdf"
    elif ext == ".epub":
        text, meta, extractor, toc_entries = extract_epub(src)
        fmt = "epub"
        is_markdown = True  # html_to_text emits markdown headings
    elif ext == ".docx":
        text, meta, extractor = extract_docx(src)
        fmt = "docx"
        is_markdown = True  # heading styles are emitted as markdown headings
    elif ext in (".html", ".htm"):
        text, meta, extractor = extract_html(src)
        fmt = "html"
        is_markdown = True  # h1-h6 are emitted as markdown headings
    elif ext == ".rtf":
        text, meta, extractor = extract_rtf(src)
        fmt = "rtf"
        is_markdown = bool(re.search(r"(?m)^#{1,6}\s+\S", text))  # outline levels -> headings
    else:
        text = read_text_file(src)
        extractor = "text"
        fmt = "markdown" if is_markdown else "text"
        if is_markdown:
            fm, text = parse_md_front_matter(text)
            meta.update({k: v for k, v in fm.items() if k in ("title", "author")})

    text = normalize(text)
    scan_check: dict | None = None
    if ext == ".pdf":
        scan_check = scanned_pdf_check(extract_pdf_pages(src), text)
        if not scan_check["passed"] and not args.allow_low_text:
            err = {
                "error": "scanned_or_image_only_pdf",
                "input": str(src),
                "message": (
                    f"{src.name} looks like a scanned/image-only PDF: "
                    + "; ".join(scan_check["reasons"])
                    + f". Run OCR first, e.g. '{OCR_HINT}', then ingest the output PDF. "
                    "Pass --allow-low-text to ingest anyway."
                ),
                "ocr_hint": OCR_HINT,
                "scanned_pdf_check": scan_check,
            }
            print(json.dumps(err, indent=2, ensure_ascii=False), file=sys.stderr)
            sys.exit(SCANNED_EXIT_CODE)
        if not scan_check["passed"]:
            scan_check["allowed_low_text"] = True
            print("warning: PDF looks scanned/image-only but --allow-low-text was passed", file=sys.stderr)
    if word_count(text) == 0 and not (ext == ".pdf" and args.allow_low_text):
        die("no extractable text found (scanned PDF? run OCR first)")

    title = args.title or meta.get("title") or ""
    lines = text.split("\n")
    if not title and is_markdown:
        for l in lines[:20]:
            m = MD_HEADING_RE.match(l)
            if m and len(m.group(1)) == 1:
                title = _clean_heading(m.group(2))
                break
    if not title:
        title = src.stem.replace("_", " ").replace("-", " ").strip()
    author = args.author or meta.get("author") or "Unknown"
    slug = slugify(args.slug) if args.slug else slugify(title)
    if not slug:
        slug = slugify(src.stem) or "book"

    # chapter detection
    heads: list[tuple[int, str]] = []
    method = "none"
    pdf_pages: list[str] | None = None
    bookmark_sections: list[dict] | None = None
    outline_info: dict | None = None
    needs_toc_fallback = False
    if fmt == "pdf":
        pdf_pages = extract_pdf_pages(src)
        raw_marks, outline_reader, outline_pages = read_pdf_bookmarks(src)
        page_count = len(pdf_pages) if pdf_pages else outline_pages
        marks = usable_bookmarks(raw_marks, page_count)
        outline_info = {
            "reader": outline_reader,
            "top_level_bookmarks": len(raw_marks),
            "usable_top_level_bookmarks": len(marks),
            "bookmarks": marks,
        }
        if outline_reader is None:
            outline_info["note"] = "no PDF outline reader installed (install pypdf or pymupdf); bookmarks not checked"
        if len(marks) >= 2 and pdf_pages:
            bookmark_sections = split_pdf_by_bookmarks(pdf_pages, marks)
            method = "pdf-bookmarks"
    if bookmark_sections is None and fmt == "epub" and toc_entries:
        spine_heads = detect_spine_sections(lines, toc_entries)
        if len(spine_heads) >= 2:
            heads, method = spine_heads, "epub-spine+toc"
    if not heads and is_markdown:
        md_heads = detect_markdown_headings(lines)
        if len(md_heads) >= 2:
            heads, method = md_heads, "markdown-headings"
    if not heads:
        plain = drop_toc_duplicates(lines, detect_plain_headings(lines))
        if len(plain) >= 2:
            heads, method = plain, "chapter-markers"
    if not heads and fmt == "epub":
        spine_heads = detect_spine_sections(lines, toc_entries)
        if len(spine_heads) >= 2:
            heads, method = spine_heads, "epub-spine"

    if bookmark_sections is not None:
        sections = bookmark_sections
        split_strategy = "bookmarks"
    elif heads:
        sections = split_by_headings(lines, heads)
        split_strategy = "chapters"
        # A PDF with no usable bookmarks whose heading detection only finds
        # <= 2 chapter sections has effectively collapsed into giant blocks
        # (e.g. one "Introduction" covering the whole guide). Treat that as
        # unreliable and fall back to size chunks + a ToC review flag.
        if fmt == "pdf" and len(heads) <= 2:
            sections = chunk_text(text, args.chunk_words, overlap)
            split_strategy = "chunks"
            method = "chapter-markers-insufficient"
            needs_toc_fallback = True
    else:
        sections = chunk_text(text, args.chunk_words, overlap)
        split_strategy = "chunks"
        if fmt == "pdf":
            needs_toc_fallback = True

    # page provenance for non-bookmark PDF splits, derived from form feeds
    if fmt == "pdf" and bookmark_sections is None and pdf_pages:
        _attach_pdf_pages(sections, lines, text, pdf_pages)

    out_root = Path(args.staging_dir).expanduser()
    out_dir = out_root / slug
    if out_dir.exists():
        if not args.force:
            die(f"staging folder already exists: {out_dir} (use --force to replace)")
        shutil.rmtree(out_dir)
    chap_dir = out_dir / "chapters"
    chap_dir.mkdir(parents=True)

    chapters_meta = []
    used: set[str] = set()
    for n, sec in enumerate(sections, start=1):
        base = slugify(sec["title"], 50) or f"section-{n}"
        fname = f"{n:02d}-{base}.md"
        k = 2
        while fname in used:
            fname = f"{n:02d}-{base}-{k}.md"
            k += 1
        used.add(fname)
        body = sec["text"].strip() + "\n"
        header = ""
        if sec["kind"] == "chunk" or not MD_HEADING_RE.match(body.split("\n", 1)[0]):
            header = f"# {sec['title']}\n\n"
        (chap_dir / fname).write_text(header + body, encoding="utf-8")
        file_words = word_count(sec["text"])
        overlap_included = int(sec.get("overlap_words_included") or 0) if sec["kind"] == "chunk" else 0
        unique_words = max(0, file_words - overlap_included)
        entry = {
            "index": n,
            "title": sec["title"],
            "kind": sec["kind"],
            "word_count": unique_words,
            "char_count": len(sec["text"]),
            "file": f"chapters/{fname}",
            "triage_status": "pending",
            "triage_label": None,
        }
        if overlap_included:
            entry["overlap_words_included"] = overlap_included
            entry["file_word_count"] = file_words
        if sec.get("start_page") is not None:
            entry["start_page"] = sec["start_page"]
        if sec.get("end_page") is not None:
            entry["end_page"] = sec["end_page"]
        if sec.get("bookmark"):
            entry["bookmark"] = sec["bookmark"]
        chapters_meta.append(entry)

    manifest = {
        "schema": "book-to-skills/manifest@1",
        "generator": GENERATOR,
        "slug": slug,
        "title": title,
        "author": author,
        "source": {
            "input_path": str(src.resolve()),
            "format": fmt,
            "extractor": extractor,
            "size_bytes": src.stat().st_size,
        },
        "ingested_at": now_iso(),
        "total_chars": len(text),
        "total_words": word_count(text),
        "split_strategy": split_strategy,
        "detection_method": method,
        "chunk_words": args.chunk_words if split_strategy == "chunks" else None,
        "overlap_words": overlap if split_strategy == "chunks" else None,
        "chapters_total": len(chapters_meta),
        "section_words_sum": sum(c["word_count"] for c in chapters_meta),
        "chapters": chapters_meta,
        "embedded_toc": [{"title": t["title"], "href": t["href"]} for t in toc_entries],
        "needs_toc_fallback": needs_toc_fallback,
        "stage": "ingested",
    }
    if fmt == "pdf":
        manifest["page_count"] = len(pdf_pages) if pdf_pages else None
        if scan_check is not None:
            manifest["scanned_pdf_check"] = scan_check
        manifest["pdf_outline"] = outline_info
        if needs_toc_fallback:
            n_preview = min(TOC_PREVIEW_PAGE_COUNT, len(pdf_pages) if pdf_pages else TOC_PREVIEW_PAGE_COUNT)
            manifest["toc_preview_pages"] = list(range(1, n_preview + 1))
            manifest["toc_fallback_note"] = (
                "No usable PDF bookmarks and heading detection found <= 2 sections. "
                "Read toc_preview_pages for a printed table of contents and re-split by those "
                "titles/pages instead of trusting these size chunks."
            )
        else:
            manifest["toc_preview_pages"] = []
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    toc_lines = [
        f"# {title}",
        "",
        f"- **Author:** {author}",
        f"- **Slug:** `{slug}`",
        f"- **Source:** `{src}` ({fmt}, via {extractor})",
        f"- **Total:** {manifest['total_words']:,} words / {manifest['total_chars']:,} chars",
        f"- **Split:** {split_strategy} ({method if (heads or bookmark_sections is not None) else 'no chapter markers detected'})",
        f"- **Sections:** {len(chapters_meta)}",
        "",
        "## Table of Contents (Stage 2 triage)",
        "",
        "Label each row: `core-method`, `case-study`, or `philosophy`. Only `core-method` sections produce skills.",
        "",
        "| # | Title | Words | File | Triage |",
        "|---|-------|------:|------|--------|",
    ]
    for c in chapters_meta:
        t = c["title"].replace("|", "\\|")
        toc_lines.append(f"| {c['index']} | {t} | {c['word_count']:,} | `{c['file']}` | pending |")
    toc_lines.append("")
    (out_dir / "toc.md").write_text("\n".join(toc_lines), encoding="utf-8")

    if args.json:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
    else:
        print(f"Ingested '{title}' by {author}")
        print(f"  slug:     {slug}")
        print(f"  format:   {fmt} ({extractor})")
        print(f"  words:    {manifest['total_words']:,}")
        print(f"  split:    {split_strategy} via {method if (heads or bookmark_sections is not None) else 'size-bounded chunks'}")
        print(f"  sections: {len(chapters_meta)}")
        if needs_toc_fallback:
            print("  needs_toc_fallback: true (read the first pages for a printed table of contents)")
        print(f"  output:   {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
