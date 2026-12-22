"""Building blocks of the modification engine (no AI, no API)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.schemas.modification import ModificationPlan, PlannedChange
from app.services.code_analysis.code_indexer import build_index
from app.services.code_analysis.context_retriever import repository_map, retrieve, tokenize
from app.services.modification.change_planner import PlanningError, file_blocks, finalize_plan
from app.services.modification.change_validator import validate_changes
from app.services.modification.diff_manager import change_flags, diff_stats, unified_diff
from app.services.modification.patch_generator import (
    EditError,
    apply_edit,
    apply_edits,
    detect_format,
    parse_edits,
    to_file,
    to_internal,
)

# ---------------------------------------------------------------- edit blocks


def block(search: str, replace: str) -> str:
    return f"<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


def test_parse_edits_handles_prose_fences_and_empty_parts() -> None:
    answer = ("Here you go:\n```python\n" + block("a = 1", "a = 2") + "```\nand\n"
              + "<<<<<<< SEARCH\n=======\nnew\n>>>>>>> REPLACE\n" + block("x", ""))
    assert parse_edits(answer) == [("a = 1", "a = 2"), ("", "new"), ("x", "")]
    assert parse_edits("no blocks here") == []
    assert parse_edits(block("a", "b").replace("\n", "\r\n")) == [("a", "b")]


def test_apply_edit_exact_ambiguous_missing() -> None:
    text = "def f():\n    return 1\n\n\ndef g():\n    return 1\n"
    assert apply_edit(text, "def g():\n    return 1", "def g():\n    return 2") == text.replace(
        "def g():\n    return 1", "def g():\n    return 2")
    with pytest.raises(EditError, match="matches 2 places"):
        apply_edit(text, "    return 1", "    return 3")
    with pytest.raises(EditError, match="not found"):
        apply_edit(text, "def h():", "x")
    with pytest.raises(EditError, match="empty"):
        apply_edit(text, "", "x")
    assert apply_edit("", "", "print(1)") == "print(1)\n"


def test_apply_edit_tolerates_whitespace_and_reindents() -> None:
    text = "class A:\n    def run(self):  \n        return 1\n"
    # trailing whitespace differs
    assert apply_edit(text, "    def run(self):\n        return 1", "    def run(self):\n        return 2") == \
        "class A:\n    def run(self):\n        return 2\n"
    # the AI lost the indentation: matched ignoring it, replacement re-indented to the file
    out = apply_edit(text, "def run(self):\n    return 1", "def run(self):\n    x = 2\n    return x")
    assert out == "class A:\n    def run(self):\n        x = 2\n        return x\n"


def test_missing_search_text_gets_a_closest_match_hint() -> None:
    text = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
    with pytest.raises(EditError) as err:
        apply_edit(text, "def sub(x, y):\n    return x - y", "...")
    assert "starts with 'def sub(x, y):'" in err.value.args[0]
    assert "lines 5-6" in err.value.args[0] and "def sub(a, b):\n    return a - b" in err.value.args[0]
    with pytest.raises(EditError) as err:
        apply_edit(text, "class Totally:\n    unrelated = True", "...")
    assert "most similar" not in err.value.args[0]


def test_apply_edits_reports_block_number() -> None:
    with pytest.raises(EditError, match="Edit block 2"):
        apply_edits("a\nb\n", [("a", "A"), ("zzz", "Z")])


def test_line_endings_and_bom_are_preserved() -> None:
    raw = "\ufeffline1\r\nline2\r\n"
    fmt = detect_format(raw)
    assert fmt.newline == "\r\n" and fmt.bom and fmt.final_newline
    internal = to_internal(raw)
    assert internal == "line1\nline2\n"
    assert to_file(apply_edit(internal, "line2", "line2\nline3"), fmt) == "\ufeffline1\r\nline2\r\nline3\r\n"
    lf = detect_format("a\nb")
    assert lf.newline == "\n" and not lf.final_newline and to_file("a\nb", lf) == "a\nb"


# ---------------------------------------------------------------- retrieval


def make_repo(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


REPO = {
    "app/main.py": "from fastapi import FastAPI\nfrom app.routes import users, orders\napp = FastAPI()\n",
    "app/routes/__init__.py": "",
    "app/routes/users.py": "from app.auth import hash_password\n\ndef register_user():\n    pass\n\ndef login():\n    pass\n",
    "app/routes/orders.py": "def list_orders():\n    return []\n",
    "app/auth.py": "import hashlib\n\ndef hash_password(p):\n    return hashlib.sha256(p.encode()).hexdigest()\n",
    "app/client.gen.ts": "// auto-generated, do not edit\nexport function registerUser() {}\nexport function login() {}\n",
    "README.md": "# Shop\nUsers can register and login.\n",
    "tests/test_users.py": "from app.routes.users import register_user\n\ndef test_register():\n    register_user()\n",
}


def test_tokenize() -> None:
    assert tokenize("Add JWT authentication to the registerUser endpoint") == ["jwt", "authe", "regis", "user",
                                                                             "endpo"]
    assert tokenize("Fix paginated listOrders()") == ["pagin", "list", "order"]
    # word families share one term
    assert len({tokenize(w)[0] for w in ("register", "registration", "registered", "Registers")}) == 1
    assert tokenize("pagination") == tokenize("paginate") == tokenize("Paginated")
    assert tokenize("tests testing tested") == ["test"] * 3 and tokenize("users") == tokenize("user")


def test_retrieve_ranks_and_explains(tmp_path: Path) -> None:
    make_repo(tmp_path, REPO)
    index = build_index(tmp_path, max_files=100, max_parse_bytes=100_000)
    ranked = retrieve("Fix the user registration endpoint", index.files, index.analyses,
                      entry_points=["app/main.py"], limit=10)
    paths = [c.path for c in ranked]
    assert paths[0] == "app/routes/users.py"
    assert "app/auth.py" in paths  # pulled in through the import graph
    assert any("imported by app/routes/users.py" in r for r in ranked[paths.index("app/auth.py")].reasons)
    assert paths.index("app/client.gen.ts") > paths.index("app/routes/users.py")  # generated file down-weighted
    assert "app/routes/orders.py" not in paths[:2]
    tests_first = retrieve("add tests for user registration", index.files, index.analyses, limit=3)
    assert "tests/test_users.py" in [c.path for c in tests_first]
    listing = repository_map(index.files, index.analyses, priority=paths, max_files=3)
    assert listing.splitlines()[0].startswith("app/routes/users.py [source") and "register_user" in listing
    assert listing.endswith("more file(s) not listed")


# ---------------------------------------------------------------- planning checks


EXISTING = {"app/main.py": {"category": "source", "size": 10, "text": "x"},
            "logo.png": {"category": "asset", "size": 10, "text": None},
            "big.py": {"category": "source", "size": 10**7, "text": None}}


def plan(*changes: tuple[str, str], **extra) -> ModificationPlan:
    return ModificationPlan(is_code_change_request=True, summary="s",
                            changes=[PlannedChange(path=p, action=a, description="d") for p, a in changes], **extra)


def test_finalize_plan() -> None:
    final = finalize_plan(plan(("app/main.py", "modify"), ("app/new.py", "create"), ("package-lock.json", "modify"),
                               ("./app\\main.py", "modify"), ("app/main.py", "create")),
                          existing=EXISTING, max_files=5, max_file_bytes=1000)
    assert [(c.path, c.action) for c in final.changes] == [("app/main.py", "modify"), ("app/new.py", "create")]
    assert any("lock file" in w for w in final.warnings) and any("listed twice" in w for w in final.warnings)
    created_existing = finalize_plan(plan(("app/main.py", "create")), existing=EXISTING, max_files=5,
                                     max_file_bytes=1000)
    assert created_existing.changes[0].action == "modify"
    for bad, message in [
        (plan(("missing.py", "modify")), "does not exist"),
        (plan(("../evil.py", "create")), "unsafe path"),
        (plan(("logo.png", "modify")), "binary"),
        (plan(("big.py", "modify")), "too large"),
        (plan(("APP/MAIN.py", "modify")), "letter case"),
        (plan(("tools/run.ps1", "create")), "unsafe path"),
        (plan(), "no file changes"),
        (plan(*[(f"f{i}.py", "create") for i in range(6)]), "limit is 5"),
        (ModificationPlan(is_code_change_request=False, rejection_reason="That is a poem request"), "poem"),
    ]:
        with pytest.raises(PlanningError, match=message):
            finalize_plan(bad, existing=EXISTING, max_files=5, max_file_bytes=1000)


def test_file_blocks_respect_budget() -> None:
    text, shown = file_blocks({"a.py": "a" * 50, "b.py": "b" * 500, "c.py": "c" * 10}, budget_chars=120)
    assert shown == ["a.py", "c.py"] and "b" * 50 not in text
    text, shown = file_blocks({"huge.py": "h" * 1000}, budget_chars=100)
    assert shown == ["huge.py"] and len(text) <= 100


# ---------------------------------------------------------------- validation


def test_validate_changes(tmp_path: Path) -> None:
    make_repo(tmp_path, REPO | {"requirements.txt": "fastapi\n", "app/broken.py": "def x(:\n",
                                "config.json": "{}", "package.json": json.dumps({"dependencies": {"react": "1"}})})
    index = build_index(tmp_path, max_files=100, max_parse_bytes=100_000)
    t = {f.path: f.text for f in index.files}
    report = validate_changes(index, {
        "app/routes/orders.py": t["app/routes/orders.py"], "app/broken.py": t["app/broken.py"],
        "app/main.py": t["app/main.py"],
        "config.json": "{}", "app/auth.py": t["app/auth.py"], "app/new.py": None, "web/App.jsx": None,
        "app/routes/users.py": t["app/routes/users.py"],
    }, {
        "app/routes/orders.py": "import requests\nimport os\nfrom app.auth import hash_password\n",
        "app/main.py": "def main(:\n",
        "app/broken.py": "def x(:\n    pass\n",
        "config.json": "{nope}",
        "app/auth.py": None,  # deleted, but app/routes/users.py still imports it
        "app/new.py": "import fastapi\nimport jwt\nKEY = 'AIza" + "x" * 35 + "'\n",
        "web/App.jsx": "import React from 'react';\nimport axios from 'axios';\nimport './a.css';\n"
                       "export default function App() { return <div/> }\n",
        "app/routes/users.py": t["app/routes/users.py"] + "\n",
    })
    errors = {(e["check"], e["file"]) for e in report["errors"]}
    assert errors == {("syntax", "app/main.py"), ("json", "config.json"), ("security", "app/new.py"),
                      ("deletion", "app/routes/users.py"), ("deletion", "app/routes/orders.py")}
    warnings = {(w["check"], w["file"], w["message"].split("'")[1] if "'" in w["message"] else "") for w in report["warnings"]}
    assert ("syntax", "app/broken.py", "") in warnings  # pre-existing error is only a warning
    assert ("dependencies", "app/routes/orders.py", "requests") in warnings
    assert ("dependencies", "app/new.py", "jwt") in warnings
    assert ("dependencies", "web/App.jsx", "axios") in warnings
    assert not any(w[2] in ("os", "fastapi", "react", "app") for w in warnings)
    assert report["passed"] is False and report["executed"] is False


def test_deleting_a_file_is_fine_when_its_importer_is_updated(tmp_path: Path) -> None:
    make_repo(tmp_path, REPO)
    index = build_index(tmp_path, max_files=100, max_parse_bytes=100_000)
    t = {f.path: f.text for f in index.files}
    report = validate_changes(index, {"app/auth.py": t["app/auth.py"], "app/routes/users.py": t["app/routes/users.py"]},
                              {"app/auth.py": None, "app/routes/users.py": "def register_user():\n    pass\n"})
    assert report["passed"] is True, report


def migration(rev: str, down: str | None) -> str:
    return f"revision = {rev!r}\ndown_revision = {down!r}\n\n\ndef upgrade():\n    pass\n"


def test_alembic_migrations_must_extend_the_head(tmp_path: Path) -> None:
    versions = "backend/app/alembic/versions"
    make_repo(tmp_path, {f"{versions}/a_init.py": migration("aaa", None), f"{versions}/b_next.py": migration("bbb", "aaa"),
                         f"{versions}/c_last.py": migration("ccc", "bbb")})
    index = build_index(tmp_path, max_files=100, max_parse_bytes=100_000)

    def check(rev: str, down: str | None) -> list[str]:
        report = validate_changes(index, {f"{versions}/new.py": None}, {f"{versions}/new.py": migration(rev, down)})
        return [e["message"] for e in report["errors"]]

    assert check("ddd", "ccc") == []
    assert "second head; set down_revision = 'ccc'" in check("ddd", "bbb")[0]   # the live failure
    assert "does not exist" in check("ddd", "zzz")[0]
    assert "already used" in check("bbb", "ccc")[0]
    assert "empty" in check("ddd", None)[0]
    # two new migrations chained onto each other are fine
    report = validate_changes(index, {f"{versions}/n1.py": None, f"{versions}/n2.py": None},
                              {f"{versions}/n1.py": migration("ddd", "ccc"), f"{versions}/n2.py": migration("eee", "ddd")})
    assert report["passed"], report["errors"]


# ---------------------------------------------------------------- diffs


def test_diffs_stats_and_flags() -> None:
    diff = unified_diff("a.py", "x = 1\ny = 2\n", "x = 1\ny = 3\nz = 4\n")
    assert diff.startswith("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n")
    assert diff_stats(diff) == (2, 1)
    created = unified_diff("n.py", None, "a\n")
    assert "new file" in created and "--- /dev/null" in created and diff_stats(created) == (1, 0)
    deleted = unified_diff("d.py", "a\nb\n", None)
    assert "+++ /dev/null" in deleted and diff_stats(deleted) == (0, 2)
    assert "No newline at end of file" in unified_diff("c.py", "a", "b")
    old = "\n".join(f"line {i}" for i in range(30)) + "\n"
    assert change_flags("modify", old, 25, replace_ratio=0.6) == ["replace"]
    assert change_flags("modify", old, 5, replace_ratio=0.6) == []
    assert change_flags("modify", "a\nb\n", 2, replace_ratio=0.6) == []  # small files never count as replaced
    assert change_flags("delete", old, 30, replace_ratio=0.6) == ["delete"]


# ---------------------------------------------------------------- free-tier request size limits

TOO_LARGE = {"provider": "groq", "model": "openai/gpt-oss-120b", "error_kind": "bad_request",
             "message": "Request too large for model on tokens per minute (TPM): Limit 8000, Requested 16558"}


class SizeLimitedAI:
    """Refuses (like every free provider at once) any request whose text is over ``limit`` characters."""

    def __init__(self, limit: int, *, other_failure: dict | None = None) -> None:
        self.limit, self.other_failure, self.sizes = limit, other_failure, []

    def _check(self, request) -> None:  # noqa: ANN001
        from app.core.exceptions import AIUnavailableError

        size = sum(len(m.content) for m in request.messages)
        self.sizes.append(size)
        if self.other_failure:
            raise AIUnavailableError("All AI providers failed", details={"attempts": [self.other_failure]})
        if size > self.limit:
            raise AIUnavailableError("All AI providers failed", details={"attempts": [
                {"provider": "gemini", "model": "g", "error_kind": "quota_exhausted", "message": "quota"}, TOO_LARGE]})

    async def complete(self, request, ctx):  # noqa: ANN001, ANN201
        from app.services.llm.base_provider import CompletionResult

        self._check(request)
        return CompletionResult(provider="groq", model="m", text=block("a = 1", "a = 2"), finish_reason="stop")

    async def complete_json(self, request, schema, ctx):  # noqa: ANN001, ANN201
        from app.services.llm.base_provider import CompletionResult
        from app.services.llm.provider_manager import StructuredResult

        self._check(request)
        plan = schema.model_validate({"is_code_change_request": True, "summary": "s",
                                      "changes": [{"path": "a.py", "action": "modify", "description": "d"}]})
        return StructuredResult(plan, CompletionResult(provider="groq", model="m", text="{}"), 1)


def test_too_large_detection() -> None:
    from app.core.exceptions import AIUnavailableError
    from app.services.modification.request_budget import too_large

    def err(*attempts: dict) -> AIUnavailableError:
        return AIUnavailableError("All AI providers failed", details={"attempts": list(attempts)})

    assert too_large(err({"error_kind": "quota_exhausted", "message": "quota"}, TOO_LARGE))
    assert too_large(err({"error_kind": "bad_request", "message": "This model's maximum context length is 8192"}))
    assert not too_large(err({"error_kind": "bad_request", "message": "unsupported parameter: temperature"}))
    assert not too_large(err({"error_kind": "quota_exhausted", "message": "Request too large"}))
    assert not too_large(err())


def test_planning_shrinks_context_until_the_request_fits() -> None:
    import asyncio

    from app.services.modification.change_planner import request_plan

    contents = {f"src/f{i}.py": "x = 1\n" * 1000 for i in range(8)}  # 48k chars of code
    repo_map = "\n".join(f"src/f{i}.py [source, 1000 lines] :: x" for i in range(2000))
    ai = SizeLimitedAI(limit=20_000)
    shrinks: list[int] = []
    out, shown, rounds = asyncio.run(request_plan(
        ai, None, prompt="change x", brief="b", repo_map=repo_map, contents=contents, read_file=lambda p: None,
        budget_chars=40_000, on_shrink=shrinks.append))
    assert shrinks == [20_000, 10_000] and rounds == 1
    assert ai.sizes[-1] <= 20_000 < ai.sizes[0]
    assert 0 < len(shown) < len(contents)  # fewer files in full, but still the best ones first
    assert shown[0] == "src/f0.py"


def test_shrinking_is_bounded_and_only_for_size_refusals() -> None:
    import asyncio

    from app.core.exceptions import AIUnavailableError
    from app.services.modification.change_planner import request_plan
    from app.services.modification.patch_generator import edit_file

    contents = {"a.py": "a = 1\n" * 5000}
    ai = SizeLimitedAI(limit=100)  # never fits: at most 2 smaller retries, then the real error
    with pytest.raises(AIUnavailableError):
        asyncio.run(request_plan(ai, None, prompt="p", brief="b", repo_map="", contents=contents,
                                 read_file=lambda p: None, budget_chars=40_000))
    assert len(ai.sizes) == 3
    quota = SizeLimitedAI(limit=10**9, other_failure={"error_kind": "quota_exhausted", "message": "daily quota"})
    with pytest.raises(AIUnavailableError):
        asyncio.run(request_plan(quota, None, prompt="p", brief="b", repo_map="", contents=contents,
                                 read_file=lambda p: None, budget_chars=40_000))
    assert len(quota.sizes) == 1  # a quota failure is not retried with a smaller request
    # Edits shrink the related-file context; the file being edited is always sent whole.
    editor = SizeLimitedAI(limit=12_000)
    related = {"b.py": "b = 2\n" * 3000, "c.py": "c = 3\n" * 500}
    result = asyncio.run(edit_file(editor, None, request="r", plan_text="p", path="a.py", description="d",
                                   current="a = 1\n", related=related, context_chars=20_000,
                                   max_output_tokens=4000, retries=0))
    assert result.content == "a = 2\n" and len(editor.sizes) == 2 and editor.sizes[-1] <= 12_000


def test_tests_that_load_the_package_root_are_related(tmp_path: Path) -> None:
    """Seen live on expressjs/cors: test/test.js does ``require('..')``, which Node resolves via "main"."""
    from app.services.code_analysis.context_retriever import is_test_path
    from app.services.code_analysis.dependency_analyzer import internal_import_graph, package_mains

    files = {
        "package.json": json.dumps({"name": "x", "main": "./lib/index.js"}),
        "lib/index.js": "module.exports = function () {}\n",
        "test/test.js": "var x = require('..')\n",
        "packages/ui/package.json": json.dumps({"main": "src/main"}),
        "packages/ui/src/main.ts": "export const a = 1\n",
        "packages/ui/__tests__/a.js": "const ui = require('../')\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8", newline="\n")
    index = build_index(tmp_path, max_files=100, max_parse_bytes=100_000)
    mains = package_mains(index.files)
    assert mains == {"": "lib/index.js", "packages/ui": "packages/ui/src/main.ts"}
    graph = internal_import_graph(index.analyses, mains)
    assert graph["test/test.js"] == ["lib/index.js"]
    assert graph["packages/ui/__tests__/a.js"] == ["packages/ui/src/main.ts"]
    assert internal_import_graph(index.analyses).get("test/test.js") is None  # without mains: unresolved
    assert all(is_test_path(p) for p in ("test/test.js", "a/__tests__/b.js", "spec/x.rb", "tests/t.py", "x.spec.ts"))
    assert not any(is_test_path(p) for p in ("lib/index.js", "src/testing_utils.py", "latest/x.js"))
