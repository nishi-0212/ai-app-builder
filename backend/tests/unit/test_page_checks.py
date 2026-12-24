"""A page and its script must fit together: ids, classes and table columns. The quality check never says
"passed" when they do not, and the script is written after the page, with the page in front of it."""

from __future__ import annotations

from pathlib import Path

from app.schemas.generation import PlannedFile
from app.services.generation.code_generator import build_context
from app.services.generation.file_planner import link_pages, order_files
from app.services.generation.page_checks import check_pages
from app.services.generation.project_validator import validate_project

PAGE = """<!doctype html><html><head><link rel="stylesheet" href="/static/style.css"></head><body>
<table id="items"><thead><tr><th>#</th><th>Item</th><th>HSN</th><th>Qty</th><th>Rate</th><th>Tax</th><th>Amount</th></tr>
</thead><tbody></tbody></table>
<p>Subtotal <span id="subtotal">0</span> Total <span id="grand-total">0</span></p>
<button id="add-row-btn">Add row</button> <button id="save-btn" class="btn">Save</button>
<script src="/static/app.js"></script></body></html>
"""
MISMATCHED_JS = """const tbody = document.querySelector('#items tbody');
function addRow(n) {
  const tr = document.createElement('tr');
  tr.className = 'item-row';
  tr.innerHTML = `<td>${n}</td><td><input class="name"></td><td><input></td><td><input class="qty"></td><td><input class="rate"></td><td class="amount"></td>`;
  tbody.appendChild(tr);
}
document.getElementById('sum-subtotal').textContent = '0';
document.getElementById('sum-grand-total').textContent = '0';
document.getElementById('add-item-btn').addEventListener('click', () => addRow(1));
document.getElementById('save-invoice-btn').addEventListener('click', () => {});
"""
MATCHING_JS = (MISMATCHED_JS.replace("sum-subtotal", "subtotal").replace("sum-grand-total", "grand-total")
               .replace("add-item-btn", "add-row-btn").replace("save-invoice-btn", "save-btn")
               .replace("<td>${n}</td>", "<td>${n}</td><td><input class=\"hsn\"></td>", 1)
               .replace("<td><input></td>", "<td><input class=\"tax\"></td>", 1))
STYLE = ".btn { padding: 4px } .item-row td { padding: 2px }\n"


def files(js: str) -> dict[str, str]:
    return {"static/index.html": PAGE, "static/app.js": js, "static/style.css": STYLE}


def test_ids_the_script_looks_for_must_be_on_the_page() -> None:
    messages = [i.message for i in check_pages(files(MISMATCHED_JS)) if i.severity == "error"]
    for wrong, right in (("sum-subtotal", "subtotal"), ("sum-grand-total", "grand-total"),
                         ("add-item-btn", "add-row-btn"), ("save-invoice-btn", "save-btn")):
        message = next(m for m in messages if f"id '{wrong}'" in m)
        assert right in message  # the ids that do exist are listed, so the fix is obvious


def test_rows_need_one_cell_per_heading() -> None:
    messages = [i.message for i in check_pages(files(MISMATCHED_JS))]
    assert any("6 cells" in m and "7 column headings" in m for m in messages)


def test_a_page_and_script_that_fit_have_no_errors() -> None:
    assert [i for i in check_pages(files(MATCHING_JS)) if i.severity == "error"] == []


def test_ids_and_classes_the_script_creates_itself_count() -> None:
    js = ("const box = document.createElement('div'); box.id = 'toast'; box.classList.add('toast', 'hidden');\n"
          "document.body.appendChild(box);\n"
          "document.getElementById('toast').textContent = 'Saved';\n"
          "document.querySelector('.toast.hidden').remove();\n"
          "document.getElementById('save-btn').onclick = () => {};\n")
    assert [i for i in check_pages(files(js)) if i.severity == "error"] == []


def test_the_quality_check_fails_instead_of_passing(tmp_path: Path) -> None:
    for rel, text in {**files(MISMATCHED_JS), "main.py": "print('server')\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    report = validate_project(tmp_path)
    assert report.status == "failed"
    assert next(c for c in report.checks if c.name == "pages").status == "failed"
    (tmp_path / "static/app.js").write_text(MATCHING_JS, encoding="utf-8")
    assert validate_project(tmp_path).status in ("passed", "passed_with_warnings")


def test_an_undefined_name_fails_the_quality_check(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("RATE = 2\n\n\ndef total(x):\n    return x * RAT\n", encoding="utf-8")
    report = validate_project(tmp_path)
    assert report.status == "failed"
    assert any("'RAT'" in i.message and "RATE" in i.message for i in report.issues)


def test_the_script_is_written_after_the_page_and_sees_all_of_it() -> None:
    planned = {p: PlannedFile(path=p, file_type="x", purpose="x", depends_on=d, generation_order=o) for p, d, o in [
        ("main.py", [], 1), ("static/app.js", [], 1), ("static/style.css", [], 1),
        ("static/index.html", ["static/app.js", "static/style.css"], 9)]}
    link_pages(planned)
    order = [f.path for f in order_files(list(planned.values()))[0]]
    assert order.index("static/index.html") < order.index("static/app.js") < order.index("static/style.css")
    context = build_context(planned["static/app.js"], {"static/index.html": PAGE}, budget_chars=30_000)
    assert "static/index.html (full content)" in context and 'id="grand-total"' in context
    css_context = build_context(planned["static/style.css"], {"static/index.html": PAGE, "static/app.js": MATCHING_JS},
                                budget_chars=30_000)
    assert "static/app.js (full content)" in css_context
