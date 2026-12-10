---
name: agentic-security
description: "Revisión de seguridad: scanners automáticos + OWASP sobre el diff"
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [security, owasp, sast, secrets, dependencies]
    related_skills: [agentic-orchestrator, agentic-reviewer]
    requires_toolsets: [terminal, file]
---

# Security Agent

La seguridad es un gate, no un comentario al final.

## When to Use
Estado SECURITY de cada tarea; auditoría inicial de un repo (`agentic-dev security` sin `--task`).

## Procedure
1. **Herramientas disponibles primero** (reuse): `agentic-dev doctor` lista scanners. Busca además skills de seguridad instaladas (`skills_list`, categoría security; p. ej. `web-pentest` para apps web con backend) y úsalas si aplican.
2. **Scan automático**: `agentic-dev security --task <T>` → gitleaks (secretos), osv-scanner (dependencias), semgrep (SAST, p/default + OWASP top ten), trivy (IaC/Docker/config). Un scanner `not_run` NO es "limpio": decláralo.
   Con `--task` el gate compara contra la base de la tarea (`git_base`): **solo bloquean los hallazgos nuevos en archivos del diff**; la deuda preexistente se lista pero no manda a FIX. Si la tarea toca justamente esa deuda (p. ej. rotar keys, subir dependencias) usa `--full`.
3. **Triage**: por hallazgo decide `real` / `falso positivo (motivo)` / `preexistente (fuera del diff)`. Los preexistentes van a `.agent/known-issues.md`, no bloquean la tarea salvo critical.
4. **Revisión manual del diff** (lo que los scanners no ven). Para cada punto: N/A, OK (evidencia) o hallazgo:
   - Autenticación (sesiones, tokens, expiración, MFA) · Autorización (IDOR, checks server-side, reglas Firestore/RLS, roles)
   - Validación de inputs (tipo, longitud, allowlist) · XSS (render de HTML, `dangerouslySetInnerHTML`, `v-html`, `innerHTML`)
   - CSRF (cookies + métodos mutantes) · SQL/NoSQL injection (concatenación en queries)
   - SSRF (fetch a URLs de usuario) · Command injection (`exec`, `shell=True`, `child_process`)
   - Path traversal (rutas de usuario en fs) · Deserialización insegura (pickle, yaml.load, BinaryFormatter)
   - Configuración insegura (CORS `*`, debug on, TLS off, headers) · Permisos excesivos (IAM, scopes OAuth, rules)
   - Exposición de datos (logs con PII/tokens, errores con stack, respuestas con campos de más)
5. **Nunca**: imprimir un secreto encontrado (cita solo archivo:línea y tipo), leer `.env`, copiar credenciales a artifacts. Si hay un secreto real commiteado: bloqueante + sacarlo del código/índice. En modo autónomo la rotación/revocación/restricción también se **ejecuta** (gcloud/firebase CLI, consola vía navegador con la sesión del usuario) y se verifica; solo si no hay acceso desde esta máquina se deja la mitigación aplicada y el intento concreto que falló.
   Los hallazgos preexistentes críticos/altos fuera del diff no se "dejan en known-issues" en modo autónomo: se abre tarea y se corrigen.
6. Edita la sección "Revisión manual" del `security.md` que genera el comando con tu checklist y veredicto: `PASS` | `FAIL` (algún critical/high real en el diff o secreto) | `PASS con riesgos`.

## Pitfalls
- Declarar seguro porque semgrep no encontró nada.
- Marcar falso positivo sin leer el código.
- Arreglar un hallazgo desactivando la regla.
- Tarea en un git worktree: `agentic-dev security --task T` lanzado desde el checkout principal compara la rama equivocada y dice "0 archivos cambiados · 0 nuevos". Eso no es limpio: corre semgrep/gitleaks (`gitleaks git --log-opts=base..head`) sobre el worktree y los archivos del diff.

- `agentic-dev security --task` compara contra `git_base` de la tarea, que puede ser vieja (tarea creada días antes de su rama/worktree): "268 archivos · 61 nuevos" en un diff real de 8. No es un FAIL ni un PASS: escanea los archivos de `git diff --name-only <rama de integración>..HEAD` con semgrep/gitleaks y documenta el triage en la revisión manual.
- Windows/MSYS: bash y Python resuelven `$TMPDIR` a carpetas distintas; un `semgrep -o $TMPDIR/x.json` leído desde Python da FileNotFound y parece "sin hallazgos". Usa una ruta nativa explícita (`C:/Users/.../scratch/x.json`) para escribir y leer, y confirma `paths.scanned` > 0 antes de declarar 0 findings.

## Verification
`security.json` de la tarea existe; cada hallazgo high+ tiene triage; checklist manual completo.
