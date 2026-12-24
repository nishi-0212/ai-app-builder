"""Checks a generated file before it is saved: does it parse, and does it use names that exist?

A file the AI had to write in several parts (because its answer was cut off) can come back joined with a few
characters lost at the join, e.g. ``seller_state: SEATE`` instead of ``seller_state: SELLER_STATE``. Brackets
still balance and the file may even parse, but the page crashes when it runs. These checks find that:

* JavaScript (``.js``/``.mjs``/``.cjs``): parsed with Tree-sitter; names that are used but declared nowhere in
  the file and are not a built-in of browsers or Node.js. A name in CAPITALS, or one that looks like a misspelt
  name of the file, is a problem; any other unknown name may be a global from a library the page loads, so it is
  only a note.
* Python: parsed with ``ast``; names that are read but bound nowhere in the module and are not built-ins.

The check is per file and ignores scopes (a name declared anywhere in the file counts), so it can miss a
mistake but rarely reports a false one.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from app.services.code_analysis import tree_sitter_support

JS_SUFFIXES = (".js", ".mjs", ".cjs")

JS_GLOBALS = frozenset("""
undefined NaN Infinity globalThis arguments eval isNaN isFinite parseInt parseFloat encodeURI encodeURIComponent
decodeURI decodeURIComponent escape unescape Object Function Array Number Boolean String Symbol BigInt Math JSON
Date RegExp Error TypeError RangeError SyntaxError ReferenceError EvalError URIError AggregateError Promise Proxy
Reflect Map Set WeakMap WeakSet WeakRef FinalizationRegistry ArrayBuffer SharedArrayBuffer DataView Atomics
Int8Array Uint8Array Uint8ClampedArray Int16Array Uint16Array Int32Array Uint32Array Float32Array Float64Array
BigInt64Array BigUint64Array Intl structuredClone queueMicrotask setTimeout clearTimeout setInterval clearInterval
setImmediate clearImmediate console fetch Request Response Headers FormData URL URLSearchParams AbortController
AbortSignal Blob File FileReader TextEncoder TextDecoder crypto performance atob btoa WebSocket EventSource
Event CustomEvent EventTarget MessageChannel BroadcastChannel Worker
window self document navigator location history localStorage sessionStorage alert confirm prompt open close
print requestAnimationFrame cancelAnimationFrame requestIdleCallback cancelIdleCallback getComputedStyle
matchMedia scrollTo scrollBy innerWidth innerHeight devicePixelRatio screen customElements indexedDB caches
Image Audio Option Node Element HTMLElement HTMLInputElement HTMLFormElement HTMLSelectElement
HTMLTextAreaElement HTMLButtonElement HTMLTableElement HTMLCanvasElement DocumentFragment NodeList
MutationObserver IntersectionObserver ResizeObserver DOMParser XMLSerializer XMLHttpRequest KeyboardEvent
MouseEvent InputEvent SubmitEvent Notification Clipboard ClipboardItem CSS Range Selection getSelection
require module exports __dirname __filename process Buffer global
""".split())

PY_BUILTINS = frozenset(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__package__",
                                           "__loader__", "__builtins__", "__path__", "__annotations__", "__dict__",
                                           "__class__", "__module__", "__qualname__"}


@dataclass
class CheckResult:
    problems: list[str] = field(default_factory=list)  # must be fixed before the file is used
    notes: list[str] = field(default_factory=list)  # worth knowing, not proof of a mistake

    @property
    def ok(self) -> bool:
        return not self.problems


def check_code(path: str, content: str) -> CheckResult:
    suffix = PurePosixPath(path.lower()).suffix
    if suffix in JS_SUFFIXES:
        return _check_js(content)
    if suffix == ".py":
        return _check_python(content)
    return CheckResult()


# ---- JavaScript ----------------------------------------------------------------------------------------------


def _binding_names(node) -> list[str]:  # noqa: ANN001 - a tree_sitter.Node
    kind = node.type
    if kind in ("identifier", "shorthand_property_identifier_pattern"):
        return [node.text.decode("utf-8", "replace")]
    if kind == "pair_pattern":
        value = node.child_by_field_name("value")
        return _binding_names(value) if value is not None else []
    if kind == "assignment_pattern":
        left = node.child_by_field_name("left")
        return _binding_names(left) if left is not None else []
    if kind in ("object_pattern", "array_pattern", "rest_pattern", "formal_parameters", "object_assignment_pattern"):
        return [name for child in node.named_children for name in _binding_names(child)]
    return []


def _js_names(root) -> tuple[set[str], dict[str, int]]:  # noqa: ANN001
    """(declared names, used names with the first line each is used on)."""
    declared: set[str] = set()
    used: dict[str, int] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in ("variable_declarator", "function_declaration", "function_expression", "function",
                    "generator_function_declaration", "generator_function", "class_declaration", "class"):
            name = node.child_by_field_name("name")
            if name is not None:
                declared.update(_binding_names(name))
        if kind in ("formal_parameters",):
            declared.update(_binding_names(node))
        elif kind == "arrow_function":
            single = node.child_by_field_name("parameter")
            if single is not None:
                declared.update(_binding_names(single))
        elif kind == "catch_clause":
            param = node.child_by_field_name("parameter")
            if param is not None:
                declared.update(_binding_names(param))
        elif kind == "for_in_statement":
            left = node.child_by_field_name("left")
            if left is not None:
                declared.update(_binding_names(left))
        elif kind in ("import_specifier", "namespace_import", "import_clause"):
            declared.update(c.text.decode("utf-8", "replace") for c in node.named_children if c.type == "identifier")
        elif kind == "assignment_expression":  # x = 1 without a declaration still creates x
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                declared.add(left.text.decode("utf-8", "replace"))
        elif kind in ("identifier", "shorthand_property_identifier"):
            used.setdefault(node.text.decode("utf-8", "replace"), node.start_point[0] + 1)
        stack.extend(node.children)
    return declared, used


def _looks_misspelt(name: str, declared: set[str]) -> str | None:
    """The declared name this one looks like a damaged copy of, if any."""
    if len(name) < 3:
        return None
    matches = difflib.get_close_matches(name, list(declared), n=1, cutoff=0.75)
    return matches[0] if matches else None


def _check_js(content: str) -> CheckResult:
    result = CheckResult()
    tree = tree_sitter_support.parse("file.js", content.encode("utf-8"))
    if tree is None:
        return result
    error = tree_sitter_support.first_error(tree)
    if error:
        result.problems.append(f"JavaScript syntax error on line {error[0]} ({error[1]})")
        return result
    declared, used = _js_names(tree.root_node)
    for name, line in sorted(used.items(), key=lambda item: item[1]):
        if name in declared or name in JS_GLOBALS:
            continue
        similar = _looks_misspelt(name, declared)
        if similar:
            result.problems.append(f"'{name}' on line {line} is not defined (did you mean '{similar}'?)")
        elif re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", name):
            result.problems.append(f"'{name}' on line {line} is not defined")
        else:
            result.notes.append(f"'{name}' on line {line} is not declared in this file (a library global?)")
    return result


# ---- Python ----------------------------------------------------------------------------------------------------


def _check_python(content: str) -> CheckResult:
    result = CheckResult()
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        result.problems.append(f"Python syntax error on line {exc.lineno}: {exc.msg}")
        return result
    bound: set[str] = set()
    loads: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            return result  # names come from elsewhere: cannot tell
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                loads.setdefault(node.id, node.lineno)
            else:
                bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
        elif hasattr(ast, "TypeVar") and isinstance(node, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple)):
            bound.add(node.name)
    for name, line in sorted(loads.items(), key=lambda item: item[1]):
        if name not in bound and name not in PY_BUILTINS:
            similar = _looks_misspelt(name, bound)
            hint = f" (did you mean '{similar}'?)" if similar else ""
            result.problems.append(f"'{name}' on line {line} is not defined{hint}")
    return result
