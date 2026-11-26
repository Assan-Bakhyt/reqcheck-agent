"""Шаг 1. Загрузка: любой файл -> текст с номерами строк и разделами. ИИ не нужен."""
from __future__ import annotations

import re
from pathlib import Path

from .schemas import Document, Line

SUPPORTED = (".pdf", ".docx", ".md", ".markdown", ".txt")


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _pdf_to_markdown(path: Path) -> str:
    """PDF -> markdown на одном PyMuPDF: заголовки по размеру и жирности шрифта, абзацы, таблицы."""
    import os
    from collections import Counter

    if os.getenv("PDF_ENGINE", "").lower() == "pymupdf4llm":
        try:
            import pymupdf4llm

            return pymupdf4llm.to_markdown(str(path))
        except Exception:
            pass
    import pymupdf

    items: list[tuple] = []  # (страница, y, x, вид, данные)
    sizes: Counter = Counter()
    with pymupdf.open(str(path)) as doc:
        for pno, page in enumerate(doc):
            try:
                tables = page.find_tables().tables
            except Exception:
                tables = []
            rects = [pymupdf.Rect(t.bbox) for t in tables]
            for t in tables:
                rows = [[(c or "").replace("\n", " ").strip() for c in r] for r in t.extract()]
                rows = [r for r in rows if any(r)]
                if rows:
                    items.append((pno, t.bbox[1], t.bbox[0], "table", rows))
            for b in page.get_text("dict")["blocks"]:
                if b.get("type") != 0:
                    continue
                if any(pymupdf.Rect(b["bbox"]).intersects(r) and
                       pymupdf.Rect(b["bbox"]).get_area() * 0.5 < (pymupdf.Rect(b["bbox"]) & r).get_area()
                       for r in rects):
                    continue
                lines = []
                for ln in b.get("lines", []):
                    spans = [s for s in ln["spans"] if s["text"].strip()]
                    if not spans:
                        continue
                    for s in spans:
                        sizes[round(s["size"], 1)] += len(s["text"])
                    lines.append(spans)
                if lines:
                    items.append((pno, b["bbox"][1], b["bbox"][0], "text", lines))

    body = sizes.most_common(1)[0][0] if sizes else 11.0
    big = sorted({round(s["size"], 1) for it in items if it[3] == "text" for ln in it[4] for s in ln
                  if round(s["size"], 1) >= body * 1.1}, reverse=True)
    level_of = {sz: i + 1 for i, sz in enumerate(big)}

    out: list[str] = []
    for _, _, _, kind, data in sorted(items, key=lambda x: (x[0], round(x[1], 1), x[2])):
        if kind == "table":
            width = max(len(r) for r in data)
            for i, r in enumerate(data):
                out.append("| " + " | ".join(r + [""] * (width - len(r))) + " |")
                if i == 0:
                    out.append("|" + " --- |" * width)
            out.append("")
            continue
        all_spans = [s for ln in data for s in ln]
        text = " ".join("".join(s["text"] for s in ln).strip() for ln in data).strip()
        size = max(round(s["size"], 1) for s in all_spans)
        bold = all(s["flags"] & 16 for s in all_spans)
        if size in level_of and len(text) <= 150:
            out += ["", "#" * min(level_of[size], 6) + " " + text, ""]
        elif bold and len(text) <= 90 and not text.endswith((".", ",", ":")):
            out += ["", "#" * min(len(big) + 1, 6) + " " + text, ""]
        else:
            # блок может содержать несколько пунктов списка: новый пункт начинается с маркера,
            # номера требования или жирного слова
            groups, cur = [], []
            for ln in data:
                t0 = "".join(s["text"] for s in ln).strip()
                new_item = (re.match(r"^(\d+[.)]|[•◦▪●–-])\s", t0) or
                            re.match(r"^[A-ZА-ЯЁ]{1,5}-\d+(\.\d+)*\.?(\s|$)", t0) or
                            (ln[0]["flags"] & 16 and not bold))
                if cur and new_item:
                    groups.append(cur)
                    cur = []
                cur.append(ln)
            if cur:
                groups.append(cur)
            for g in groups:
                segs = []
                for ln in g:  # жирные куски внутри абзаца помечаем как в markdown
                    segs.append("".join(f"**{s['text'].strip()}** " if (s["flags"] & 16) and s["text"].strip()
                                        and not bold else s["text"] for s in ln).strip())
                line = re.sub(r"\s+", " ", " ".join(segs)).strip()
                line = re.sub(r"^[•◦▪●]\s*", "* ", line)
                out.append(line)
    return "\n".join(out)


def _docx_to_markdown(path: Path) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(str(path))
    out: list[str] = []
    for child in d.element.body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(child, d)
            text = p.text.strip()
            style = (p.style.name or "").lower() if p.style is not None else ""
            m = re.search(r"(heading|заголовок)\s*(\d)", style)
            if m and text:
                out.append("#" * min(int(m.group(2)), 6) + " " + text)
            elif "list" in style and text:
                out.append("* " + text)
            else:
                out.append(text)
        elif tag == "tbl":
            t = Table(child, d)
            for i, row in enumerate(t.rows):
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                out.append("| " + " | ".join(cells) + " |")
                if i == 0:
                    out.append("|" + " --- |" * len(cells))
            out.append("")
    return "\n".join(out)


def load_document(path: str | Path) -> Document:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Файл не найден: {path}")
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"Формат {ext} не поддерживается. Нужен один из: {', '.join(SUPPORTED)}")
    if ext == ".pdf":
        text = _pdf_to_markdown(path)
    elif ext == ".docx":
        text = _docx_to_markdown(path)
    else:
        text = _read_text(path)

    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)  # переносы внутри ячеек таблиц из PDF
    lines: list[Line] = []
    stack: list[tuple[int, str]] = []  # (уровень, заголовок)
    title = ""
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip()
        m = re.match(r"^(#{1,6})\s+(.+?)\s*#*$", line)
        if m:
            level = len(m.group(1))
            name = re.sub(r"[*_`]", "", m.group(2)).strip()
            if not title and level == 1:
                title = name
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, name))
        section = " > ".join(s[1] for s in stack if s[0] > 1) or (stack[0][1] if stack else "")
        lines.append(Line(n=n, section=section, text=line))
    return Document(name=path.name, title=title or path.stem, fmt=ext.lstrip("."), lines=lines)
