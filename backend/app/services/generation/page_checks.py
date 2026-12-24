"""Do a web page and its script fit together?

The AI writes index.html, app.js and style.css as separate answers. If they disagree (app.js looks for
``#sum-subtotal`` while the page has ``id="subtotal"``), every file is valid on its own, the tests pass, and the
page still does nothing. This module compares them:

* every id the script looks up (``getElementById``, ``querySelector('#x')``...) must be in a page that loads the
  script, or be created by the script itself (``el.id = 'x'``, ``id="x"`` in HTML it writes);
* every class the script selects (``querySelector('.x')``, ``closest('.x')``...) the same way;
* a row the script builds for a table (``<td>`` cells in one string) has as many cells as the table has headings;
* classes in the stylesheet that appear nowhere are reported as a note (not an error: CSS may style states).

It reads files as text with regular expressions: ids and classes built at run time (``'#' + name``) are skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath

ID_LOOKUP = re.compile(r"getElementById\(\s*(['\"`])([^'\"`$]+)\1\s*\)")
SELECTOR_CALL = re.compile(r"\b(?:querySelector|querySelectorAll|closest|matches)\(\s*(['\"`])([^'\"`]+)\1")
SELECTOR_ID = re.compile(r"#([A-Za-z_][\w-]*)")
SELECTOR_CLASS = re.compile(r"\.([A-Za-z_][\w-]*)")
MADE_ID = re.compile(r"""(?:\.id\s*=\s*|setAttribute\(\s*['"]id['"]\s*,\s*)(['"`])([^'"`$]+)\1|\bid=\\?(['"])([^'"$<>{}]+)\\?\3""")
MADE_CLASS_CALL = re.compile(r"classList\.(?:add|toggle|replace)\(([^)]*)\)")
MADE_CLASS_ATTR = re.compile(
    r"""(?:className\s*=\s*|setAttribute\(\s*['"]class['"]\s*,\s*)(['"`])([^'"`]*)\1|\bclass=\\?(['"])([^'"<>]*)\\?\3""")
STRING = re.compile(r"(['\"])([^'\"\\]*(?:\\.[^'\"\\]*)*)\1")
TEMPLATE = re.compile(r"`([^`]*)`", re.S)
CSS_CLASS = re.compile(r"\.(-?[A-Za-z_][\w-]*)(?![^{]*\})")


@dataclass
class PageIssue:
    severity: str  # error | warning
    file: str
    line: int | None
    message: str


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.classes: set[str] = set()
        self.scripts: list[str] = []
        self.styles: list[str] = []
        self.headings: list[int] = []  # <th> count of each table header row
        self._row_th: int | None = None
        self._in_thead = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if values.get("id"):
            self.ids.add(values["id"])
        self.classes.update(values.get("class", "").split())
        if tag == "script" and values.get("src"):
            self.scripts.append(values["src"])
        elif tag == "link" and "stylesheet" in values.get("rel", "") and values.get("href"):
            self.styles.append(values["href"])
        elif tag == "thead":
            self._in_thead = True
        elif tag == "tr" and self._in_thead:
            self._row_th = 0
        elif tag == "th" and self._row_th is not None:
            self._row_th += int(values.get("colspan") or 1) if (values.get("colspan") or "1").isdigit() else 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "tr" and self._row_th is not None:
            if self._row_th:
                self.headings.append(self._row_th)
            self._row_th = None
        elif tag == "thead":
            self._in_thead = False


def _line(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _resolve(page: str, src: str, files: set[str]) -> str | None:
    """The project file a page's src/href points to ('/static/app.js', 'app.js', './js/app.js')."""
    src = src.split("?")[0].split("#")[0]
    if re.match(r"^(?:[a-z]+:)?//", src, re.I) or src.startswith(("data:", "http")):
        return None
    if src.startswith("/"):
        candidates = [src.lstrip("/")]
        parts = PurePosixPath(page).parent.parts
        candidates += ["/".join((*parts[:depth], src.lstrip("/"))) for depth in range(len(parts), 0, -1)]
    else:
        candidates = [str(PurePosixPath(page).parent / src)]
    for candidate in candidates:
        normal = PurePosixPath(candidate).as_posix().replace("/./", "/").removeprefix("./")
        parts: list[str] = []
        for piece in normal.split("/"):
            if piece == "..":
                if parts:
                    parts.pop()
            elif piece not in ("", "."):
                parts.append(piece)
        if "/".join(parts) in files:
            return "/".join(parts)
    return None


def _made_by_script(js: str) -> tuple[set[str], set[str]]:
    ids = {m.group(2) or m.group(4) for m in MADE_ID.finditer(js)}
    classes: set[str] = set()
    for call in MADE_CLASS_CALL.finditer(js):
        classes.update(s.group(2) for s in STRING.finditer(call.group(1)))
    for attr in MADE_CLASS_ATTR.finditer(js):
        classes.update((attr.group(2) or attr.group(4) or "").split())
    return {i for i in ids if i}, {c for c in classes if c and "$" not in c}


def _row_cells(js: str) -> list[tuple[int, int]]:
    """(cell count, position) of each string or template in the script that builds one table row."""
    rows = []
    for match in [*TEMPLATE.finditer(js), *STRING.finditer(js)]:
        body = match.group(1) if match.re is TEMPLATE else match.group(2)
        cells = len(re.findall(r"<td\b", body, re.I))
        if cells >= 2 and "colspan" not in body.lower() and len(re.findall(r"<tr\b", body, re.I)) <= 1:
            rows.append((cells, match.start()))
    return rows


def check_pages(texts: dict[str, str]) -> list[PageIssue]:
    """``texts``: project files (posix path -> text). Checks each HTML page against the scripts and styles it loads."""
    issues: list[PageIssue] = []
    names = set(texts)
    pages = {rel: text for rel, text in texts.items() if rel.lower().endswith((".html", ".htm"))}
    loaded_by: dict[str, list[str]] = {}  # script or stylesheet -> pages that load it
    parsed: dict[str, _Page] = {}
    for rel, text in pages.items():
        page = _Page()
        try:
            page.feed(text)
            page.close()
        except Exception:  # noqa: BLE001 - the HTML check reports unparsable pages
            continue
        parsed[rel] = page
        for src in page.scripts + page.styles:
            target = _resolve(rel, src, names)
            if target is not None:
                loaded_by.setdefault(target, []).append(rel)

    for script, page_names in sorted(loaded_by.items()):
        if not script.lower().endswith((".js", ".mjs")):
            continue
        js = texts[script]
        page_ids = set().union(*(parsed[p].ids for p in page_names))
        page_classes = set().union(*(parsed[p].classes for p in page_names))
        made_ids, made_classes = _made_by_script(js)
        known_ids, known_classes = page_ids | made_ids, page_classes | made_classes
        shown_ids = ", ".join(sorted(page_ids)[:25]) or "none"
        pages_text = " and ".join(page_names)
        reported: set[str] = set()
        wanted_ids = [(m.group(2), m.start()) for m in ID_LOOKUP.finditer(js)]
        wanted_classes = []
        for call in SELECTOR_CALL.finditer(js):
            selector = re.sub(r"\[[^\]]*\]|:[\w-]+(\([^)]*\))?", " ", call.group(2))  # attributes, :pseudo-classes
            wanted_ids += [(m.group(1), call.start()) for m in SELECTOR_ID.finditer(selector)]
            wanted_classes += [(m.group(1), call.start()) for m in SELECTOR_CLASS.finditer(selector)]
        for name, at in wanted_ids:
            if name not in known_ids and ("#" + name) not in reported:
                reported.add("#" + name)
                issues.append(PageIssue("error", script, _line(js, at),
                                        f"{script} looks for the element with id '{name}', but {pages_text} has no "
                                        f"element with that id and the script does not create one. Ids on the page: "
                                        f"{shown_ids}. Use the same ids in both files."))
        for name, at in wanted_classes:
            if name not in known_classes and ("." + name) not in reported:
                reported.add("." + name)
                issues.append(PageIssue("error", script, _line(js, at),
                                        f"{script} looks for elements with class '{name}', but {pages_text} has none "
                                        "and the script does not create any. Use the same class names in both files."))
        headings = sorted({h for p in page_names for h in parsed[p].headings})
        if len(headings) == 1:
            for cells, at in _row_cells(js):
                if cells != headings[0]:
                    issues.append(PageIssue("error", script, _line(js, at),
                                            f"{script} builds table rows with {cells} cells, but the table in "
                                            f"{pages_text} has {headings[0]} column headings. Give every row one cell "
                                            "per heading."))

    for style, page_names in sorted(loaded_by.items()):
        if not style.lower().endswith(".css"):
            continue
        used = set().union(*(parsed[p].classes for p in page_names))
        for script in (s for s, ps in loaded_by.items() if s.lower().endswith((".js", ".mjs")) and set(ps) & set(page_names)):
            used |= _made_by_script(texts[script])[1] | set(re.findall(r"[\w-]+", texts[script]))
        css = re.sub(r"/\*.*?\*/", "", texts[style], flags=re.S)
        unused = sorted({m.group(1) for m in CSS_CLASS.finditer(css)} - used)
        if unused:
            issues.append(PageIssue("warning", style, None,
                                    f"{style} styles classes that no page or script uses: {', '.join(unused[:12])}"))
    return issues
