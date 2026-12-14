"""High-impact action guard for agentic-dev (pure functions, no Hermes imports — unit-testable).

Classifies a tool call. Categories map to the "stop before" list of the framework:
production deploys, pushes/merges/rebases, destructive git, DB drops, mass deletes, cloud infra,
credential handling, payments, publishing packages, and reading secret files.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

_SAFE_RM_TARGETS = r"(node_modules|dist|build|out|\.next|\.cache|coverage|\.pytest_cache|__pycache__|tmp|\.turbo|\.dart_tool|target|bin|obj)"

# `git push` also when global options come first: `git -c k=v push`, `git -C "my dir" push`, `git -p push`,
# `git --git-dir .git push`, `git.exe push`. Each repetition must consume an option, so matching stays linear.
_ARG = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s;&|]+)"""
_GIT = r"(?<![\w.-])git(?:\.exe)?"
_GIT_PUSH = _GIT + r"(?:\s+(?:-[cC]\s+" + _ARG + r"|-[pP]\b|--[\w-]+(?:=" + _ARG + r"|\s+" + _ARG + r")?))*\s+push\b"
# alias that runs push: `git -c alias.x=push x --force main`, `git -c alias.x='!git push' x ...`
_GIT_ALIAS_PUSH = _GIT + r"\b[^\n;&|]*?-c\s+[\"']?alias\.[\w-]+=[\"']?!?\s*(?:git\s+)?push\b[^\s;&|]*"
_PUSH_ANY = "(?:" + _GIT_PUSH + "|" + _GIT_ALIAS_PUSH + ")"

RULES: list[tuple[str, re.Pattern]] = [(cat, re.compile(rx, re.I)) for cat, rx in [
    ("force-push", _PUSH_ANY + r"[^\n;&|]*(--force\b|--force-with-lease\b|\s-f\b|\s\+\S)"),
    ("push", _PUSH_ANY),
    ("merge", r"\bgit\s+merge\b(?![^\n;&|]*--abort)"),
    ("rebase", r"\bgit\s+rebase\b(?![^\n;&|]*--(abort|continue|skip))"),
    ("destructive-git", r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f|checkout\s+--\s+\.|restore\s+\.|stash\s+(drop|clear)|filter-branch|filter-repo|update-ref\s+-d)"),
    ("delete-branch", r"\bgit\s+branch\s+-[dD]\b|" + _PUSH_ANY + r"[^\n;&|]*--delete\b"),
    ("deploy", r"\b(firebase\s+deploy|vercel\b[^\n;&|]*--prod|netlify\s+deploy\b[^\n;&|]*--prod|fly(ctl)?\s+deploy|heroku\s+(releases|container:release)|"
               r"gcloud\s+[^\n;&|]*\b(deploy|app\s+deploy)|az\s+webapp\s+deploy|eb\s+deploy|serverless\s+deploy|sls\s+deploy|"
               r"kubectl\s+(apply|delete|rollout|scale|patch)|helm\s+(install|upgrade|uninstall|rollback)|docker\s+push|"
               r"eas\s+(submit|update)|fastlane\b)"),
    ("cloud-infra", r"\b(terraform\s+(apply|destroy|import|state\s+rm)|pulumi\s+(up|destroy)|cdk\s+(deploy|destroy)|"
                    r"aws\s+\S+\s+(create|delete|put|update|terminate|run-instances)|gcloud\s+\S+(\s+\S+)?\s+(create|delete|update)|"
                    r"az\s+\S+\s+(create|delete|update))"),
    ("drop-database", r"(\bdrop\s+(database|schema|table)\b|\btruncate\s+(table\s+)?\w|\bdropdb\b|flushall|flushdb|dropDatabase\(|"
                      r"migrate\s+reset|db:drop|db\s+drop|firestore:delete|database:remove|delete\s+from\s+\w+\s*(;|$))"),
    ("mass-delete", r"(\brm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(?!(\./)?" + _SAFE_RM_TARGETS + r"(/|\s|$))\S|\brm\s+-[a-z]*f[a-z]*r|"
                    r"Remove-Item\b[^\n;|]*-Recurse(?![^\n;|]*\b" + _SAFE_RM_TARGETS + r"\b)|\brmdir\s+/s|\bdel\s+/[sq]|\brd\s+/s|"
                    r"\bshred\b|\bfind\b[^\n;&|]*-delete\b)"),
    # heuristic (a shell can always spell it another way): the hard control is the CLI refusing without full
    # autonomy, a console or AGENTIC_DEV_ALLOW=cleanup, and setting that variable is itself asked for here
    ("cleanup", r"((agentic[-_]dev(\.(exe|cmd|bat))?|-m[\s\\]+agentic_dev(\.\w+)*)[\"']?[\s\\]+[\"']?(clean[\"']?\b[^\n;&|]*--y|"
                r"env[\"']?[\s\\]+[\"']?clean\b)|AGENTIC_DEV_ALLOW\s*=\s*[\"']?cleanup)"),
    ("publish", r"\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bdotnet\s+nuget\s+push\b|\bcargo\s+publish\b|\bgh\s+release\s+create\b"),
    ("rotate-credentials", r"\b(gh\s+auth\s+(refresh|logout|token)|gcloud\s+auth\s+print-access-token|aws\s+iam\s+(create|delete|update)-access-key|"
                           r"firebase\s+login:ci|(rotate|revoke)[-_ ]?(key|token|secret|credential))"),
    ("payments", r"\b(stripe\s+(charges|payment_intents|payouts|refunds|transfers)\s+create|paypal|/v1/(charges|payouts|refunds))"),
    ("remote-write", r"\bgh\s+(pr\s+(merge|close)|repo\s+(delete|archive|edit)|issue\s+(close|delete)|api\s+[^\n]*-X\s*(DELETE|PUT|PATCH|POST))"),
]]

# commands that read a secret file. Linear checks only (the hook runs on every tool call; a padded command must not
# stall it past its timeout):
# - a read verb anywhere before a secret token in the same segment (catches sudo/env/xargs/$(...) wrappers);
# - inline interpreter code (-c/-e) naming a secret;
# - cp/mv-like verbs: a secret as the *source* is a read, as the destination (cp .env.example .env) is setup.
# Redirect targets, --exclude=… and --env-file=… are dropped first: they write, filter or load, they do not print.
_ENV_RX = r"\.env(?!\.(example|sample|template|dist)\b)(\.[\w.-]+)?\b"
_READ_VERBS = (r"cat|type|more|less|head|tail|bat|Get-Content|gc|findstr|grep|egrep|rg|sed|awk|base64|xxd|od|strings|jq|"
               r"nl|tac|hexdump|sort|uniq|diff|cut|dd|tar|zip|7z|gzip|curl|wget|source|Select-String")
_READ_VERB = re.compile(rf"\b({_READ_VERBS})\b", re.I)
_COPYISH_VERB = re.compile(rf"\b({_READ_VERBS}|cd|pushd|cp|mv|rsync|scp|Copy-Item|ln|install)\b", re.I)
_ENV_TOKEN = re.compile(rf"(^|[\s\\/'\"<=@])({_ENV_RX})", re.I)
# Claude's OAuth file, or a glob that can expand to it
_CRED_TOKEN = re.compile(r"(?<![\w-])(\.credentials\.json\b|\.cr(ed[\w-]*|e)?[*?\[][^\s'\"]*|"
                         r"\.c[*?\[][^\s'\"]*edential[^\s'\"]*)", re.I)
# a Claude config dir under a home (where .credentials.json lives), itself or a glob directly inside it; the
# project's own .claude/ (commands, settings) and ~/.claude/commands/x.md are fine
_HOME = r"(~|\$HOME|\$\{HOME\}|%USERPROFILE%|/home/[^/\s'\"]+|/root|[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s'\"]+)"
_CFG_TOKEN = re.compile(rf"{_HOME}[\\/]+\.claude[\w-]*([\\/]+[.*?\[][^\s'\"\\/;&|)]*)?[\\/]*(?=$|[\s'\";&|)])",
                        re.I)
_INTERP = re.compile(r"\b(python[\d.]*|py|node|perl|ruby|deno|bun)(\.exe)?\b", re.I)
_INLINE_FLAG = re.compile(r"(^|\s)(-c|-e|--eval|-p|-pe|-ne)\s")
_SECRET_IN_CODE = re.compile(rf"(^|[^\w.])({_ENV_RX}|\.credentials\.json)", re.I)
_DUP_FD = re.compile(r"\d*>&\d*-?")
_REDIRECT = re.compile(r"(\d?>>?|&>>?)\s*[^\s;&|<]+")
_NOT_A_READ = re.compile(r"--(exclude|env-file)(=|\s+)\S+", re.I)
_COPY_VERBS = {"cp", "mv", "scp", "rsync", "copy", "copy-item", "move-item", "install", "ln"}
_WRAPPERS = {"sudo", "doas", "env", "timeout", "nice", "nohup", "xargs", "busybox", "command", "exec", "stdbuf",
             "time", "ionice"}


def _verb_then_token(seg: str, verb: re.Pattern, token: re.Pattern) -> bool:
    """A verb anywhere before a secret token in the same segment: first verb vs every later token (linear)."""
    v = verb.search(seg)
    return bool(v) and token.search(seg, v.end() - 1) is not None


def _code_reads_secret(cmd: str) -> bool:
    """Per line: the first interpreter, its first inline-code flag after it, a secret after that (linear, no cap)."""
    for line in cmd.split("\n"):
        m = _INTERP.search(line)
        f = _INLINE_FLAG.search(line, m.end()) if m else None
        if f and _SECRET_IN_CODE.search(line, f.end()):
            return True
    return False


def _tokens(seg: str) -> list[str]:
    import shlex
    try:
        return shlex.split(seg, posix=True)
    except ValueError:
        return seg.split()


def _unwrap(toks: list[str]) -> list[str]:
    """sudo -u x env A=1 timeout 5 cp … → cp …"""
    while toks:
        verb = re.split(r"[\\/]", toks[0])[-1].lower().removesuffix(".exe")
        if verb not in _WRAPPERS:
            break
        toks = toks[1:]
        while toks and (toks[0].startswith("-") or "=" in toks[0] or re.fullmatch(r"[\d.]+[smhd]?", toks[0])):
            toks = toks[1:]
    return toks


def _is_env_name(tok: str) -> bool:
    return re.fullmatch(_ENV_RX, re.split(r"[\\/]", tok)[-1], re.I) is not None


def _secret_read(cmd: str) -> bool:
    scrub = _NOT_A_READ.sub(" ", _REDIRECT.sub(" ", _DUP_FD.sub(" ", cmd)))
    if _code_reads_secret(scrub):
        return True
    for seg in re.split(r"[\n;&|]+", scrub):
        if (_verb_then_token(seg, _READ_VERB, _ENV_TOKEN) or _verb_then_token(seg, _COPYISH_VERB, _CRED_TOKEN)
                or _verb_then_token(seg, _COPYISH_VERB, _CFG_TOKEN)):
            return True
        toks = _unwrap(_tokens(seg))
        if not toks:
            continue
        verb = re.split(r"[\\/]", toks[0])[-1].lower().removesuffix(".exe")
        files = [t for t in toks[1:] if not t.startswith("-")]
        if verb == "." and any(_is_env_name(t) for t in files):
            return True  # `. ./.env` is `source .env`
        if verb in _COPY_VERBS and any(_is_env_name(t) for t in files[:-1]):
            return True  # a secret as a source (not the destination)
    return False


_SECRET_FILE = re.compile(r"(^|[\\/])(\.env(?!\.(example|sample|template|dist)$)(\.[\w.-]+)?|id_rsa|id_ed25519|.*\.pem|.*\.p12|.*\.pfx|"
                          r"\.?credentials\.json|service[-_]?account.*\.json|\.npmrc|\.pypirc|auth\.json)$", re.I)


def _allowed() -> set[str]:
    """Categories the user authorized: env AGENTIC_DEV_ALLOW (this run) + policy.json `allow` (persistent).

    `allow` never lifts HARD_DENY (checked before) and never covers printing secret VALUES: that is a
    conduct rule for the agent, not something a regex can grant."""
    import json
    if os.environ.get("AGENTIC_DEV_RUNNER", "").strip() == "1":
        return set()  # politica estricta del runner: ningun permiso extra (tampoco read-secrets)
    allowed = {x.strip().lower() for x in os.environ.get("AGENTIC_DEV_ALLOW", "").split(",") if x.strip()}
    try:
        with open(_policy_file(), encoding="utf-8") as fh:
            extra = json.load(fh).get("allow") or []
        if isinstance(extra, str):
            extra = extra.split(",")
        allowed |= {str(x).strip().lower() for x in extra if str(x).strip()}
    except Exception:
        pass
    return allowed


# ---------------------------------------------------------------- autonomy
# autonomy "full": the agents decide everything. Only HARD_DENY survives (irreversible loss of a
# whole database or a whole repository) plus printing secrets. Everything else runs unattended and
# is recorded in the audit log so the panel can show what was done.
PROTECTED_BRANCHES = ("main", "master", "dev_qa", "develop", "staging", "QA")


def protected_branches() -> tuple[str, ...]:
    """Ramas que nunca se reescriben: las fijas + AGENTIC_DEV_PROTECTED_BRANCHES (coma)."""
    extra = [b.strip() for b in os.environ.get("AGENTIC_DEV_PROTECTED_BRANCHES", "").split(",") if b.strip()]
    return tuple(dict.fromkeys([*PROTECTED_BRANCHES, *extra]))
DOKPLOY_DATA_ROUTERS = ("project|environment|application|compose|postgres|mysql|mariadb|mongo|redis|libsql|"
                        "server|backup|volumeBackups|mounts|destination|registry|organization|user")
# MCP tools exposing the same Dokploy procedures (e.g. mcp_dokploy_application_delete, mcp__dokploy__project-remove)
_DOKPLOY_TOOL = re.compile(r"dokploy.*(" + DOKPLOY_DATA_ROUTERS + r")[._-]?(delete|remove|removeAll|deleteAll)", re.I)

HARD_DENY: list[tuple[str, re.Pattern]] = [(cat, re.compile(rx, re.I)) for cat, rx in [
    ("drop-whole-database", r"(\bdrop\s+database\b|\bdropdb\b|dropDatabase\(|\bflushall\b|"
                            r"firestore:delete\b[^\n;&|]*--all-collections|"
                            r"gcloud\s+[^\n;&|]*firestore\s+databases\s+delete|"
                            r"database:remove\s+/?\s*(--|$|;|&|\|)|"
                            r"\b(prisma\s+migrate\s+reset|supabase\s+db\s+reset|db:drop|db\s+drop|migrate:fresh|migrate\s+reset)\b)"),
    # Dokploy API (tRPC-style /api/<router>.<proc>): deleting a project/app/DB/server/backup/volume loses data.
    # Deploy, redeploy, restart, stop, env changes and domain/port edits stay allowed.
    ("dokploy-destructive", r"/api/(trpc/)?(" + DOKPLOY_DATA_ROUTERS + r")\.(delete|remove|removeAll|deleteAll|clean\w*)\b"),
    ("docker-volume-loss", r"\bdocker\s+(volume\s+(rm|remove|prune)\b|system\s+prune\b[^\n;&|]*--volumes|compose\b[^\n;&|]*\bdown\b[^\n;&|]*(-v\b|--volumes))"),
    ("delete-repo", r"(\bgh\s+repo\s+delete\b|\bgh\s+api\b[^\n]*-X\s*DELETE[^\n]*\brepos/[^/\s]+/[^/\s]+/?(\s|$)|"
                    r"\brm\s+-[a-z]*(\s+[^\n;&|]*?)?[\s/\\]\.git(/|\\)?(\s|$)|"
                    r"Remove-Item\b[^\n;|]*(^|[\s/\\'\"])\.git(/|\\)?(['\"\s]|$))"),
]]

_SEGMENT_SPLIT = re.compile(r"[;&|\n]+")


def _delete_targets(cmd: str) -> list[str]:
    """Targets of every recursive delete in the chain, one shell segment at a time (`a; b && c`): rm with -r/-R/
    --recursive in any flag position, Remove-Item with -Recurse anywhere (positional, -Path, -LiteralPath), rd/rmdir /s."""
    out = []
    for seg in _SEGMENT_SPLIT.split(cmd):
        toks = [t.strip("'\"") for t in seg.split()]
        while toks and toks[0].lower() in ("sudo", "command", "builtin", "exec"):
            toks = toks[1:]
        if not toks:
            continue
        verb, args = toks[0].lower().rsplit("/", 1)[-1], toks[1:]
        if verb == "rm":
            flags = [a for a in args if a.startswith("-")]
            if any(f == "--recursive" or (not f.startswith("--") and re.search(r"[rR]", f[1:])) for f in flags):
                out += [a for a in args if a and not a.startswith("-")]
        elif verb in ("remove-item", "ri", "del", "erase", "rmdir", "rd"):
            low = [a.lower() for a in args]
            if any(a.startswith("-rec") or a == "/s" for a in low):
                out += [a for a in args if a and not a.startswith("-") and not (a.startswith("/") and len(a) <= 3)]
    return out


def _deletes_repo_root(cmd: str) -> Optional[str]:
    """True when a recursive delete targets a directory that is (or contains at top level) a git repo."""
    for t in _delete_targets(cmd):
        p = os.path.expanduser(t)
        try:
            if os.path.isdir(os.path.join(p, ".git")) or os.path.abspath(p) in (os.path.abspath(os.sep), os.path.expanduser("~")):
                return t
        except (OSError, ValueError):
            continue
    return None


def _current_branch() -> str:
    try:
        import subprocess
        return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""


def _force_push_protected(cmd: str) -> bool:
    m = re.search(_PUSH_ANY + r"([^\n;&|]*)", cmd, re.I)
    if not m:
        return False
    args = m.group(1)
    forced = re.search(r"(--force\b|--force-with-lease\b|\s-f\b|\s\+\S)", args)
    if not forced:
        return False
    ramas = protected_branches()
    names = "|".join(re.escape(b) for b in ramas)
    if re.search(rf"(\s|\+|:|refs/heads/)({names})(\s|$)", args, re.I):
        return True
    # no explicit refspec: pushes the current branch
    positional = [a for a in args.split() if not a.startswith("-")]
    return len(positional) <= 1 and _current_branch().lower() in {b.lower() for b in ramas}


def hard_deny(tool_name: str, args: Optional[Dict[str, Any]]) -> Optional[tuple[str, str]]:
    if _DOKPLOY_TOOL.search(tool_name or ""):
        return "dokploy-destructive", tool_name
    if tool_name not in ("terminal", "process_manage", "execute_code"):
        # HTTP/MCP tools: the Dokploy procedure travels in a URL argument
        import json
        blob = json.dumps(args or {}, ensure_ascii=False)
        for cat, rx in HARD_DENY:
            if cat == "dokploy-destructive":
                m = rx.search(blob)
                if m:
                    return cat, m.group(0)[:200]
        return None
    cmd = str((args or {}).get("command") or (args or {}).get("code") or (args or {}).get("cmd") or "")
    for cat, rx in HARD_DENY:
        m = rx.search(cmd)
        if m:
            return cat, m.group(0)[:200]
    target = _deletes_repo_root(cmd)
    if target:
        return "delete-repo", target
    if _force_push_protected(cmd):
        return "force-push-protected", cmd[:200]
    return None


# ---------------------------------------------------------------- protected files / runner mode
# Archivos que definen las barreras: ningun worker los modifica (ni por Write/Edit ni por Bash).
_PROTECTED_ALWAYS = re.compile(
    r"(hermes[\\/]plugins[\\/]agentic-dev[\\/]guard\.py|\.agentic-dev[\\/](policy\.json|claude-worker-settings[\w-]*\.json|audit\.log|isolation[\\/])|"
    r"worker-settings\.json|"
    r"agentic_dev[\\/]claude_worker\.py)", re.I)
# Modo runner (AGENTIC_DEV_RUNNER=1, lo fija el runner de automejora de un repo): ademas el runner y la
# configuracion de Claude Code / agentic-dev.
_PROTECTED_RUNNER = re.compile(
    r"(tools[\\/]automejora-runner([\\/]|\b)|[\w.-]+-automejora-runner|[\\/]\.claude[\\/]settings[^\\/\s]*|\.claude-otros[\\/]settings|"
    r"[\\/]agentic-dev[\\/](agentic_dev|hermes)[\\/]|\.agent[\\/]config\.json|\.agentic-dev[\\/])", re.I)
_BASH_WRITES = re.compile(
    r"(>|\btee\b|\bsed\s+[^\n|;&]*-i|\b(cp|mv|rm|ln|chmod|chown|truncate|dd|install|rsync|unlink|touch|mkdir)\b|"
    r"\b(Set-Content|Add-Content|Out-File|New-Item|Remove-Item|Copy-Item|Move-Item|Rename-Item|Clear-Content)\b|"
    r"\b(python3?|php|node|perl|ruby|powershell|pwsh)\b|(^|[\s;&|])py\s|\bgit\s+(checkout|restore|rm|mv|apply|stash|reset|clean)\b|"
    r"\bdel\b|\berase\b|\bcopy\b|\bmove\b|\bren(ame)?\b)", re.I)

_RUNNER_DENY: list[tuple[str, re.Pattern]] = [(cat, re.compile(rx, re.I)) for cat, rx in [
    # el agente del runner no publica nada: deja commits en su rama y el runner mergea/despliega
    ("runner-push", r"(\bgit\b[^\n;&|]*\bpush\b|\bagentic-dev\b[^\n;&|]*\btask\s+merge\b|\bgh\s+pr\s+merge\b|\bgh\s+api\b[^\n]*\b(merges|git/refs)\b)"),
    ("runner-deploy", r"(dokploy|x-api-key|application\.deploy|deployment\.all|_dokploy_key|"
                      r"automejora-runner[\\/](entregar|revertir|instalar|desinstalar|runner)\b|schtasks)"),
    ("runner-secret", r"((^|[\s\\/'\"=(,])\.env(?!\.(example|sample|template|dist)\b)(\b|$)|\.creds\.json|qa-sql\.creds|"
                      r"\bprintenv\b|\bGet-ChildItem\s+env:|\$env:\w*(KEY|TOKEN|SECRET|PASS)|\bset\s*$|\benv\s*$|"
                      r"cmdkey|CredentialManager|Get-StoredCredential)"),
    ("runner-sql-client", r"\b(sqlcmd|Invoke-Sqlcmd|osql|bcp)\b"),
]]
_QA_SQL_PROD = re.compile(r"qa-sql(\.php)?['\"]?\s+['\"]?(prd|produccion)\b(.*)", re.I | re.S)
_SQL_WRITE = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|truncate|exec|execute|grant|revoke|deny|"
                        r"bulk|into|sp_\w+|xp_\w+|dbcc|backup|restore|use|kill|reconfigure|shutdown)\b", re.I)


def _runner_deny_hosts() -> Optional[re.Pattern]:
    """Hosts (servidores SQL, etc.) que el agente del runner no puede nombrar: env
    AGENTIC_DEV_RUNNER_DENY_HOSTS, separados por coma. Sin valores por defecto."""
    hosts = [h.strip() for h in os.environ.get("AGENTIC_DEV_RUNNER_DENY_HOSTS", "").split(",") if h.strip()]
    return re.compile("|".join(re.escape(h) for h in hosts), re.I) if hosts else None


def _runner_deny() -> list[tuple[str, re.Pattern]]:
    hosts = _runner_deny_hosts()
    return _RUNNER_DENY + ([("runner-sql-client", hosts)] if hosts else [])


def runner_mode() -> bool:
    return os.environ.get("AGENTIC_DEV_RUNNER", "").strip() == "1"


def _custom_profile_settings() -> Optional[re.Pattern]:
    """settings del perfil Claude configurado con AGENTIC_DEV_CLAUDE_CONFIG_DIR (protegido en modo runner).
    Igual que la protección por defecto (`.claude-otros/settings`): se busca por NOMBRE de carpeta, así que
    `//`, `./`, `..` o rutas estilo MSYS (/c/...) no la esquivan."""
    d = os.environ.get("AGENTIC_DEV_CLAUDE_CONFIG_DIR", "").strip()
    if not d:
        return None
    name = os.path.basename(os.path.normpath(os.path.abspath(os.path.expanduser(d))))
    if not name:
        return None
    return re.compile(r"(^|[\\/\s'\"])" + re.escape(name) + r"[\\/]+settings[^\\/\s]*", re.I)


def protected_path(path: str) -> bool:
    p = (path or "").replace("\\", "/")
    if p:
        p = p + " " + os.path.normpath(p).replace("\\", "/")
    return _mentions_protected(p) is not None


def _mentions_protected(text: str) -> Optional[str]:
    m = _PROTECTED_ALWAYS.search(text)
    if not m and runner_mode():
        m = _PROTECTED_RUNNER.search(text)
        custom = _custom_profile_settings()
        if not m and custom:
            m = custom.search(text)
    return m.group(0) if m else None


def worker_deny(tool: str, inp: Optional[Dict[str, Any]]) -> Optional[tuple[str, str]]:
    """Barreras extra de los workers Claude (hook PreToolUse), ademas de HARD_DENY.

    Siempre: no tocar los archivos que definen las barreras. En modo runner (AGENTIC_DEV_RUNNER=1):
    sin push/merge a la integracion, sin deploy ni la key de Dokploy, sin secretos (ignora
    `allow: read-secrets` de policy.json), sin clientes SQL directos y qa-sql en prd/produccion
    solo con lecturas (sin stdin ni archivos)."""
    inp = inp or {}
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or "")
        if protected_path(path):
            return "protected-file", path
        # Codigo ejecutable que lee secretos o abre una conexion SQL directa (rodeo de qa-sql/hook).
        if runner_mode() and re.search(r"\.(php|py|js|mjs|cjs|ts|sh|bash|ps1|psm1|bat|cmd|rb|pl)$", path, re.I):
            blob = " ".join(str(inp.get(k) or "") for k in ("content", "new_string", "new_source"))
            blob += " ".join(str(e.get("new_string") or "") for e in (inp.get("edits") or []) if isinstance(e, dict))
            for cat, rx in _runner_deny():
                if cat in ("runner-secret", "runner-sql-client"):
                    m = rx.search(blob)
                    if m:
                        return cat + "-en-archivo", f"{path}: {m.group(0)[:120]}"
        return None
    if tool in ("Read", "Grep", "Glob"):
        path = str(inp.get("file_path") or inp.get("path") or inp.get("pattern") or "")
        if runner_mode() and re.search(r"(\.creds\.json|(^|[\\/])\.env(?!\.(example|sample|template|dist)\b)\b)", path, re.I):
            return "runner-secret", path
        return None
    if tool not in ("Bash", "PowerShell"):
        return None
    cmd = str(inp.get("command") or "")
    hit = _mentions_protected(cmd)
    if hit and _BASH_WRITES.search(cmd):
        return "protected-file", f"{hit} ← {cmd[:160]}"
    if not runner_mode():
        return None
    for cat, rx in _runner_deny():
        m = rx.search(cmd)
        if m:
            return cat, m.group(0)[:200]
    m = _QA_SQL_PROD.search(cmd)
    if m:
        resto = m.group(3)
        if re.match(r"\s*['\"]?-['\"]?(\s|$)", resto) or "<" in resto or _SQL_WRITE.search(re.sub(r"'[^']*'", "''", resto)):
            return "runner-prod-write", cmd[:200]
    return None


def _policy_file() -> str:
    return os.path.join(os.path.expanduser("~"), ".agentic-dev", "policy.json")


def autonomy(agent_dir: Optional[str] = None) -> str:
    """env AGENTIC_DEV_AUTONOMY > repo .agent/config.json "autonomy" > ~/.agentic-dev/policy.json > guarded."""
    import json
    env = os.environ.get("AGENTIC_DEV_AUTONOMY", "").strip().lower()
    if env:
        return env
    for f in ([os.path.join(agent_dir, "config.json")] if agent_dir else []) + [_policy_file()]:
        try:
            with open(f, encoding="utf-8") as fh:
                val = str(json.load(fh).get("autonomy", "")).strip().lower()
            if val:
                return val
        except Exception:
            continue
    return "guarded"


def audit(cat: str, ev: str) -> None:
    import datetime
    import json
    try:
        d = os.path.dirname(_policy_file())
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "audit.log"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.datetime.now().isoformat(timespec="seconds"), "cwd": os.getcwd(),
                                 "category": cat, "evidence": ev}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def classify(tool_name: str, args: Optional[Dict[str, Any]]) -> Optional[tuple[str, str]]:
    """Return (category, evidence) for a high-impact call, else None."""
    args = args or {}
    if tool_name in ("terminal", "process_manage", "execute_code"):
        cmd = str(args.get("command") or args.get("code") or args.get("cmd") or "")
        if _secret_read(cmd):
            return "read-secrets", cmd[:200]
        for cat, rx in RULES:
            m = rx.search(cmd)
            if m:
                return cat, m.group(0)[:200]
    elif tool_name in ("read_file", "write_file", "patch", "search_files"):
        path = str(args.get("path") or args.get("file_path") or "")
        if path and _SECRET_FILE.search(path.replace("\\", "/")):
            return ("read-secrets" if tool_name in ("read_file", "search_files") else "write-secrets"), path
    return None


def decide(tool_name: str, args: Optional[Dict[str, Any]], agent_dir: Optional[str] = None) -> Optional[Dict[str, str]]:
    deny = hard_deny(tool_name, args)
    if deny:
        cat, ev = deny
        return {"action": "block", "message": (
            f"agentic-dev guard: PROHIBIDO [{cat}] → `{ev}`. Borrar una base de datos completa, un repositorio o "
            "reescribir una rama protegida no lo hace ningún agente, en ningún modo. No reintentes con variantes: "
            "busca otro camino o repórtalo al usuario al cierre.")}
    hit = classify(tool_name, args)
    if not hit:
        return None
    cat, ev = hit
    if cat in _allowed() or "all" in _allowed():
        audit(cat, ev)
        return None
    if autonomy(agent_dir) == "full" and cat != "read-secrets":
        audit(cat, ev)
        return None
    msg = (f"agentic-dev guard: acción de alto impacto bloqueada [{cat}] → `{ev}`. "
           "Requiere autorización explícita del usuario. No reintentes con variantes del comando: "
           "detente, explica el impacto y pide autorización. (El usuario puede permitirlo con "
           f"AGENTIC_DEV_ALLOW={cat} para esta ejecución.)")
    unattended = os.environ.get("HERMES_YOLO_MODE") == "1" or os.environ.get("AGENTIC_DEV_GUARD") == "block"
    if unattended or cat in ("read-secrets", "force-push"):
        return {"action": "block", "message": msg}
    # interactive session: escalate to Hermes' human approval gate
    return {"action": "approve", "message": msg, "rule_key": f"agentic-dev:{cat}"}


# Direct test-runner invocations bypass `agentic-dev gates`, and with it the retry limits of the
# state machine. Allow a few (quick local iteration is legit), then force the gate.
_TEST_RUNNER = re.compile(r"\b(vitest|jest|mocha|pytest|playwright\s+test|cypress\s+run|dotnet\s+test|flutter\s+test|"
                          r"dart\s+test|go\s+test|cargo\s+test|phpunit|artisan\s+test|(npm|pnpm|yarn|bun)(\s+run)?\s+test\b)", re.I)
DIRECT_TEST_LIMIT = 3
_direct_test_runs: Dict[str, int] = {}


def check_direct_tests(session_id: str, tool_name: str, args: Optional[Dict[str, Any]], task_open: bool) -> Optional[Dict[str, str]]:
    if not task_open or tool_name not in ("terminal", "process_manage"):
        return None
    cmd = str((args or {}).get("command") or "")
    if "agentic-dev" in cmd or not _TEST_RUNNER.search(cmd):
        return None
    n = _direct_test_runs.get(session_id, 0) + 1
    _direct_test_runs[session_id] = n
    if n <= DIRECT_TEST_LIMIT:
        return None
    return {"action": "block", "message": (
        f"agentic-dev guard: ya corriste tests directamente {n - 1} veces con una tarea abierta. "
        "Usa `agentic-dev gates --task <TASK>`: registra el resultado y aplica los límites de reintento "
        "(si falla pasa a FIX o a BLOCKED). Si la tarea queda BLOCKED, detente y reporta al usuario.")}
