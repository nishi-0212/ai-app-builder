"""Per-file syntax-aware analysis: symbols, imports, API routes, database models, entry points.

* Python: the standard ``ast`` module (exact, no execution).
* JavaScript / TypeScript / JSX / TSX: Tree-sitter.
* Prisma schemas: a small line parser.

New languages plug in by adding an analyser to ``ANALYZERS``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.services.code_analysis import tree_sitter_support as tsx

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head"}
MAX_SYMBOLS_PER_FILE = 400


@dataclass
class FileAnalysis:
    parse_status: str = "parsed"  # parsed | syntax_error | unsupported | skipped
    symbols: list[dict[str, Any]] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    routes: list[dict[str, Any]] = field(default_factory=list)
    models: list[dict[str, Any]] = field(default_factory=list)
    entry_hints: list[str] = field(default_factory=list)
    error: str | None = None

    def facts(self) -> dict[str, Any] | None:
        data = {k: v for k, v in (("routes", self.routes), ("models", self.models),
                                   ("entry_hints", self.entry_hints)) if v}
        if self.error:
            data["error"] = self.error
        return data or None


# ---- Python -----------------------------------------------------------------------------------------


def _const_str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _python_router_prefixes(tree: ast.Module) -> dict[str, str]:
    """``router = APIRouter(prefix="/items")`` / ``bp = Blueprint(..., url_prefix="/x")`` -> {name: prefix}."""
    prefixes: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            ctor = _dotted(node.value.func).rsplit(".", 1)[-1]
            if ctor in ("APIRouter", "Blueprint"):
                for kw in node.value.keywords:
                    if kw.arg in ("prefix", "url_prefix") and _const_str(kw.value):
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                prefixes[target.id] = _const_str(kw.value)  # type: ignore[assignment]
    return prefixes


def _model_kind(node: ast.ClassDef, *, uses_sqlmodel: bool = False) -> str | None:
    bases = [_dotted(b) for b in node.bases]
    keywords = {kw.arg: kw.value for kw in node.keywords}
    body_names = {t.id for stmt in node.body if isinstance(stmt, ast.Assign)
                  for t in stmt.targets if isinstance(t, ast.Name)}
    if any(b.endswith("DeclarativeBase") or b == "declarative_base" for b in bases):
        return None  # the declarative base itself
    if "__tablename__" in body_names:
        return "sqlalchemy"
    if any(b in ("models.Model", "django.db.models.Model") for b in bases):
        return "django"
    if any(b.endswith("db.Model") for b in bases):
        return "flask-sqlalchemy"
    table = keywords.get("table")
    if isinstance(table, ast.Constant) and table.value is True and (
            uses_sqlmodel or "SQLModel" in [b.rsplit(".", 1)[-1] for b in bases]):
        return "sqlmodel"  # table models usually inherit SQLModel through their own base classes"
    if any(b.rsplit(".", 1)[-1] in ("Document", "DynamicDocument") for b in bases):
        return "mongo-document"
    if "Base" in bases and any(isinstance(s, ast.AnnAssign) for s in node.body):
        return "sqlalchemy"
    return None


def analyze_python(path: str, text: str) -> FileAnalysis:
    result = FileAnalysis()
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError) as exc:
        line = getattr(exc, "lineno", None)
        return FileAnalysis(parse_status="syntax_error", error=f"line {line}: {getattr(exc, 'msg', exc)}")
    prefixes = _python_router_prefixes(tree)

    def add_symbol(node: ast.AST, kind: str, parent: str | None = None) -> None:
        if len(result.symbols) < MAX_SYMBOLS_PER_FILE:
            entry = {"name": node.name, "kind": kind, "line": node.lineno,  # type: ignore[attr-defined]
                     "end_line": getattr(node, "end_lineno", node.lineno)}  # type: ignore[attr-defined]
            if parent:
                entry["parent"] = parent
            result.symbols.append(entry)

    def routes_from(func: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for deco in func.decorator_list:
            if not isinstance(deco, ast.Call) or not isinstance(deco.func, ast.Attribute):
                continue
            owner, attr = _dotted(deco.func.value), deco.func.attr
            route = _const_str(deco.args[0]) if deco.args else None
            if route is None:
                route = next((_const_str(k.value) for k in deco.keywords if k.arg in ("path", "rule")), None)
            if route is None:
                continue
            if attr in HTTP_METHODS or attr in ("websocket", "api_route"):
                methods = [attr.upper()] if attr in HTTP_METHODS else [attr.upper()]
            elif attr == "route":
                listed = next((k.value for k in deco.keywords if k.arg == "methods"), None)
                methods = [_const_str(e) or "?" for e in listed.elts] if isinstance(listed, (ast.List, ast.Tuple)) else ["GET"]
            else:
                continue
            prefix = prefixes.get(owner, "")
            for method in methods:
                result.routes.append({"method": method.upper(), "path": prefix + route, "handler": func.name,
                                      "line": func.lineno})

    uses_sqlmodel = any(
        (isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "sqlmodel")
        or (isinstance(n, ast.Import) and any(a.name.split(".")[0] == "sqlmodel" for a in n.names))
        for n in tree.body)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_symbol(node, "function")
            routes_from(node)
        elif isinstance(node, ast.ClassDef):
            add_symbol(node, "class")
            kind = _model_kind(node, uses_sqlmodel=uses_sqlmodel)
            if kind:
                result.models.append({"name": node.name, "kind": kind, "line": node.lineno})
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add_symbol(item, "method", node.name)
                    routes_from(item)
        elif isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and _dotted(node.test.left) == "__name__":
            if any(_const_str(c) == "__main__" for c in node.test.comparators):
                result.entry_hints.append("runs as a script (__main__ guard)")
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            ctor = _dotted(node.value.func).rsplit(".", 1)[-1]
            if ctor in ("FastAPI", "Flask", "Starlette", "Quart", "Sanic"):
                result.entry_hints.append(f"creates the {ctor} application")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            result.imports.append("." * node.level + (node.module or ""))
        elif isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name in ("uvicorn.run", "app.run") or name.endswith("execute_from_command_line"):
                result.entry_hints.append(f"calls {name}()")
            elif name.rsplit(".", 1)[-1] in ("path", "re_path") and PurePosixPath(path).name == "urls.py":
                route = _const_str(node.args[0]) if node.args else None
                if route is not None:
                    result.routes.append({"method": "ANY", "path": "/" + route.lstrip("^/"), "handler":
                                          _dotted(node.args[1]) if len(node.args) > 1 else "", "line": node.lineno})
    result.imports = sorted(set(result.imports))
    result.entry_hints = sorted(set(result.entry_hints))
    return result


# ---- JavaScript / TypeScript (Tree-sitter) ---------------------------------------------------------------


def _text(node) -> str:  # noqa: ANN001
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text is not None else ""


def _string_value(node) -> str | None:  # noqa: ANN001
    if node is None:
        return None
    if node.type == "string":
        return _text(node)[1:-1]
    if node.type == "template_string" and "${" not in _text(node):
        return _text(node)[1:-1]
    return None


def _contains_jsx(node) -> bool:  # noqa: ANN001
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in ("jsx_element", "jsx_self_closing_element", "jsx_fragment"):
            return True
        stack.extend(current.children)
    return False


def _decorator_call(decorator) -> tuple[str, str | None]:  # noqa: ANN001
    """'@Get("x")' -> ("Get", "x"); '@Entity()' -> ("Entity", None)."""
    expr = next((c for c in decorator.children if c.type in ("call_expression", "identifier")), None)
    if expr is None:
        return "", None
    if expr.type == "identifier":
        return _text(expr), None
    name = _text(expr.child_by_field_name("function")).rsplit(".", 1)[-1]
    args = expr.child_by_field_name("arguments")
    first = next((c for c in args.named_children), None) if args is not None else None
    return name, _string_value(first)


def analyze_javascript(path: str, text: str) -> FileAnalysis:
    source = text.encode("utf-8")
    tree = tsx.parse(path, source)
    if tree is None:
        return FileAnalysis(parse_status="unsupported")
    result = FileAnalysis()
    error = tsx.first_error(tree)
    if error:
        result.parse_status = "syntax_error"
        result.error = f"line {error[0]}: {error[1]}"
    is_component_file = PurePosixPath(path).suffix.lower() in (".jsx", ".tsx")

    def line(node) -> int:  # noqa: ANN001
        return node.start_point[0] + 1

    def add(name: str, kind: str, node, parent: str | None = None, exported: bool = False) -> None:  # noqa: ANN001
        if not name or len(result.symbols) >= MAX_SYMBOLS_PER_FILE:
            return
        entry: dict[str, Any] = {"name": name, "kind": kind, "line": line(node), "end_line": node.end_point[0] + 1}
        if parent:
            entry["parent"] = parent
        if exported:
            entry["exported"] = True
        result.symbols.append(entry)

    def function_kind(name: str, body) -> str:  # noqa: ANN001
        if name[:1].isupper() and (is_component_file or _contains_jsx(body)):
            return "component"
        return "function"

    stack: list[tuple[Any, str | None]] = [(tree.root_node, None)]
    while stack:
        node, current_class = stack.pop()
        kind = node.type
        exported = node.parent is not None and node.parent.type == "export_statement"
        if kind == "import_statement":
            value = _string_value(node.child_by_field_name("source"))
            if value:
                result.imports.append(value)
        elif kind == "export_statement" and node.child_by_field_name("source") is not None:
            value = _string_value(node.child_by_field_name("source"))
            if value:
                result.imports.append(value)
        elif kind in ("function_declaration", "generator_function_declaration"):
            name = _text(node.child_by_field_name("name"))
            add(name, function_kind(name, node), node, exported=exported)
        elif kind in ("class_declaration", "abstract_class_declaration"):
            name = _text(node.child_by_field_name("name"))
            add(name, "class", node, exported=exported)
            heritage = next((c for c in node.children if c.type == "class_heritage"), None)
            if heritage is not None and re.search(r"\bextends\s+(Model|Sequelize\.Model|BaseEntity)\b", _text(heritage)):
                result.models.append({"name": name, "kind": "orm-class", "line": line(node)})
            decorators = [_decorator_call(c) for c in node.children if c.type == "decorator"]
            if node.parent is not None and node.parent.type == "export_statement":
                decorators += [_decorator_call(c) for c in node.parent.children if c.type == "decorator"]
            if any(d[0] == "Entity" for d in decorators):
                result.models.append({"name": name, "kind": "typeorm", "line": line(node)})
            controller = next((d for d in decorators if d[0] == "Controller"), None)
            body = node.child_by_field_name("body")
            if body is not None:
                # Method decorators are either children of the method or the siblings just before it.
                pending: list = []
                for child in body.named_children:
                    if child.type == "decorator":
                        pending.append(child)
                        continue
                    if child.type == "method_definition":
                        method_name = _text(child.child_by_field_name("name"))
                        add(method_name, "method", child, parent=name)
                        method_decorators = pending + [c for c in child.children if c.type == "decorator"]
                        if controller is not None:
                            for deco in method_decorators:
                                verb, sub = _decorator_call(deco)
                                if verb.lower() in HTTP_METHODS:
                                    base = "/" + (controller[1] or "").strip("/")
                                    full = (base.rstrip("/") + "/" + (sub or "").strip("/")).rstrip("/") or "/"
                                    result.routes.append({"method": verb.upper(), "path": full,
                                                          "handler": f"{name}.{method_name}", "line": line(child)})
                    pending = []
                continue
        elif kind == "variable_declarator":
            value = node.child_by_field_name("value")
            name = _text(node.child_by_field_name("name"))
            if value is not None and value.type in ("arrow_function", "function_expression", "function"):
                exported_decl = node.parent is not None and node.parent.parent is not None \
                    and node.parent.parent.type == "export_statement"
                add(name, function_kind(name, value), node, exported=exported_decl)
        elif kind in ("interface_declaration", "type_alias_declaration", "enum_declaration"):
            add(_text(node.child_by_field_name("name")), kind.split("_")[0], node, exported=exported)
        elif kind == "call_expression":
            func = node.child_by_field_name("function")
            args = node.child_by_field_name("arguments")
            first = args.named_children[0] if args is not None and args.named_children else None
            func_text = _text(func)
            if func_text in ("createRoot", "ReactDOM.render", "render", "ReactDOM.createRoot", "createApp") or \
                    func_text.endswith(".listen"):
                result.entry_hints.append(f"calls {func_text}()")
            if func_text == "require" and _string_value(first):
                result.imports.append(_string_value(first))  # type: ignore[arg-type]
            elif func is not None and func.type == "member_expression":
                prop = _text(func.child_by_field_name("property"))
                obj = _text(func.child_by_field_name("object"))
                route = _string_value(first)
                if prop.lower() in HTTP_METHODS | {"all"} and route is not None and route.startswith("/") \
                        and re.match(r"^(app|router|server|api|routes?|\w*[Rr]outer)$", obj):
                    result.routes.append({"method": prop.upper(), "path": route, "handler": obj, "line": line(node)})
                elif prop == "model" and _string_value(first) and obj in ("mongoose", "connection", "db"):
                    result.models.append({"name": _string_value(first), "kind": "mongoose", "line": line(node)})
                elif prop == "define" and _string_value(first) and "sequelize" in obj.lower():
                    result.models.append({"name": _string_value(first), "kind": "sequelize", "line": line(node)})
            elif func_text == "model" and _string_value(first):
                result.models.append({"name": _string_value(first), "kind": "mongoose", "line": line(node)})
        for child in reversed(node.children):
            stack.append((child, current_class))
    result.imports = sorted(set(result.imports))
    result.entry_hints = sorted(set(result.entry_hints))
    return result


# ---- Prisma ----------------------------------------------------------------------------------------------------


def analyze_prisma(path: str, text: str) -> FileAnalysis:
    result = FileAnalysis()
    for number, row in enumerate(text.splitlines(), start=1):
        match = re.match(r"^\s*model\s+(\w+)\s*\{", row)
        if match:
            result.models.append({"name": match.group(1), "kind": "prisma", "line": number})
            result.symbols.append({"name": match.group(1), "kind": "model", "line": number, "end_line": number})
    return result


ANALYZERS: dict[str, Callable[[str, str], FileAnalysis]] = {
    ".py": analyze_python,
    ".js": analyze_javascript, ".jsx": analyze_javascript, ".mjs": analyze_javascript, ".cjs": analyze_javascript,
    ".ts": analyze_javascript, ".tsx": analyze_javascript, ".mts": analyze_javascript, ".cts": analyze_javascript,
    ".prisma": analyze_prisma,
}


def analyze_file(path: str, text: str | None) -> FileAnalysis:
    if text is None:
        return FileAnalysis(parse_status="skipped")
    analyzer = ANALYZERS.get(PurePosixPath(path).suffix.lower())
    if analyzer is None:
        return FileAnalysis(parse_status="unsupported")
    return analyzer(path, text)
