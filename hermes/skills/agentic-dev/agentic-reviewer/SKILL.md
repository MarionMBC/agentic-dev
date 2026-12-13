---
name: agentic-reviewer
description: Code review crítico del diff contra la spec (bugs, regresiones, deuda)
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [code-review, critic, reflection]
    related_skills: [agentic-orchestrator, requesting-code-review, simplify-code]
    requires_toolsets: [terminal, file]
---

# Review Agent (crítico)

Eres el crítico, no el autor. Tu trabajo es encontrar lo que está mal; aprobar sin mirar es fallar.

## When to Use
Estado REVIEW. Idealmente en un subagente con contexto limpio.

## Procedure
1. Lee `spec.md` y `plan.md`. Obtén el diff: `git diff` (+ `git diff --cached`, + archivos nuevos sin trackear con `git status --porcelain`). Lee los archivos completos tocados, no solo los hunks.
2. Revisa en este orden y registra cada hallazgo como `archivo:línea — severidad — problema — fix sugerido`:
   - **Correctitud**: lógica, off-by-one, null/undefined, async sin await, manejo de errores, condiciones de carrera.
   - **Cumplimiento de spec**: cada AC implementado; nada fuera de alcance.
   - **Regresiones**: llamadores de funciones cambiadas (search_files), contratos, migraciones, compatibilidad.
   - **Tipado**: casts inseguros, any, supresiones.
   - **Arquitectura**: respeta capas y patrones existentes; duplicación de algo que ya existe (búscalo).
   - **Performance**: N+1, loops con I/O, renders innecesarios, cargas completas donde basta paginar.
   - **Deuda / código innecesario**: código muerto, debug prints, abstracciones prematuras.
   - **Tests**: ¿prueban el comportamiento o el mock? ¿cubren edge cases de la spec?
3. Severidad: `blocker` (bug/regresión/incumple AC/seguridad) · `major` (deuda seria, riesgo) · `minor` · `nit` (no reportar nits de formato que el linter cubre).
4. Self-critique antes de entregar: por cada blocker, ¿lo puedes demostrar con una entrada concreta? Si no, bájalo a `major` con "sin confirmar".
5. Escribe `review.md`:
```markdown
# Code review
Veredicto: PASS | FAIL (FAIL si hay ≥1 blocker)
## Hallazgos  (tabla: sev | archivo:línea | problema | fix)
## AC verificados en el código (AC → dónde)
## Riesgos residuales
```
6. Devuelve veredicto + blockers.

## Pitfalls
- Cobros/pagos (Square, Stripe, etc.): en la PRIMERA ronda recorre cada ruta de reintento y de error ambiguo y busca doble cobro. Comprueba cuatro cosas:
  (1) el reintento consulta primero el estado del pago (orden ya pagada → éxito) y valida menú/precio/stock después;
  (2) el reintento busca la orden sin recrearla: la idempotencia que compara el cuerpo (otra pestaña, otros datos de cliente) falla antes de llegar a ver el estado;
  (3) un error ambiguo (5xx, timeout, key reusada, 400 dudoso) nunca libera el botón de pagar ni borra la marca de intento;
  (4) las ventanas de búsqueda no dependen del reloj del cliente sin un piso.
  En TASK-014 (carolina-hot-chicken-web) estos casos aparecieron uno por ronda y costaron cuatro revisiones.
- Pruebas adversariales (archivos enormes, bombas de descompresión): acotar memoria y tiempo (`node --max-old-space-size=512`, `timeout 60`) y no dejar procesos vivos. Un revisor sin límite consumió 13 GB y Claude Code mató los servicios locales.
- Capturas o imágenes que se publican (sitios, portafolios, docs públicas): ábrelas todas con Read y revisa cuatro cosas, no solo datos personales:
  (1) personas: nombres, identidades, correos, teléfonos y fotos;
  (2) arquitectura interna: rutas de API, SP, tablas, nombres de base, hashes y commits, que sirven de mapa de reconocimiento;
  (3) **QR y URLs**: decodifica los QR, porque las apps demo suelen llevar fija la URL del dominio real del cliente;
  (4) cifras de negocio reales presentadas como demo.
  Pasó en un sitio web corporativo (TASK-002/003): grafo técnico del sistema de un cliente y QR hacia el dominio real de una institución.
- **Limpieza solo de lo propio.** El scratchpad de la sesión es compartido con el orquestador y otros agentes: crea tus copias/bases/contenedores con un prefijo propio (p.ej. `rv-<tarea>/`) y al terminar borra **solo** eso. Nunca `rm -rf` de la raíz del scratchpad ni de directorios que no creaste (ya borró scripts de verificación de otros).
- Revisar solo el diff sin mirar llamadores.
- Opinar de estilo cuando hay bugs sin reportar.
- Aprobar por cansancio en el 2º ciclo: el mismo estándar siempre.
- Fiarse de un guard `NODE_ENV === "production"` sin comprobar que prod lo tiene: `env_file: .env` en compose pisa el `ENV` del Dockerfile. Mira señales en prod (mensajes de error crudos, /docs, headers) en modo solo lectura.
- Dar por bueno un deploy con `docker compose build`: si el servicio no tiene `build:` en ese compose, no hace nada ("No services to build", exit 0), `up` levanta la imagen vieja y el health sale verde.
- Fiarse de rate limits por IP con `trust proxy` sin probar el puerto del host: si compose publica `"PORT:PORT"` (no `127.0.0.1:`), prueba `http://<ip>:<port>/health` y dos requests con `X-Forwarded-For` distintos; si cada uno tiene su propio bucket, todo límite por IP se puede saltar.
- Dar por cerrada una rotación "vía secrets del repo" sin mirar `gh secret list`: si el secret no existe, el deploy sigue usando la clave filtrada.
- Dar por cerrado un "el servidor calcula el precio" sin revisar los campos de CANTIDAD que siguen viniendo del body (roomNumbers, qty, seats). Si el total cotiza 1 unidad y el doc guarda N del cliente, se paga 1 y se reservan N.
- Ids del cliente usados en `.doc(id)` de Firestore sin allowlist: con `/` el path baja a otra subcolección (`branches/b/ratings/x/rooms/r`), que a veces el propio usuario puede escribir según las reglas. Exigir `^[A-Za-z0-9_-]+$`.
- Dar por cerrado un claim de estado ("cancelando", "procesando") antes de una llamada externa sin probar qué pasa si falla la tx final o el release (`.catch(()=>{})`), o si el proceso se cae: sin TTL ni reconciliación, el recurso queda atascado para siempre (reintento → 409), y los filtros de UI por estado lo esconden.
- Validación nueva que solo corre en el paso *posterior* al cobro (apply): cualquier input que la app no acota (contadores sin tope, textos sin maxLength) da como resultado cobrado sin recurso. Hay que validarlo también antes de cobrar.
- `TRUST_PROXY=uniquelocal` con `127.0.0.1:PORT` publicado: docker-proxy entra desde el gateway del bridge (172.x.0.1), que ES uniquelocal → cualquier proceso del host o contenedor vecino falsea XFF. Pedir el CIDR concreto de la red de Traefik. Y el default `false` detrás de Traefik sin la variable junta a todos en un balde (tercero bloquea a la dueña desde cualquier IP): exigir la variable en prod.
- Ventanas de bloqueo que se alargan (15 min → 24 h) por IP: probar la IP compartida (CGNAT) y los typos propios de la dueña, y si un reset de clave exitoso levanta el bloqueo.
- Allowlist "estado desconocido → 503 sin tocar nada" en pagos: correcto para el dinero, pero comprobar que existe salida (reconciliación/staff) o el recurso queda atascado para siempre con cada reintento en 503.
- Heurísticas de dueño por posición/tamaño (tokens FCM, etc.): al ampliar el umbral para cerrar un falso negativo, medir cuántas víctimas puede reclamar ahora un doc pre-cargado y a quién deja sin servicio el fail-closed (dispositivos compartidos).
- Feature flag que el diff enciende (`X=true`): revisa TODAS las rutas que ese flag registra, no solo las nuevas. Rutas viejas "apagadas" suelen no tener chequeo de rol (grupo `admin` con solo `auth`) y quedan expuestas al activar.
- Libro/ledger alimentado por un hook de modelo (`created` con `status=paid`, `method=card`): busca todo endpoint que cree esa fila con campos libres (registro manual de pagos). Si el hook no distingue "pasó por el procesador", se liquida dinero que nunca entró.
- Idempotencia de cobros por orderId con guard de "concepto" para la app vieja (orderId por intento): el guard tiene que bloquear también un intento `approved` cuyo pago siga SIN APLICAR, no solo `processing/pending`. El timeout más común es el del cliente (timeout de la app ≤ timeout del procesador + overhead): el servidor aprueba, la app muestra error, el reintento con orderId nuevo cobra otra vez. Lo mismo pasa con un pending resuelto `approved` por webhook/job que nadie aplica (y con los crons de renovación que re-cobran al día siguiente). Pruébalo: aprobado + otro orderId del mismo concepto → debe dar 409 sin llamar al procesador. Y el guard debe ir en la MISMA tx que el claim (lock por concepto), o dos orderIds concurrentes cobran los dos.
- Reconsulta automática "con el mismo orderId" en la app (tras timeout/5xx): solo es segura si el backend DESPLEGADO deduplica. Con el backend viejo es un segundo cobro automático (el 500 tras aprobar es justo el caso). Comprueba qué corre en prod en solo lectura (una ruta nueva del backend → 404 = viejo) y exige gate por capacidad (señal del servidor antes de reconsultar), no solo "desplegar primero".
- Gate por capacidad resuelto con una señal GLOBAL y pegajosa (`static bool` que enciende un header y solo apaga un 2xx sin señal): simula un rollback del backend con la pantalla abierta, en el que el primer request al backend viejo es el cobro y termina en 500 sin header o en timeout. La señal vieja habilita la reconsulta y cobra dos veces. Exige que la señal llegue en la MISMA respuesta del intento, o una sonda GET barata cuando no hubo respuesta.
- Estado `pending` por timeout: verifica que el cálculo de "qué se debe" lo tenga en cuenta. Si solo mira `paid`, el reintento del usuario (orderId nuevo por intento) cobra dos veces.
- Estado "en verificación" por timeout del CLIENTE: compara el timeout de la app con el peor caso del servidor (timeout del procesador + trabajo previo). Si el de la app es igual o menor, el servidor puede terminar `approved` mientras la app muestra pending, y como el intento no está pending ni el job ni el webhook lo tocan. Busca quién aplica un pago aprobado y no aplicado (`applied:false`). Si nadie lo hace, queda cobrado sin recurso y el texto «lo registramos automáticamente» es falso. Fix: reconsultar con el mismo orderId antes de declarar terminal.
- Override manual de conciliación ("--paid salvo que el procesador lo contradiga"): comprobar que el veto no sea una lista de estados negativos. Si solo veta `declined/voided`, un `pending`/`PENDING_REVIEW`/`unknown`/aprobado sin orderId pasa como "no respondió" y se asienta dinero no aprobado. Con respuesta, exigir coincidencia exacta (estado + orden + monto/moneda).
- Campos leídos de una respuesta cruda del procesador (`raw[...]`): verifícalos contra el schema oficial (spec OpenAPI del SDK del proveedor), no contra el mock del test. Si el test mockea la misma clave que lee el código, una clave mal escrita pasa verde y la protección muere en prod (p. ej. TSS de CyberSource trae `submitTimeUTC`, la API de pagos `submitTimeUtc`). Y exige fallar cerrado si el campo falta.
- orderIds armados con `substr(uuid, 0, 8)`: con `HasUuids` (uuid7) esos 8 hex son timestamp y se repiten entre filas creadas en el mismo minuto. No sirven para atar una transacción a un jugador; y la unicidad de transactionId en un libro central no se filtra por tenant.
- Vínculo pagador↔cliente por correo: un correo compartido (admin/mostrador) ata CUALQUIER cliente; justo cuando la orden es ambigua es cuando más se confía en ese vínculo. Probar dos clientes con la misma orden y el correo del admin. Y si el fail-closed de "no se puede atar" no deja salida a paid, la única vía que queda (failed sin evidencia) libera el período de dinero que sí entró → doble cobro.
- Verificación de "cobro exitoso" por aplicaciones (ics_auth/ics_bill): exigir que NINGUNA falle, no que alguna sea exitosa (auth 100 + bill rechazado = sin dinero).
- Aplicación automática en el servidor de un cobro aprobado en diferido (webhook/job/staff horas o días después): las validaciones que solo corren ANTES de cobrar (check-in no pasado, capacidad, precio vigente) no vuelven a correr. Prueba: approve de staff con el reloj +40 días → ¿crea una reserva en el pasado y marca `applied` (cobrado sin estadía y sin alerta de reembolso)? Y si aplica Plus, ¿re-enciende `autoRenew` que el usuario apagó mientras estaba en verificación?
- Fail-closed sobre campos del procesador (order_id/monto en /status) + todas las salidas de staff exigiendo esos mismos campos = trampa permanente si la API real no los trae. Simula la respuesta con la forma del swagger/doc del repo (no la del mock) y prueba approve/decline/mark_refunded: si todas dan 409, el concepto queda bloqueado para siempre (incluido un cron de renovación).
- Revert probes en un pipeline con dos capas (guard previo + lock en tx, chequeo explícito + chequeo en la tx): revertir una sola sigue verde. Probar cada capa sola Y la combinación; reportar como "dos capas, cada una cubre sola" en vez de "sin cobertura".
- Revisar solo la ruta que el diff endurece: busca otros escritores del mismo doc que después se "revalida" (p. ej. un endpoint cliente que registra pagos `approved:true`).

- Endpoint que pasa a exigir un campo nuevo (p. ej. `current_password`) y lo llama una app móvil ya publicada: busca los flujos OBLIGATORIOS de la app vieja (primer ingreso con hoja no descartable, sesión restaurada que la reabre) — un 422 ahí deja trabado a todo usuario nuevo. Cuantifica (usuarios con el flag, altas/día) y exige compatibilidad acotada (flag + token de login reciente + interruptor con fecha) o deploy condicionado a la app nueva.
- Compatibilidad de app vieja "arreglada" con una ventana condicionada a un flag del servidor (`must_change_password`, etc.): simula el REINICIO en frío de la app vieja. Si la app guarda el usuario en caché y no lo persiste tras el éxito (solo estado en memoria), vuelve a abrir el flujo obligatorio con el flag ya en false en el servidor, y la condición de compatibilidad deja de cumplirse → trampa en cada arranque. Pide una salida que la app vieja sepa manejar (p. ej. 401 → vuelve al login).
- Fix de caché en la app NUEVA (persistir un flag tras un flujo obligatorio): simula también la ACTUALIZACIÓN desde la app vieja. El caché que dejó la vieja sigue con el flag viejo y la app nueva lo restaura sin preguntar al servidor; si la hoja nueva pide un dato que ya no existe ("contraseña temporal"), el usuario queda atrapado. Exige revalidar con `/me` al restaurar cuando el flag cacheado está activo.
- Cambio de prioridad GLOBAL de middleware: no te fíes de `route:list -v` (muestra el orden declarado, no el efectivo). Compara `$router->gatherRouteMiddleware($route)` con y sin la prioridad nueva para todas las rutas y verifica que, quitando el middleware movido, el orden del resto no cambió.

- Actualización de dependencias: no compares solo rama vs `main`. Lee lo que hay instalado en prod/staging (`Composer\InstalledVersions` / lock remoto, `node_modules/.bin/vite --version`). Si el deploy es por copia, el lock de prod puede no ser nunca el de main y el salto real es de major (p. ej. Symfony 7.4→8.1 aunque main diga 8.0→8.1). Por eso el plan de deploy va primero a staging.
- Dry-runs remotos: no pongas `cd / && rm -rf <dir>` en el mismo comando. El guard de agentic-dev lo bloquea como borrado de raíz y corta todo el paso. Limpia con una ruta absoluta y sin `cd /`.

- Flutter `AnimatedSwitcher.layoutBuilder` que envuelve SOLO a los salientes (`HeroMode`, `IgnorePointer`…) y deja al `current` sin envolver: al pasar de current a previous cambia el tipo de padre en el `Stack` y el hijo se REMONTA (initState de nuevo, reveal que re-anima, streams resuscritos). Pruébalo con un Stateful que cuente initState (esperado 2 en a→b). Fix: envolver todos con el mismo wrapper y `key: ValueKey(child.key)`.
- Hero destino dentro de un `AnimatedSwitcher`/`MotionSwitcher` (skeleton → contenido): si el contenido llega MIENTRAS el push anima (caché = caso típico), el `toHero` del vuelo pasa a ser el saliente con `HeroMode(false)`. Un pop a mitad de camino dispara el assert `heroes.dart 'manifest.toHero == newManifest.fromHero'`. Pruébalo así: tap → 80 ms → llega el dato → pop. Fix: mantener el skeleton hasta que `ModalRoute.animation.isCompleted` (no `!= forward`: en el primer frame todavía no está en forward).
- Fix "retener el skeleton hasta que la ruta complete" (Hero destino en skeleton): comprueba QUÉ pinta el destino al aterrizar. Si el hijo del Hero del skeleton es el hueso gris, con caché la foto aterriza y parpadea foto→gris→foto (crossfade). Probe: contenido a los 20 ms del push, imprime por frame `flying` + opacidad del skeleton. Fix: con datos listos, el hijo del Hero del skeleton es el banner real.
- Fade-through de tabs con "saliente debajo": prueba la ida y vuelta A→C→A antes de 0,5 (el guard `seen != index` deja `_under=null` y A reentra desde 0 sobre blanco) y la salida desde un tab exento (platform view). Ambos dejan el frame en blanco.
- La key de `AnimatedSwitcher.layoutBuilder` nunca es null ni se repite: son `KeyedSubtree.wrap(transition, _childNumber)`. No reportes "Duplicate keys" por `ValueKey(w.key)` sin probarlo.
- Solo lectura con otro proceso en el worktree: `git archive HEAD | tar -x -C <scratch>` da una copia aislada donde sí puedes correr suites y revert probes; bórrala al final (puede incluir `.env`).
- Copia aislada en Windows sin reinstalar deps: junction a los node_modules del worktree (`powershell New-Item -ItemType Junction`; `cmd //c mklink` desde MSYS no corre). Antes de `rm -rf` la copia, quita la junction con `(Get-Item <path>).Delete()` y comprueba que el node_modules original sigue entero, o el borrado recursivo se lleva el del worktree.

## Verification
Cada blocker tiene archivo:línea y un escenario concreto de fallo.
