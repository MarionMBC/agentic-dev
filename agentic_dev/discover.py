"""Project discovery: detect stack, tooling and conventions without modifying anything.

Stdlib only. Reads manifests first, then does a bounded walk of the tree.
Output is a plain dict (JSON-serializable) consumed by the rest of the framework.
"""
from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from pathlib import Path

from . import quality

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", "out",
    ".next", ".nuxt", ".dart_tool", ".gradle", "target", "bin", "obj", ".idea", ".vscode",
    "coverage", ".agent", ".turbo", ".cache", "vendor", "Pods", ".pytest_cache", ".mypy_cache",
    "graphify-out", ".svelte-kit", ".angular", "android/app/build", "ios/Pods",
}
MAX_FILES = 20000

EXT_LANG = {
    ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".py": "Python", ".cs": "C#", ".java": "Java",
    ".kt": "Kotlin", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".dart": "Dart",
    ".swift": "Swift", ".vue": "Vue", ".svelte": "Svelte", ".sql": "SQL", ".scala": "Scala",
    ".c": "C", ".cpp": "C++", ".h": "C/C++", ".html": "HTML", ".css": "CSS", ".scss": "SCSS",
}

# dependency name -> (category, label)
JS_MARKERS = {
    "next": ("framework", "Next.js"), "react": ("framework", "React"),
    "@angular/core": ("framework", "Angular"), "vue": ("framework", "Vue"),
    "nuxt": ("framework", "Nuxt"), "svelte": ("framework", "Svelte"),
    "@sveltejs/kit": ("framework", "SvelteKit"), "solid-js": ("framework", "Solid"),
    "astro": ("framework", "Astro"), "@remix-run/react": ("framework", "Remix"),
    "react-native": ("framework", "React Native"), "expo": ("framework", "Expo"),
    "electron": ("framework", "Electron"), "vite": ("build", "Vite"), "webpack": ("build", "Webpack"),
    "express": ("backend", "Express"), "fastify": ("backend", "Fastify"),
    "@nestjs/core": ("backend", "NestJS"), "koa": ("backend", "Koa"), "hono": ("backend", "Hono"),
    "firebase": ("backend", "Firebase"), "firebase-admin": ("backend", "Firebase Admin"),
    "firebase-functions": ("backend", "Cloud Functions for Firebase"),
    "graphql": ("api", "GraphQL"), "@apollo/server": ("api", "Apollo Server"),
    "@apollo/client": ("api", "Apollo Client"), "@trpc/server": ("api", "tRPC"),
    "prisma": ("database", "Prisma"), "@prisma/client": ("database", "Prisma"),
    "typeorm": ("database", "TypeORM"), "sequelize": ("database", "Sequelize"),
    "drizzle-orm": ("database", "Drizzle"), "mongoose": ("database", "MongoDB"),
    "mongodb": ("database", "MongoDB"), "pg": ("database", "PostgreSQL"),
    "mysql2": ("database", "MySQL"), "mssql": ("database", "SQL Server"),
    "redis": ("database", "Redis"), "ioredis": ("database", "Redis"),
    "@supabase/supabase-js": ("database", "Supabase"),
    "jest": ("test", "Jest"), "vitest": ("test", "Vitest"), "mocha": ("test", "Mocha"),
    "@playwright/test": ("test", "Playwright"), "cypress": ("test", "Cypress"),
    "@testing-library/react": ("test", "Testing Library"), "karma": ("test", "Karma"),
    "supertest": ("test", "Supertest"),
    "eslint": ("lint", "ESLint"), "@biomejs/biome": ("lint", "Biome"), "oxlint": ("lint", "oxlint"),
    "prettier": ("format", "Prettier"), "typescript": ("typecheck", "TypeScript (tsc)"),
    "tailwindcss": ("ui", "Tailwind CSS"), "@mui/material": ("ui", "MUI"),
    "storybook": ("ui", "Storybook"),
}
PY_MARKERS = {
    "django": ("framework", "Django"), "flask": ("framework", "Flask"),
    "fastapi": ("backend", "FastAPI"), "starlette": ("backend", "Starlette"),
    "sqlalchemy": ("database", "SQLAlchemy"), "psycopg": ("database", "PostgreSQL"),
    "psycopg2": ("database", "PostgreSQL"), "psycopg2-binary": ("database", "PostgreSQL"),
    "pymongo": ("database", "MongoDB"), "redis": ("database", "Redis"),
    "pyodbc": ("database", "SQL Server"), "pytest": ("test", "pytest"),
    "ruff": ("lint", "Ruff"), "flake8": ("lint", "flake8"), "pylint": ("lint", "pylint"),
    "black": ("format", "Black"), "mypy": ("typecheck", "mypy"), "pyright": ("typecheck", "pyright"),
    "playwright": ("test", "Playwright (Python)"), "celery": ("backend", "Celery"),
    "graphene": ("api", "GraphQL"), "strawberry-graphql": ("api", "GraphQL"),
}

LOCKFILES = {
    "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm",
    "bun.lockb": "bun", "bun.lock": "bun", "poetry.lock": "poetry", "uv.lock": "uv",
    "Pipfile.lock": "pipenv", "composer.lock": "composer", "Cargo.lock": "cargo",
    "go.sum": "go modules", "pubspec.lock": "pub", "Gemfile.lock": "bundler",
    "packages.lock.json": "nuget",
}

KEY_DOCS = [
    "README.md", "README", "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", ".hermes.md", "HERMES.md",
    ".cursorrules", "ARCHITECTURE.md", "docs", "CHANGELOG.md", "SECURITY.md",
]


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _read_toml(p: Path) -> dict:
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _walk(root: Path):
    count = 0
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for e in entries:
            if e.is_dir():
                rel = e.relative_to(root).as_posix()
                if e.name in SKIP_DIRS or rel in SKIP_DIRS or e.name.startswith(".") and e.name not in {".github", ".gitlab", ".circleci"}:
                    continue
                stack.append(e)
            else:
                count += 1
                if count > MAX_FILES:
                    return
                yield e


def _naming_style(name: str) -> str | None:
    stem = name.split(".")[0]
    if not stem or not re.search(r"[A-Za-z]", stem):
        return None
    if "-" in stem and stem == stem.lower():
        return "kebab-case"
    if "_" in stem and stem == stem.lower():
        return "snake_case"
    if stem[0].isupper() and re.search(r"[a-z]", stem) and "_" not in stem and "-" not in stem:
        return "PascalCase"
    if stem[0].islower() and re.search(r"[A-Z]", stem):
        return "camelCase"
    if stem.islower():
        return "lowercase"
    return None


def _add(found: dict, cat: str, label: str) -> None:
    found.setdefault(cat, [])
    if label not in found[cat]:
        found[cat].append(label)


def discover(root: str | Path) -> dict:
    root = Path(root).resolve()
    res: dict = {
        "root": str(root), "name": root.name, "languages": {}, "stack": {}, "package_managers": [],
        "runtimes": {}, "manifests": [], "monorepo": {"is_monorepo": False, "signals": []},
        "commands": {}, "ci": [], "docker": {}, "env_files": [], "docs": [], "structure": [],
        "naming": {}, "agent_rules": [], "app_kind": [], "git": {},
    }
    stack: dict = {}

    for lf, pm in LOCKFILES.items():
        if (root / lf).exists():
            res["package_managers"].append(pm)

    # ---- JavaScript / TypeScript -------------------------------------------------
    pkg_files = [root / "package.json"] + [p for p in root.glob("*/package.json")] + [p for p in root.glob("*/*/package.json")]
    pkg_files = [p for p in pkg_files if p.exists() and "node_modules" not in p.parts]
    root_pkg = _read_json(root / "package.json") if (root / "package.json").exists() else {}
    for pf in pkg_files:
        pkg = _read_json(pf)
        res["manifests"].append(pf.relative_to(root).as_posix())
        deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {}), **pkg.get("peerDependencies", {})}
        for dep in deps:
            if dep in JS_MARKERS:
                _add(stack, *JS_MARKERS[dep])
        if "engines" in pkg and "node" in pkg["engines"]:
            res["runtimes"]["node"] = pkg["engines"]["node"]
    if root_pkg:
        if not any(pm in res["package_managers"] for pm in ("npm", "pnpm", "yarn", "bun")):
            pmfield = root_pkg.get("packageManager", "")
            res["package_managers"].append(pmfield.split("@")[0] if pmfield else "npm")
        pm = next((p for p in res["package_managers"] if p in ("pnpm", "yarn", "bun", "npm")), "npm")
        run = {"npm": "npm run", "pnpm": "pnpm", "yarn": "yarn", "bun": "bun run"}[pm]
        scripts = root_pkg.get("scripts", {})
        res["commands"]["install"] = {"npm": "npm ci" if (root / "package-lock.json").exists() else "npm install",
                                      "pnpm": "pnpm install --frozen-lockfile", "yarn": "yarn install --frozen-lockfile",
                                      "bun": "bun install"}[pm]
        for gate, cands in {
            "build": ["build"], "lint": ["lint", "eslint"], "typecheck": ["typecheck", "type-check", "tsc", "check-types", "types"],
            "test": ["test", "test:unit", "unit"], "e2e": ["test:e2e", "e2e", "playwright", "cypress:run"],
            "format_check": ["format:check", "prettier:check", "fmt:check"], "dev": ["dev", "start", "serve"],
        }.items():
            for c in cands:
                if c in scripts and not (gate == "test" and "no test specified" in scripts[c]):
                    res["commands"][gate] = f"{run} {c}"
                    break
        if "typecheck" not in res["commands"] and (root / "tsconfig.json").exists():
            res["commands"]["typecheck"] = "npx tsc --noEmit"
        if root_pkg.get("workspaces"):
            res["monorepo"]["signals"].append("package.json workspaces")
    for f, sig in [("pnpm-workspace.yaml", "pnpm workspaces"), ("turbo.json", "Turborepo"), ("nx.json", "Nx"),
                   ("lerna.json", "Lerna"), ("rush.json", "Rush")]:
        if (root / f).exists():
            res["monorepo"]["signals"].append(sig)

    # ---- Python -------------------------------------------------------------------
    py_deps: set[str] = set()
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        res["manifests"].append("pyproject.toml")
        t = _read_toml(pyproject)
        proj = t.get("project", {})
        for d in proj.get("dependencies", []) + sum(proj.get("optional-dependencies", {}).values(), []):
            py_deps.add(re.split(r"[<>=!~\[; ]", d, maxsplit=1)[0].lower())
        for grp in t.get("dependency-groups", {}).values():
            for d in grp:
                if isinstance(d, str):
                    py_deps.add(re.split(r"[<>=!~\[; ]", d, maxsplit=1)[0].lower())
        poetry = t.get("tool", {}).get("poetry", {})
        for sect in ("dependencies", "dev-dependencies"):
            py_deps.update(k.lower() for k in poetry.get(sect, {}))
        for tool in ("ruff", "black", "mypy", "pytest", "pyright"):
            if tool in t.get("tool", {}):
                py_deps.add(tool)
        if proj.get("requires-python"):
            res["runtimes"]["python"] = proj["requires-python"]
        if "poetry" in t.get("tool", {}) and "poetry" not in res["package_managers"]:
            res["package_managers"].append("poetry")
    for req in list(root.glob("requirements*.txt")):
        res["manifests"].append(req.name)
        for line in req.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "-")):
                py_deps.add(re.split(r"[<>=!~\[; ]", line, maxsplit=1)[0].lower())
        if "pip" not in res["package_managers"]:
            res["package_managers"].append("pip")
    for d in py_deps:
        if d in PY_MARKERS:
            _add(stack, *PY_MARKERS[d])
    if (root / "manage.py").exists():
        _add(stack, "framework", "Django")
    if py_deps or pyproject.exists():
        uvp = "uv run " if "uv" in res["package_managers"] else ""
        if "pytest" in py_deps or (root / "pytest.ini").exists() or (root / "tests").is_dir():
            res["commands"].setdefault("test", f"{uvp}pytest -q")
        if "ruff" in py_deps:
            res["commands"].setdefault("lint", f"{uvp}ruff check .")
            res["commands"].setdefault("format_check", f"{uvp}ruff format --check .")
        if "mypy" in py_deps:
            res["commands"].setdefault("typecheck", f"{uvp}mypy .")

    # ---- .NET / JVM / Go / Rust / Dart / PHP ---------------------------------------
    slns = list(root.glob("*.sln")) + list(root.glob("*.slnx"))
    csprojs = list(root.glob("**/*.csproj"))[:50]
    if slns or csprojs:
        res["manifests"] += [p.relative_to(root).as_posix() for p in (slns + csprojs)[:10]]
        _add(stack, "framework", ".NET")
        body = " ".join(p.read_text(encoding="utf-8", errors="ignore") for p in csprojs[:20])
        for needle, cat, label in [("Microsoft.AspNetCore", "backend", "ASP.NET Core"), ("Sdk.Web", "backend", "ASP.NET Core"),
                                   ("EntityFrameworkCore", "database", "EF Core"), ("SqlServer", "database", "SQL Server"),
                                   ("Npgsql", "database", "PostgreSQL"), ("xunit", "test", "xUnit"), ("NUnit", "test", "NUnit"),
                                   ("MSTest", "test", "MSTest"), ("Blazor", "framework", "Blazor")]:
            if needle.lower() in body.lower():
                _add(stack, cat, label)
        m = re.search(r"<TargetFramework>([^<]+)<", body)
        if m:
            res["runtimes"]["dotnet"] = m.group(1)
        res["commands"].update({"install": "dotnet restore", "build": "dotnet build --no-restore",
                                "test": "dotnet test --no-build", "format_check": "dotnet format --verify-no-changes"})
        if len(csprojs) > 1:
            res["monorepo"]["signals"].append(f"{len(csprojs)} .csproj projects")
    if (root / "pom.xml").exists():
        res["manifests"].append("pom.xml")
        _add(stack, "build", "Maven")
        body = (root / "pom.xml").read_text(encoding="utf-8", errors="ignore")
        if "spring-boot" in body:
            _add(stack, "backend", "Spring Boot")
        mvn = "./mvnw" if (root / "mvnw").exists() else "mvn"
        res["commands"].update({"build": f"{mvn} -q -DskipTests package", "test": f"{mvn} -q test"})
    gradle = next((p for p in (root / "build.gradle", root / "build.gradle.kts") if p.exists()), None)
    if gradle:
        res["manifests"].append(gradle.name)
        _add(stack, "build", "Gradle")
        body = gradle.read_text(encoding="utf-8", errors="ignore")
        if "spring" in body:
            _add(stack, "backend", "Spring Boot")
        if "com.android" in body:
            _add(stack, "framework", "Android")
        gw = "./gradlew" if (root / "gradlew").exists() else "gradle"
        res["commands"].update({"build": f"{gw} build -x test", "test": f"{gw} test"})
    if (root / "go.mod").exists():
        res["manifests"].append("go.mod")
        res["commands"].update({"build": "go build ./...", "test": "go test ./...", "lint": "go vet ./..."})
    if (root / "Cargo.toml").exists():
        res["manifests"].append("Cargo.toml")
        res["commands"].update({"build": "cargo build", "test": "cargo test", "lint": "cargo clippy -- -D warnings",
                                "format_check": "cargo fmt --check"})
    if (root / "pubspec.yaml").exists():
        res["manifests"].append("pubspec.yaml")
        body = (root / "pubspec.yaml").read_text(encoding="utf-8", errors="ignore")
        _add(stack, "framework", "Flutter" if "flutter:" in body else "Dart")
        tool = "flutter" if "flutter:" in body else "dart"
        res["commands"].update({"install": f"{tool} pub get", "lint": f"{tool} analyze", "test": f"{tool} test"})
        if "firebase" in body:
            _add(stack, "backend", "Firebase")
    if (root / "composer.json").exists():
        res["manifests"].append("composer.json")
        c = _read_json(root / "composer.json")
        if "laravel/framework" in c.get("require", {}):
            _add(stack, "framework", "Laravel")
        res["commands"].setdefault("test", "php artisan test" if (root / "artisan").exists() else "vendor/bin/phpunit")

    # ---- Tool configs present on disk ---------------------------------------------
    for pattern, cat, label in [
        (".eslintrc*", "lint", "ESLint"), ("eslint.config.*", "lint", "ESLint"), ("biome.json*", "lint", "Biome"),
        (".prettierrc*", "format", "Prettier"), ("prettier.config.*", "format", "Prettier"),
        ("ruff.toml", "lint", "Ruff"), (".editorconfig", "format", "EditorConfig"),
        ("jest.config.*", "test", "Jest"), ("vitest.config.*", "test", "Vitest"),
        ("playwright.config.*", "test", "Playwright"), ("cypress.config.*", "test", "Cypress"),
        ("analysis_options.yaml", "lint", "Dart analyzer"), ("firebase.json", "backend", "Firebase"),
        ("firestore.rules", "database", "Firestore"), ("angular.json", "framework", "Angular"),
        ("next.config.*", "framework", "Next.js"), ("tsconfig.json", "typecheck", "TypeScript (tsc)"),
    ]:
        if list(root.glob(pattern)):
            _add(stack, cat, label)

    # ---- V2.1 quality: structural rules, mutation testing, Flutter e2e ------------------
    if (root / "sgconfig.yml").exists():
        res["commands"].setdefault("structural", quality.ast_grep_cmd())
    js_deps = {**root_pkg.get("dependencies", {}), **root_pkg.get("devDependencies", {})} if root_pkg else {}
    stryker_cfg = list(root.glob("stryker.conf.*")) + list(root.glob(".stryker.conf.*")) + list(root.glob("stryker.config.*"))
    if "@stryker-mutator/core" in js_deps or stryker_cfg:
        runner = "npx stryker" if "@stryker-mutator/core" in js_deps else f"npx -y -p @stryker-mutator/core@{quality.STRYKER_PIN} stryker"
        res["commands"].setdefault("mutation", f"{runner} run --mutate {{files_csv}} --reporters json,clear-text")
    elif "mutmut" in py_deps or (pyproject.exists() and "[tool.mutmut]" in pyproject.read_text(encoding="utf-8", errors="ignore")):
        res["commands"].setdefault("mutation", "mutmut run {modules} && mutmut export-cicd-stats")
    if (root / "pubspec.yaml").exists():
        body = (root / "pubspec.yaml").read_text(encoding="utf-8", errors="ignore")
        if re.search(r"^\s+patrol\s*:", body, re.M):
            res["commands"].setdefault("e2e", "patrol test")
            _add(stack, "test", "Patrol")
        elif (root / ".maestro").is_dir():
            res["commands"].setdefault("e2e", "maestro test .maestro")
            _add(stack, "test", "Maestro")
        elif (root / "integration_test").is_dir():
            res["commands"].setdefault("e2e", "flutter test integration_test")

    # ---- CI / Docker / env ------------------------------------------------------------
    if (root / ".github" / "workflows").is_dir():
        res["ci"] += [f".github/workflows/{p.name}" for p in (root / ".github" / "workflows").glob("*.y*ml")]
    for f, name in [(".gitlab-ci.yml", "GitLab CI"), ("azure-pipelines.yml", "Azure Pipelines"),
                    ("Jenkinsfile", "Jenkins"), (".circleci/config.yml", "CircleCI"), ("bitbucket-pipelines.yml", "Bitbucket")]:
        if (root / f).exists():
            res["ci"].append(name)
    dockerfiles = [p.relative_to(root).as_posix() for p in root.glob("**/Dockerfile*") if "node_modules" not in p.parts][:10]
    composes = [p.name for p in root.glob("*compose*.y*ml")]
    res["docker"] = {"dockerfiles": dockerfiles, "compose": composes, "devcontainer": (root / ".devcontainer").exists(),
                     "dockerignore": (root / ".dockerignore").exists()}
    # only names, never contents
    res["env_files"] = sorted(p.name for p in root.glob(".env*") if p.is_file())

    # ---- Docs / agent rules ------------------------------------------------------------
    for d in KEY_DOCS:
        if (root / d).exists():
            (res["agent_rules"] if d in {"AGENTS.md", "CLAUDE.md", ".cursorrules", ".hermes.md", "HERMES.md"} else res["docs"]).append(d)

    # ---- Walk: languages, naming, structure ----------------------------------------------
    langs: Counter = Counter()
    naming: Counter = Counter()
    for f in _walk(root):
        lang = EXT_LANG.get(f.suffix.lower())
        if lang:
            langs[lang] += 1
            if lang not in {"HTML", "CSS", "SCSS", "SQL"}:
                s = _naming_style(f.name)
                if s:
                    naming[s] += 1
    res["languages"] = dict(langs.most_common(8))
    total = sum(naming.values()) or 1
    res["naming"] = {k: round(v / total, 2) for k, v in naming.most_common(4)}
    res["structure"] = sorted(p.name + ("/" if p.is_dir() else "") for p in root.iterdir()
                              if p.name not in {".git"} and not p.name.startswith(".env"))[:60]

    # ---- Classification -------------------------------------------------------------------
    fw = set(stack.get("framework", []))
    web = {"React", "Next.js", "Angular", "Vue", "Nuxt", "Svelte", "SvelteKit", "Solid", "Astro", "Remix", "Blazor"}
    if fw & web or "Vite" in stack.get("build", []):
        res["app_kind"].append("web-frontend")
    if fw & {"Flutter", "React Native", "Expo", "Android"}:
        res["app_kind"].append("mobile")
    if stack.get("backend") or fw & {"Django", "Flask", "Laravel"}:
        res["app_kind"].append("backend")
    if not res["app_kind"]:
        res["app_kind"].append("library-or-cli")
    res["monorepo"]["is_monorepo"] = bool(res["monorepo"]["signals"])
    res["stack"] = stack

    # ---- git ------------------------------------------------------------------------------
    res["git"]["is_repo"] = (root / ".git").exists()
    if res["git"]["is_repo"]:
        import subprocess

        def g(*a):
            try:
                return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, timeout=20).stdout.strip()
            except Exception:
                return ""
        remotes = g("remote", "-v")
        res["git"].update({"branch": g("rev-parse", "--abbrev-ref", "HEAD"), "github": "github.com" in remotes,
                           "remotes": sorted({line.split()[0] for line in remotes.splitlines() if line}),
                           "dirty_files": len([x for x in g("status", "--porcelain").splitlines() if x])})
    return res


def summarize(d: dict) -> str:
    """Human-readable markdown summary used for .agent/project-context.md."""
    s = d["stack"]
    lines = [f"# Project context — {d['name']}", "",
             "_Generado por `agentic-dev discover`. Editar a mano lo que la detección no puede saber._", "",
             "## Stack detectado", ""]
    lines.append(f"- Lenguajes (archivos): {', '.join(f'{k} ({v})' for k, v in d['languages'].items()) or 'n/d'}")
    for cat in ("framework", "backend", "api", "database", "ui", "build", "test", "lint", "format", "typecheck"):
        if s.get(cat):
            lines.append(f"- {cat}: {', '.join(s[cat])}")
    lines.append(f"- Package managers: {', '.join(d['package_managers']) or 'n/d'}")
    if d["runtimes"]:
        lines.append(f"- Runtimes: {', '.join(f'{k} {v}' for k, v in d['runtimes'].items())}")
    lines.append(f"- Tipo de app: {', '.join(d['app_kind'])}")
    lines.append(f"- Monorepo: {'sí (' + ', '.join(d['monorepo']['signals']) + ')' if d['monorepo']['is_monorepo'] else 'no'}")
    lines += ["", "## Comandos (quality gates)", ""]
    lines += [f"- `{k}`: `{v}`" for k, v in d["commands"].items()] or ["- ninguno detectado"]
    lines += ["", "## Infra", "",
              f"- CI: {', '.join(d['ci']) or 'ninguno'}",
              f"- Docker: {', '.join(d['docker']['dockerfiles'] + d['docker']['compose']) or 'no'}",
              f"- Archivos env (solo nombres): {', '.join(d['env_files']) or 'ninguno'}",
              "", "## Documentación y reglas", "",
              f"- Docs: {', '.join(d['docs']) or 'ninguna'}",
              f"- Reglas de agente: {', '.join(d['agent_rules']) or 'ninguna'}",
              f"- Naming de archivos: {', '.join(f'{k} {int(v*100)}%' for k, v in d['naming'].items()) or 'n/d'}",
              "", "## Estructura (raíz)", "", "```", *d["structure"], "```", ""]
    return "\n".join(lines)
