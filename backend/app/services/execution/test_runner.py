"""Turn test-runner and linter output into structured results.

Sources, most reliable first: pytest's JUnit XML report; then the summary lines of the common
JavaScript runners (node --test, mocha, jest, vitest, tap) and pytest's own summary line; linters
(ruff concise format, eslint). The output is produced by project code, so it is untrusted text: the
parsers only extract numbers and short strings, with size caps.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REPORT_MAX_BYTES = 5_000_000
MAX_FAILURES = 50
MESSAGE_CHARS = 1500


def _counts(**values: int | None) -> dict[str, int]:
    return {k: int(v or 0) for k, v in values.items()}


def parse_junit(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.stat().st_size > REPORT_MAX_BYTES:
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return None
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    failures: list[dict[str, Any]] = []
    for suite in suites:
        for key in totals:
            try:
                totals[key] += int(suite.get(key, 0))
            except ValueError:
                pass
        for case in suite.iter("testcase"):
            for tag in ("failure", "error"):
                node = case.find(tag)
                if node is not None and len(failures) < MAX_FAILURES:
                    classname = case.get("classname", "")
                    failures.append({
                        "test": f"{classname}::{case.get('name', '')}".strip(":"),
                        "kind": tag,
                        "message": (node.get("message") or "")[:MESSAGE_CHARS],
                        "details": (node.text or "")[-MESSAGE_CHARS:],
                        "file": case.get("file") or (classname.replace(".", "/") + ".py" if classname else None),
                        "line": int(case.get("line")) + 1 if (case.get("line") or "").isdigit() else None,
                    })
    failed = totals["failures"]
    errors = totals["errors"]
    passed = max(0, totals["tests"] - failed - errors - totals["skipped"])
    return {"framework": "pytest", "source": "junit-xml",
            "summary": _counts(total=totals["tests"], passed=passed, failed=failed, errors=errors,
                               skipped=totals["skipped"]),
            "failures": failures}


PYTEST_SUMMARY = re.compile(r"^=+ (.*?) in [\d.]+s(?: \([^)]*\))? =+$", re.M)
PYTEST_PART = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)")
PYTEST_FAILED_LINE = re.compile(r"^(FAILED|ERROR) (\S+?)(?: - (.*))?$", re.M)
NODE_TAP = {k: re.compile(rf"^[#ℹ] {k} (\d+)$", re.M) for k in ("tests", "pass", "fail", "skipped", "todo", "cancelled")}
NODE_NOT_OK = re.compile(r"^\s*not ok \d+ - (.+)$", re.M)
NODE_FAIL_SYMBOL = re.compile(r"^\s*✖ (.+?) \(\d+(?:\.\d+)?m?s\)$", re.M)
MOCHA = {k: re.compile(rf"^\s*(\d+) {k}\b", re.M) for k in ("passing", "failing", "pending")}
MOCHA_FAILURE = re.compile(r"^\s{2}(\d+)\) (.+)$", re.M)
JEST = re.compile(r"^Tests:\s+(.*)$", re.M)
JEST_FAILED_TEST = re.compile(r"^\s*● (.+)$", re.M)
VITEST = re.compile(r"^\s*Tests\s+(.*?)\s*\((\d+)\)\s*$", re.M)


def parse_test_output(text: str) -> dict[str, Any] | None:
    """Best-effort summary from the console output of a test command."""
    last = None
    for last in PYTEST_SUMMARY.finditer(text):
        pass
    if last and PYTEST_PART.search(last.group(1)):
        parts = {name: int(n) for n, name in PYTEST_PART.findall(last.group(1))}
        failed, errors = parts.get("failed", 0), parts.get("errors", parts.get("error", 0))
        passed, skipped = parts.get("passed", 0), parts.get("skipped", 0)
        failures = [{"test": m.group(2), "kind": m.group(1).lower(), "message": (m.group(3) or "")[:MESSAGE_CHARS]}
                    for m in PYTEST_FAILED_LINE.finditer(text)][:MAX_FAILURES]
        return {"framework": "pytest", "source": "console",
                "summary": _counts(total=passed + failed + errors + skipped, passed=passed, failed=failed,
                                   errors=errors, skipped=skipped), "failures": failures}
    jest = list(JEST.finditer(text))
    if jest:
        line = jest[-1].group(1)
        get = lambda word: int(m.group(1)) if (m := re.search(rf"(\d+) {word}", line)) else 0  # noqa: E731
        failures = [{"test": m.group(1).strip(), "kind": "failure", "message": ""}
                    for m in JEST_FAILED_TEST.finditer(text)][:MAX_FAILURES]
        return {"framework": "jest", "source": "console",
                "summary": _counts(total=get("total"), passed=get("passed"), failed=get("failed"), errors=0,
                                   skipped=get("skipped") + get("todo")), "failures": failures}
    vitest = list(VITEST.finditer(text))
    if vitest:
        line, total = vitest[-1].group(1), int(vitest[-1].group(2))
        get = lambda word: int(m.group(1)) if (m := re.search(rf"(\d+) {word}", line)) else 0  # noqa: E731
        return {"framework": "vitest", "source": "console",
                "summary": _counts(total=total, passed=get("passed"), failed=get("failed"), errors=0,
                                   skipped=get("skipped")), "failures": []}
    if NODE_TAP["pass"].search(text) and NODE_TAP["fail"].search(text):
        last_int = lambda rx: int(rx.findall(text)[-1]) if rx.findall(text) else 0  # noqa: E731
        failures = [{"test": m.group(1).strip(), "kind": "failure", "message": ""}
                    for m in NODE_NOT_OK.finditer(text)]
        if not failures:
            failures = [{"test": m.group(1).strip(), "kind": "failure", "message": ""}
                        for m in NODE_FAIL_SYMBOL.finditer(text)]
        failed = last_int(NODE_TAP["fail"])
        return {"framework": "node:test", "source": "console",
                "summary": _counts(total=last_int(NODE_TAP["tests"]), passed=last_int(NODE_TAP["pass"]),
                                   failed=failed, errors=last_int(NODE_TAP["cancelled"]),
                                   skipped=last_int(NODE_TAP["skipped"]) + last_int(NODE_TAP["todo"])),
                "failures": _dedupe(failures)[:MAX_FAILURES] if failed else []}
    passing = MOCHA["passing"].findall(text)
    if passing:
        failing = MOCHA["failing"].findall(text)
        pending = MOCHA["pending"].findall(text)
        p, f, s = int(passing[-1]), int(failing[-1]) if failing else 0, int(pending[-1]) if pending else 0
        failures = [{"test": m.group(2).strip(), "kind": "failure", "message": ""}
                    for m in MOCHA_FAILURE.finditer(text)][:MAX_FAILURES]
        return {"framework": "mocha", "source": "console",
                "summary": _counts(total=p + f + s, passed=p, failed=f, errors=0, skipped=s),
                "failures": _dedupe(failures)}
    return None


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for item in items:
        if item["test"] not in seen:
            seen.add(item["test"])
            out.append(item)
    return out


RUFF_LINE = re.compile(r"^(?P<file>[^\s:][^:\n]*):(?P<line>\d+):(?P<col>\d+): (?P<code>[A-Z]+\d+) (?P<msg>.+)$", re.M)
ESLINT_TOTAL = re.compile(r"✖ (\d+) problems? \((\d+) errors?, (\d+) warnings?\)")
ESLINT_FILE_LINE = re.compile(r"^\s+(\d+):(\d+)\s+(error|warning)\s+(.+?)\s{2,}(\S+)$", re.M)


def parse_lint_output(text: str) -> dict[str, Any] | None:
    items = [{"file": m["file"].strip(), "line": int(m["line"]), "column": int(m["col"]), "code": m["code"],
              "message": m["msg"][:300]} for m in RUFF_LINE.finditer(text)]
    if items or re.search(r"All checks passed!", text):
        return {"tool": "ruff", "problems": len(items), "items": items[:200]}
    total = ESLINT_TOTAL.search(text)
    if total:
        items = [{"line": int(m.group(1)), "column": int(m.group(2)), "severity": m.group(3),
                  "message": m.group(4)[:300], "code": m.group(5)} for m in ESLINT_FILE_LINE.finditer(text)]
        return {"tool": "eslint", "problems": int(total.group(1)), "errors": int(total.group(2)),
                "warnings": int(total.group(3)), "items": items[:200]}
    return None


def summarize_results(kind: str, stdout: str, stderr: str, report: Path | None) -> dict[str, Any] | None:
    if kind == "test":
        return (parse_junit(report) if report is not None else None) or parse_test_output(stdout + "\n" + stderr)
    if kind == "lint":
        return parse_lint_output(stdout + "\n" + stderr)
    return None
