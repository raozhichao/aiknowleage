from __future__ import annotations

import io
from pathlib import Path

import bleach
import markdown
import mammoth
from markupsafe import Markup

_TAGS = [
    "p", "br", "hr", "ul", "ol", "li", "strong", "em", "code", "pre", "blockquote",
    "h1", "h2", "h3", "h4", "table", "thead", "tbody", "tr", "th", "td", "a", "img",
]


def _attr_ok(tag: str, name: str, value: str) -> bool:
    if name in {"colspan", "rowspan"} and tag in {"td", "th"}:
        return value.isdigit()
    if tag == "a" and name in {"href", "title"}:
        if name == "title":
            return True
        return value.startswith("https://") or value.startswith("http://") or value.startswith("mailto:") or value.startswith("#")
    if tag == "img" and name == "alt":
        return True
    if tag == "img" and name == "src":
        return value.startswith("data:image/")
    return False


def sanitize(html: str) -> str:
    return bleach.clean(html or "", tags=_TAGS, attributes=_attr_ok, strip=True)


def render_markdown(data: bytes) -> Markup:
    text = data.decode("utf-8")
    raw = markdown.markdown(text, extensions=["fenced_code", "tables", "nl2br"])
    return Markup(sanitize(raw))


def render_docx(data: bytes) -> Markup:
    result = mammoth.convert_to_html(io.BytesIO(data))
    if not (result.value or "").strip():
        raise ValueError("empty docx preview")
    return Markup(sanitize(result.value))


def render_stored(path: Path, item_type: str) -> Markup:
    data = path.read_bytes()
    if item_type == "markdown":
        return render_markdown(data)
    if item_type == "word":
        return render_docx(data)
    raise ValueError("not an html preview")
