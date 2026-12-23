"""Detect what a project is and how to install, run, test and lint it.

Only facts read from the project's files decide the commands: manifests (``package.json``,
``pyproject.toml``, ``requirements*.txt``, ``setup.py``), entry-point files and test files.
Commands are *logical* argv lists. Placeholders are resolved per execution backend:

  ``{python}``  the component's virtual-environment Python (or the base Python before install)
  ``{npm}``     npm (on the Windows host: ``node npm-cli.js``, so no ``cmd.exe`` is involved)
  ``{node}``    Node.js
  ``{port}``    the port the user asked for (servers only)
  ``{report}``  where a test runner writes its machine-readable report

Repository contents are untrusted: manifest files are size-capped, parsed as data only, and
scripts are never chosen by name patterns that could smuggle shell syntax into our argv (npm runs a
script by its *name*; the script text runs inside the sandbox like any other project code).
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.utils.file_utils import IGNORED_DIRS

MANIFEST_MAX_BYTES = 256_000
SCAN_MAX_FILES = 5000
PY_MANIFESTS = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")
NODE_PLACEHOLDER_TEST = "no test specified"
SCRIPT_NAME = re.compile(r"^[A-Za-z0-9:_.-]{1,64}$")
PY_ENTRY_CANDIDATES = ("main.py", "app.py", "run.py", "cli.py", "manage.py", "server.py", "__main__.py",
                       "src/main.py", "app/main.py")
NODE_ENTRY_CANDIDATES = ("index.js", "server.js", "app.js", "main.js", "src/index.js", "src/server.js")
TEST_FILE = re.compile(r"(^|/)(test_[^/]+\.py|[^/]+_test\.py)$")
JS_TEST_FILE = re.compile(r"(^|/)([^/]+\.(test|spec)\.[cm]?[jt]sx?|test/[^/]+\.[cm]?js)$")
REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
# Test/lint tools: listing only these does not mean the program needs an install before it can run.
TOOL_PACKAGES = frozenset({"pytest", "pytest-cov", "pytest-mock", "pytest-asyncio", "ruff", "flake8", "black", "mypy",
                           "coverage", "tox", "isort", "pylint", "freezegun", "hypothesis"})

Stack = Literal["python", "node"]


@dataclass
class Command:
    key: str
    kind: Literal["run", "test", "lint"]
    argv: list[str]
    label: str
    accepts_args: bool = False
    server: bool = False  # long-running; usually wants a port
    needs_tool: str | None = None  # installed into the environment by the install step (e.g. ruff)
    build: list[str] | None = None  # run first, every time (e.g. "npm run build" before "next start")
    production: bool = False  # NODE_ENV=production for the build and the command itself

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class InstallStep:
    argv: list[str]
    label: str
    network: bool = True


@dataclass
class Component:
    path: str  # "" = project root
    stack: Stack
    manifests: list[str]
    dependencies: list[str] = field(default_factory=list)
    dev_dependencies: list[str] = field(default_factory=list)
    commands: list[Command] = field(default_factory=list)
    install: list[InstallStep] = field(default_factory=list)
    # True when nothing can run before the install step (declared dependencies, or tests need pytest).
    install_required_for: list[str] = field(default_factory=list)
    lockfile: str | None = None
    notes: list[str] = field(default_factory=list)
    # Packages the code clearly uses but its requirements forgot (installed too; the files are not changed).
    forgotten: list[str] = field(default_factory=list)

    def command(self, key: str) -> Command | None:
        return next((c for c in self.commands if c.key == key), None)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path, "stack": self.stack, "manifests": self.manifests,
            "dependencies": self.dependencies[:200], "dev_dependencies": self.dev_dependencies[:200],
            "commands": [c.as_dict() for c in self.commands],
            "install": [asdict(s) for s in self.install], "install_required_for": self.install_required_for,
            "lockfile": self.lockfile, "notes": self.notes, "forgotten": self.forgotten,
        }


# ---------------------------------------------------------------------------------------- helpers
def _read_text(path: Path) -> str | None:
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MANIFEST_MAX_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _files(root: Path) -> list[str]:
    """Relative posix paths of regular files under ``root`` (ignored folders and links skipped)."""
    found: list[str] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".")
                         and not os.path.islink(os.path.join(current, d))
                         and not os.path.isfile(os.path.join(current, d, "pyvenv.cfg")))
        rel_dir = Path(current).relative_to(root).as_posix()
        for name in sorted(files):
            found.append(name if rel_dir == "." else f"{rel_dir}/{name}")
            if len(found) >= SCAN_MAX_FILES:
                return found
    return found


def requirement_names(text: str) -> list[str]:
    names = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http:", "https:")):
            continue
        match = REQUIREMENT_NAME.match(line)
        if match:
            names.append(match.group(1).lower())
    return names


def requirement_deps_only(base: Path, requirement_files: list[str]) -> list[str]:
    """Names from the runtime requirement files (not dev/test ones)."""
    return [n for req in requirement_files if not re.search(r"dev|test", req)
            for n in requirement_names(_read_text(base / req) or "")]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# Packages AI-written (and hand-written) Python apps often use without listing: (pattern in the code, the package
# pip installs, the names that already cover it). Only well-known PyPI packages, from this fixed list.
_FORGOTTEN_PY = (
    (r"sqlalchemy\.ext\.asyncio|create_async_engine|async_sessionmaker", "greenlet", ("greenlet",)),
    (r"sqlite\+aiosqlite", "aiosqlite", ("aiosqlite",)),
    (r"postgresql\+asyncpg", "asyncpg", ("asyncpg",)),
    (r"\bEmailStr\b", "email-validator", ("email-validator", "pydantic")),  # pydantic only via the [email] extra
    (r"\b(?:Form|File|UploadFile|OAuth2PasswordRequestForm)\b", "python-multipart", ("python-multipart",)),
    (r"\b(?:fastapi|starlette)\.testclient\b", "httpx", ("httpx",)),  # TestClient needs httpx
    (r"^\s*(?:import|from)\s+jwt\b", "PyJWT", ("pyjwt",)),
    (r"^\s*(?:import|from)\s+jose\b", "python-jose[cryptography]", ("python-jose",)),
    (r"^\s*(?:import|from)\s+dotenv\b", "python-dotenv", ("python-dotenv",)),
    (r"^\s*(?:import|from)\s+yaml\b", "PyYAML", ("pyyaml",)),
    (r"^\s*(?:import|from)\s+multipart\b", "python-multipart", ("python-multipart",)),
    (r"CryptContext\(.*bcrypt", "bcrypt", ("bcrypt",)),
    (r"\bSessionMiddleware\b", "itsdangerous", ("itsdangerous",)),
    (r"\bJinja2Templates\b", "jinja2", ("jinja2",)),
)


def forgotten_python_packages(base: Path, py_files: list[str], declared: set[str], raw_requirements: str) -> list[str]:
    """Packages the code needs that no requirements file lists (e.g. async SQLAlchemy needs greenlet)."""
    code = "\n".join(_read_text(base / f) or "" for f in py_files[:200])
    raw = raw_requirements.lower()
    found: list[str] = []
    for pattern, package, covered_by in _FORGOTTEN_PY:
        if any(_norm(name) in declared for name in covered_by if name != "pydantic"):
            continue
        if package == "email-validator" and re.search(r"pydantic\[[^\]]*email", raw):
            continue
        if package == "greenlet" and re.search(r"sqlalchemy\[[^\]]*asyncio", raw):
            continue
        if package == "python-multipart" and "fastapi" not in declared and "fastapi[" not in raw:
            continue  # Form/File only need it in FastAPI apps
        if package == "httpx" and "fastapi[standard" in raw:
            continue  # the standard extra brings httpx
        if re.search(pattern, code, re.MULTILINE) and package not in found:
            found.append(package)
    return found


# ---------------------------------------------------------------------------------------- python
def _python_component(root: Path, rel: str, files: list[str], exclude: set[str] = frozenset()) -> Component | None:
    base = root / rel if rel else root
    present = [m for m in PY_MANIFESTS if (base / m).is_file()]
    # A sub-folder that is a component of its own (e.g. backend/) is not part of the root component.
    files = [f for f in files if f.split("/", 1)[0] not in exclude]
    py_files = [f for f in files if f.endswith(".py")]
    if not present and not (rel == "" and py_files):
        return None
    comp = Component(path=rel, stack="python", manifests=present)
    deps: list[str] = []
    dev: list[str] = []
    requirement_files = [f for f in files if "/" not in f and re.fullmatch(r"requirements[\w.-]*\.txt", f)]
    for req in requirement_files:
        names = requirement_names(_read_text(base / req) or "")
        (dev if re.search(r"dev|test", req) else deps).extend(names)
    pyproject: dict[str, Any] = {}
    text = _read_text(base / "pyproject.toml")
    if text:
        try:
            pyproject = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            comp.notes.append("pyproject.toml could not be parsed")
    project = pyproject.get("project") if isinstance(pyproject.get("project"), dict) else {}
    for spec in project.get("dependencies", []) or []:
        if isinstance(spec, str):
            deps += requirement_names(spec)
    groups: dict[str, list[str]] = {}
    for source in (project.get("optional-dependencies") or {}, pyproject.get("dependency-groups") or {}):
        for name, group in source.items():
            if isinstance(group, list):
                specs = [spec for spec in group if isinstance(spec, str)]  # skip {include-group = ...} tables
                groups.setdefault(str(name).lower(), []).extend(specs)
                dev += [n for spec in specs for n in requirement_names(spec)]
    comp.dependencies = list(dict.fromkeys(deps))
    comp.dev_dependencies = list(dict.fromkeys(dev))
    all_deps = {_norm(d) for d in comp.dependencies + comp.dev_dependencies}
    installable = (bool(project) and "build-system" in pyproject) or (base / "setup.py").is_file()
    own_code = [f for f in py_files if "/" not in f or f.startswith(("src/", "app/", "tests/", "test/"))]
    if not requirement_files and not installable and not project and not own_code:
        return None  # e.g. a pyproject.toml that only configures tools for a monorepo
    tests = [f for f in py_files if TEST_FILE.search(f) or f.startswith("tests/")]
    test_group = next((g for g in ("tests", "test", "testing", "dev") if g in groups), None)

    # ---- install plan (into a virtual environment that lives outside the project folder)
    comp.install.append(InstallStep(["{python-base}", "-m", "venv", "{venv}"], "Create a virtual environment",
                                    network=False))
    for req in requirement_files:
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", "-r", req], f"pip install -r {req}"))
    if installable:
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", "-e", "."],
                                        "pip install -e . (the project itself, editable)"))
    elif project.get("dependencies"):
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", *comp.dependencies[:100]],
                                        "pip install the dependencies listed in pyproject.toml"))
    installed = {_norm(n) for n in comp.dependencies}
    for req in requirement_files:
        installed |= {_norm(n) for n in requirement_names(_read_text(base / req) or "")}
    raw_requirements = "\n".join(_read_text(base / req) or "" for req in requirement_files)
    comp.forgotten = forgotten_python_packages(base, py_files, installed, raw_requirements)
    if comp.forgotten:
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", *comp.forgotten],
                                        "pip install what the code uses but its requirements forgot: "
                                        + ", ".join(comp.forgotten)))
        installed |= {_norm(n) for n in requirement_names("\n".join(comp.forgotten))}
    if tests and test_group and groups[test_group]:
        specs = groups[test_group][:50]
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", *specs],
                                        f"pip install the '{test_group}' dependency group (test requirements)"))
        installed |= {_norm(n) for spec in specs for n in requirement_names(spec)}
    if tests and "pytest" not in installed:
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", "pytest"],
                                        "pip install pytest (to run the tests)"))
    if "ruff" not in installed:
        comp.install.append(InstallStep(["{python}", "-m", "pip", "install", "ruff"],
                                        "pip install ruff (linter, optional)"))
    if any(_norm(d) not in TOOL_PACKAGES for d in comp.dependencies + requirement_deps_only(base, requirement_files)):
        comp.install_required_for += ["run", "test", "lint"]
    elif tests:
        comp.install_required_for += ["test", "lint"]
    else:
        comp.install_required_for += ["lint"]

    # ---- run
    scripts = [f for f in py_files if "/" not in f and not TEST_FILE.search(f) and f not in PY_ENTRY_CANDIDATES
               and f != "setup.py" and f != "conftest.py"]
    texts = {f: _read_text(base / f) or "" for f in [*PY_ENTRY_CANDIDATES, *scripts[:20]] if f in files}
    for f, src in texts.items():
        module = f[:-3].replace("/", ".")
        if "FastAPI(" in src and ("uvicorn" in all_deps or "fastapi" in all_deps):
            var = re.search(r"^(\w+)\s*=\s*FastAPI\(", src, re.M)
            comp.commands.append(Command(
                f"uvicorn:{module}", "run",
                ["{python}", "-m", "uvicorn", f"{module}:{var.group(1) if var else 'app'}", "--host", "{host}",
                 "--port", "{port}"], f"uvicorn {module} (web server)", server=True))
        elif "Flask(" in src and "flask" in all_deps:
            comp.commands.append(Command(f"flask:{module}", "run", ["{python}", "-m", "flask", "--app", module, "run",
                                                                    "--host", "{host}", "--port", "{port}"],
                                         f"flask {module} (web server)", server=True))
        elif "__main__" in src or f.endswith("__main__.py") or f == "manage.py":
            comp.commands.append(Command(f"python:{f}", "run", ["{python}", f], f"python {f}", accepts_args=True))
    for f in files:
        parts = f.split("/")
        if len(parts) == 2 and parts[1] == "__main__.py" and f"python:{f}" not in {c.key for c in comp.commands}:
            comp.commands.append(Command(f"module:{parts[0]}", "run", ["{python}", "-m", parts[0]],
                                         f"python -m {parts[0]}", accepts_args=True))
    if not any(c.kind == "run" for c in comp.commands):
        comp.notes.append("No entry point found (main.py/app.py with a __main__ block, a FastAPI/Flask app, "
                          "or a package __main__.py)")

    # ---- test / lint
    if tests or "pytest" in all_deps:
        comp.commands.append(Command("pytest", "test",
                                     ["{python}", "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider",
                                      "--junitxml={report}"], "pytest", accepts_args=True))
    else:
        comp.notes.append("No Python tests found (test_*.py, *_test.py or a tests/ folder)")
    comp.commands.append(Command("ruff", "lint", ["{python}", "-m", "ruff", "check", "--no-cache",
                                                  "--output-format", "concise",
                                                  # bind-mounted files look executable in Docker on Windows
                                                  "--extend-ignore", "EXE002", "."], "ruff check", needs_tool="ruff"))
    return comp


# ---------------------------------------------------------------------------------------- node
def _node_component(root: Path, rel: str, files: list[str]) -> Component | None:
    base = root / rel if rel else root
    if not (base / "package.json").is_file():
        return None
    comp = Component(path=rel, stack="node", manifests=["package.json"])
    try:
        pkg = json.loads(_read_text(base / "package.json") or "{}")
    except json.JSONDecodeError:
        comp.notes.append("package.json is not valid JSON")
        pkg = {}
    if not isinstance(pkg, dict):
        pkg = {}
    deps = pkg.get("dependencies") if isinstance(pkg.get("dependencies"), dict) else {}
    dev = pkg.get("devDependencies") if isinstance(pkg.get("devDependencies"), dict) else {}
    comp.dependencies, comp.dev_dependencies = list(deps)[:500], list(dev)[:500]
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    scripts = {k: v for k, v in scripts.items() if isinstance(k, str) and SCRIPT_NAME.match(k) and isinstance(v, str)}

    for lock in ("package-lock.json", "npm-shrinkwrap.json"):
        if (base / lock).is_file():
            comp.lockfile = lock
    if (base / "yarn.lock").is_file() or (base / "pnpm-lock.yaml").is_file():
        comp.notes.append("A yarn/pnpm lock file exists; npm is used and may resolve slightly different versions")
    verb = "ci" if comp.lockfile else "install"
    # --include=dev: build tools (Next.js, TypeScript, Vite...) are usually dev dependencies
    comp.install.append(InstallStep(["{npm}", verb, "--include=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
                                    f"npm {verb} --ignore-scripts (package install scripts are NOT run)"))
    if deps or dev:
        comp.install_required_for += ["run", "test", "lint"]

    for name in ("start", "dev", "serve"):
        if name in scripts:
            needs_build = name != "dev" and "build" in scripts and _needs_build(scripts[name])
            comp.commands.append(Command(f"npm:{name}", "run", ["{npm}", "run", name], f"npm run {name}",
                                         accepts_args=True, server=name != "start" or _looks_like_server(scripts[name]),
                                         build=["{npm}", "run", "build"] if needs_build else None,
                                         production=needs_build))
    main = pkg.get("main") if isinstance(pkg.get("main"), str) else None
    entries = [main] if main and main in files else []
    entries += [f for f in NODE_ENTRY_CANDIDATES if f in files and f not in entries]
    bins = pkg.get("bin")
    if isinstance(bins, str):
        entries.insert(0, bins.removeprefix("./"))
    elif isinstance(bins, dict):
        entries[:0] = [b.removeprefix("./") for b in bins.values() if isinstance(b, str)]
    for entry in dict.fromkeys(e for e in entries if e in files):
        comp.commands.append(Command(f"node:{entry}", "run", ["{node}", entry], f"node {entry}", accepts_args=True))
    if not any(c.kind == "run" for c in comp.commands):
        comp.notes.append("No start script or entry file found")

    test_script = scripts.get("test", "")
    js_tests = [f for f in files if JS_TEST_FILE.search(f)]
    if test_script and NODE_PLACEHOLDER_TEST not in test_script:
        comp.commands.append(Command("npm:test", "test", ["{npm}", "test"], "npm test", accepts_args=True))
    elif js_tests:
        comp.commands.append(Command("node:test", "test", ["{node}", "--test"], "node --test (built-in runner)",
                                     accepts_args=True))
    else:
        comp.notes.append("No JavaScript test script or test files found")
    for name in ("lint", "typecheck", "check"):
        if name in scripts:
            comp.commands.append(Command(f"npm:{name}", "lint", ["{npm}", "run", name], f"npm run {name}"))
    return comp


# Start commands that serve a production build, which "npm run build" must create first.
_SERVES_A_BUILD = re.compile(
    r"\b(?:next|nuxt|nuxi)\s+start\b|\b(?:vite|astro|nuxi)\s+preview\b|\bremix-serve\b|\breact-router-serve\b"
    r"|\bng\s+serve\b.*production|\bnode\s+(?:\./)?(?:dist|build|\.output|out)/|\bserve\s+(?:-s\s+)?(?:dist|build|out)\b")


def _needs_build(script: str) -> bool:
    return bool(_SERVES_A_BUILD.search(script))


def _looks_like_server(script: str) -> bool:
    return bool(re.search(r"server|serve|listen|vite|next|nodemon|express|http", script, re.I))


# ---------------------------------------------------------------------------------------- entry
def detect_components(root: Path) -> list[Component]:
    """Components at the project root and in its immediate sub-folders (e.g. ``backend/``, ``frontend/``)."""
    root = root.resolve()
    all_files = _files(root)
    components: list[Component] = []
    folders = [""] + sorted({f.split("/", 1)[0] for f in all_files if "/" in f})
    sub_components = {d for d in folders[1:] if any(f"{d}/{m}" in all_files for m in (*PY_MANIFESTS, "package.json"))}
    for rel in folders:
        if rel and (rel in IGNORED_DIRS or rel.startswith(".")):
            continue
        files = all_files if not rel else [f[len(rel) + 1:] for f in all_files if f.startswith(rel + "/")]
        if rel and not any(m in files for m in (*PY_MANIFESTS, "package.json")):
            continue
        exclude = sub_components if rel == "" else set()
        for comp in (_node_component(root, rel, files), _python_component(root, rel, files, exclude)):
            if comp is not None:
                components.append(comp)
    return components


def find_component(components: list[Component], path: str | None, stack: str | None = None) -> Component | None:
    matches = [c for c in components if (path is None or c.path == path) and (stack is None or c.stack == stack)]
    if path is None and len(matches) > 1:
        root_matches = [c for c in matches if c.path == ""]
        matches = root_matches or matches
    return matches[0] if matches else None
