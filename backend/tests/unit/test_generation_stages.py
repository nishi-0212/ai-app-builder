"""Deterministic parts of the generation stages (no AI involved)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.exceptions import BadRequestError
from app.schemas.generation import ArchitecturePlan, FileManifest, PlannedFile
from app.services.generation.code_generator import build_context, outline, strip_code_fences
from app.services.generation.file_planner import PlanningError, finalize_manifest, order_files
from app.services.generation.prompt_analyzer import normalize_prompt


def pf(path: str, deps: list[str] | None = None, order: int = 0) -> PlannedFile:
    return PlannedFile(path=path, file_type="python", purpose="p", depends_on=deps or [], generation_order=order)


def arch(**deps) -> ArchitecturePlan:
    return ArchitecturePlan(technical_specification="t", architecture_overview="o",
                            stack={"language": "python"}, dependencies=deps)


def test_order_puts_dependencies_first() -> None:
    files = [pf("main.py", ["b.py", "a.py"], 0), pf("b.py", ["a.py"], 5), pf("a.py", [], 9), pf("readme.md", [], 1)]
    ordered, breaks = order_files(files)
    paths = [f.path for f in ordered]
    assert paths.index("a.py") < paths.index("b.py") < paths.index("main.py")
    assert breaks == []


def test_order_breaks_cycles_deterministically() -> None:
    ordered, breaks = order_files([pf("x.py", ["y.py"], 2), pf("y.py", ["x.py"], 1), pf("z.py", [], 3)])
    assert [f.path for f in ordered] == ["z.py", "y.py", "x.py"]
    assert breaks == ["y.py"]


def test_finalize_adds_missing_manifests_and_drops_unknown_deps() -> None:
    manifest = FileManifest(entry_point="main.py", files=[pf("main.py", ["fastapi", "lib.py"]), pf("lib.py")])
    ordered, warnings = finalize_manifest(
        manifest, arch(python=["fastapi>=0.110"], node={"vite": "^5.0.0"}), max_files=10
    )
    paths = [f.path for f in ordered]
    assert {"requirements.txt", "package.json"} <= set(paths)
    assert next(f for f in ordered if f.path == "main.py").depends_on == ["lib.py"]
    assert any("requirements.txt" in w for w in warnings)


def test_finalize_rejects_duplicates_and_oversized_plans() -> None:
    with pytest.raises(PlanningError):
        finalize_manifest(FileManifest(entry_point="a.py", files=[pf("a.py"), pf("A.py")]), arch(), max_files=10)
    with pytest.raises(PlanningError):
        finalize_manifest(FileManifest(entry_point="a.py", files=[pf(f"f{i}.py") for i in range(4)]), arch(), max_files=3)


def test_ai_output_contracts_reject_unsafe_content() -> None:
    with pytest.raises(ValidationError):
        pf("../x.py")
    with pytest.raises(ValidationError):
        FileManifest(entry_point="C:/evil.py", files=[pf("a.py")])
    with pytest.raises(ValidationError):
        arch(python=["git+https://github.com/x/y"])
    with pytest.raises(ValidationError):
        arch(node={"left-pad": "github:x/y"})
    with pytest.raises(ValidationError):
        ArchitecturePlan(technical_specification="t", architecture_overview="o", stack={"language": "cobol"})
    assert arch(python=["uvicorn[standard]>=0.30,<1"], node={"@vitejs/plugin-react": "^4.3.1"})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("```python\nprint(1)\n```", "print(1)"),
        ("```\nx = 1\n```\n", "x = 1"),
        ("```js\nlet a\n", "let a"),
        ("print('no fences')\n", "print('no fences')\n"),
        ("# Title\n\n```bash\nrun\n```\n", "# Title\n\n```bash\nrun\n```\n"),  # README keeps its inner fences
    ],
)
def test_strip_code_fences(raw: str, expected: str) -> None:
    assert strip_code_fences(raw) == expected


def test_outline_and_context_budget() -> None:
    py = "import os\nX = 1\n\ndef f(a, b=2):\n    pass\n\nclass C:\n    def m(self):\n        pass\n"
    assert outline("m.py", py) == "X = ...\ndef f(a, b=2)\nclass C: methods=['m']"
    assert outline("a.js", "const x = 1\nexport function go() {}\n") == "export function go() {}"
    target = pf("main.py", ["dep.py"])
    context = build_context(target, {"dep.py": "A = 1\n", "other.py": py}, budget_chars=10_000)
    assert "--- dep.py (full content) ---\nA = 1" in context
    assert "--- other.py (outline) ---" in context and "pass" not in context
    small = build_context(target, {"dep.py": "x" * 5000}, budget_chars=500)
    assert len(small) < 700


def test_prompt_normalisation(settings) -> None:
    assert normalize_prompt("  Build   a todo\x00 app\r\nwith tags  ", settings) == "Build a todo app\nwith tags"
    for bad in ("short", "a" * 5000, "123 456 789 000 111", "   "):
        with pytest.raises(BadRequestError):
            normalize_prompt(bad, settings)
