# Plan — Agente de búsqueda de empleo (LangGraph + GitHub Actions + GLM)

Fecha: 2026-10-08 · Owner: Alejandro More · Org: [alejandro-jobsearch](https://github.com/alejandro-jobsearch)

## 1. Objetivo

Automatizar el ciclo **buscar → filtrar → puntuar (ATS antes) → decidir → adaptar CV → puntuar (ATS después) → preparar brechas → trackear**, con un humano aprobando antes de postular. Nada se envía automáticamente.

## 2. Arquitectura: dos repositorios

| Repo | Visibilidad | Contenido |
|---|---|---|
| `alejandro-jobsearch-agent` (este) | **Público** | Motor: código Python + LangGraph, workflow reutilizable, configs de ejemplo, tests. Sin datos personales. Pieza de portafolio. |
| `alejandro-jobsearch-data` | **Privado** | `config/criteria.yml` (piso salarial, lanes, exclusiones), `config/applied.yml` (historial), texto de CV base EN/ES, Issues = vacantes, GitHub Project = kanban. **Aquí van los secrets y aquí corre el cron.** |

**Por qué así:** en un repo público los logs de Actions y los Issues son públicos. Tu empleador o un reclutador podría ver a qué postulas y tu piso salarial. El cron corre en el repo privado y llama al workflow reutilizable del público (`workflow_call`). Un cron diario de unos 5 minutos son ~150 min/mes, dentro de los 2,000 min gratis de un repo privado.

```
alejandro-jobsearch-data (privado)              alejandro-jobsearch-agent (público)
  .github/workflows/daily.yml  ──uses──▶  .github/workflows/pipeline.yml (workflow_call)
  secrets: MAAS_API_KEY                         src/jobagent/ (LangGraph)
  config/*.yml  ◀──lee── ┐                      config/examples/*.yml
  Issues + Project  ◀──escribe── pipeline
```

## 3. Stack

- Python 3.12, `uv` para dependencias
- `langgraph` (grafo + checkpoint + `interrupt` para la aprobación humana)
- `python-jobspy` (LinkedIn/Indeed/Glassdoor/Google sin login) + `httpx` para las APIs públicas de Greenhouse, Lever y Ashby
- `openai` SDK apuntando a **Huawei ModelArts MaaS** (compatible con OpenAI)
  - `MAAS_BASE_URL=https://api-ap-southeast-1.modelarts-maas.com/openai/v1`
  - `MAAS_MODEL=glm-5.3`
- `pydantic` (esquemas `Job`, `Score`), `rapidfuzz` + SimHash (dedupe), `python-docx` (leer CV)
- GitHub: Issues + Projects v2 vía `gh api` / GraphQL

## 4. El grafo (LangGraph)

```
source ─▶ normalize ─▶ dedupe ─▶ hard_filter ─▶ ats_before ─▶ llm_score ─▶ route
                                                                             │
                                          score ≥ 75 ─▶ create_issue ─▶ digest
                                          60–74 + empresa objetivo ─▶ create_issue (label: watch)
                                          < 60 ─▶ discard_log
---------------------------------- local (a pedido) ----------------------------------
issue aprobado ─▶ tailor_cv ─▶ ats_after ─▶ gap_analysis ─▶ [gap_deck] ─▶ update_issue
```

- **Nube (Actions):** de `source` a `digest`. Sin escribir archivos docx.
- **Local (Claude Code):** de `tailor_cv` en adelante, porque el chequeo de 2 páginas usa Word COM (Windows). Se dispara con un comando, por ejemplo `/postular 42`.

## 5. Scoring

1. **ATS antes (determinístico, sin LLM):** se extraen keywords de la vacante (skills, certificaciones, herramientas, seniority) y se mide su cobertura en el texto del CV base, en el idioma de la vacante. Resultado: `% cobertura` + keywords faltantes. Idea tomada de `career-ops/keyword-match.mjs` (MIT).
2. **Match LLM (glm-5.3):** la rúbrica de `01-Criterios-Match.md` §9 (seniority 25, dominio 25, industria 20, operator/vendor 15, geo 10, compensación 5) + la regla anti-falso-positivo §8 como instrucciones de sistema. Salida en JSON validado con pydantic: score por dimensión, banda, brechas, inglés sí/no, justificación de 2 líneas.
3. **ATS después:** el mismo cálculo del punto 1 sobre el CV adaptado. El Issue muestra el delta (por ejemplo 58% → 84%).

Regla dura: **las keywords se reformulan, nunca se inventan.** Si una brecha es real, va al deck de preparación, no al CV.

## 6. Tracking

- **1 Issue por vacante** en el repo privado. Título: `[Empresa] Rol`. Cuerpo: link, fuente, fecha, score por dimensión, ATS antes/después, brechas.
- **Labels:** `lane:A|B|C`, `band:90+|75-89|60-74`, `lang:en|es`, `src:linkedin|greenhouse|…`, `english-work`
- **Project v2 (kanban):** Nueva → Evaluada → CV listo → Postulada → Entrevista → Oferta / Cerrada
- **Dedupe persistente:** `state/seen.jsonl` en el repo privado (hash de URL + empresa/rol normalizado + SimHash del texto de la vacante).
- **Digest diario:** un comentario en un Issue fijado "Digest" con las nuevas del día, ordenadas por score.

## 7. Fases

| Fase | Entregable | Criterio de "hecho" |
|---|---|---|
| **0. Setup** | 2 repos, secret `MAAS_API_KEY`, variables MAAS, labels, Project | `gh workflow run` corre un "hello LLM" contra glm-5.3 |
| **1. Sourcing** | `sources/jobspy.py`, `sources/greenhouse.py`, `lever.py`, `ashby.py` → `Job` normalizado | Corrida local devuelve ≥ 50 vacantes con los términos de los lanes A/B/C |
| **2. Filtro + dedupe** | Exclusiones §7, historial §11, antigüedad ≤ 60 días, `seen.jsonl` | Re-ejecutar no crea duplicados; las vacantes ya postuladas salen marcadas |
| **3. Scoring** | `ats.py` (antes) + `llm_score.py` (glm-5.3, JSON) | 10 vacantes históricas puntuadas con un error de ±10 pts frente a tu juicio (calibración) |
| **4. Tracker + cron** | `tracker.py` (Issues + Project), `daily.yml` en el repo privado | Una semana de corridas diarias sin intervención |
| **5. Local / postular** | Skill de Claude Code `/postular <issue>`: CV docx adaptado + ATS después + deck (reusa `prep_gap_deck.py`) | 1 postulación real cerrada de punta a punta con el Issue actualizado |
| **6. Portafolio** | README con diagrama, demo con datos ficticios, tests, badge de CI | Repo fijado en tu perfil |
| **7. Métricas** (opcional) | Embudo por lane/fuente/score → tasa de respuesta | Reporte mensual automático |

## 8. Riesgos

| Riesgo | Mitigación |
|---|---|
| LinkedIn bloquea las IPs de Actions (429) | Bajo volumen (≤ 3 búsquedas, `hours_old=24`); si falla, la fuente LinkedIn corre en local y sube el resultado |
| Los términos de servicio de LinkedIn/Indeed prohíben el scraping | Solo lectura de endpoints públicos de invitado, uso personal y bajo volumen; las APIs de ATS son públicas y no tienen ese problema |
| Datos personales filtrados en el repo público | `.gitignore` estricto; config real solo en el repo privado; los ejemplos usan datos ficticios |
| Cuota o latencia de MaaS | Prefiltro determinístico antes del LLM y caché por hash de la vacante |
| Sobreestimar el match | Regla §8 en el prompt + calibración contra casos conocidos (ManpowerGroup 90→73) |

## 9. Reutilización de career-ops (MIT, en `reference/`, no versionado)

- `fingerprint-core.mjs` → SimHash para detectar la misma vacante re-publicada por una agencia
- `keyword-match.mjs` → enfoque de cobertura ATS
- `templates/ats-rules.yml`, `templates/portals.example.yml` → reglas ATS y lista de empresas con Greenhouse/Lever/Ashby
- `modes/` → ideas de prompts de evaluación

No se ejecuta su código. Solo se usa como referencia de diseño.

## 10. Bitácora

**2026-10-08 — Fase 0 (parcial)**
- Org `alejandro-jobsearch` con los 2 repos; local en `C:\Projects\alejandro-jobsearch\`.
- El secret `MAAS_API_KEY` está en el **environment `poc`** del repo privado. Los jobs que lo usen declaran `environment: poc`, que en el workflow reutilizable se recibe como input.
- `llm-smoke` en verde. glm-5.3 es un **modelo de razonamiento**: la completion simple tarda 1.6 s y la respuesta en JSON (`response_format=json_object`) unos 15 s. Implicancia: antes de llamar al LLM hay que aplicar el prefiltro determinístico, y el scoring en lotes debe correr en paralelo (5–8 workers).
- Labels del tracker creados en el repo privado.
- Pendiente: tablero Project v2. Necesita el scope `project` en `gh` y un PAT clásico con `project` como secret para Actions.

**2026-10-08 — Fase 1 (grafo de fuentes)**
- `graph.py`: grafo LangGraph con `source_boards` y `source_jobspy` en paralelo, que confluyen en `prefilter` (título + dominio + geografía + dedupe).
- Prueba local con 7 días, 23 términos × 2 ubicaciones: **4,820 avisos → 68** (todos de Perú), sin ningún 429 de LinkedIn, en 19 min. Con el filtro de dominio, 68 → ~50.
- Google (vía JobSpy) no devuelve datos, así que se quitó. Los boards de las empresas de IA no publican en Perú: sus roles LATAM son presenciales en MX/BR. Quedan 8 boards con presencia LATAM verificada.
- Fase 1b (amazon.jobs y Workday): hecha el 2026-11-09, ver abajo.

**2026-10-08 — Fases 2–3 (memoria, historial, scoring)**
- Nodos nuevos: `unseen` (state/seen.jsonl) → `mark_applied` (rapidfuzz contra applied.yml: mismo rol = no se puntúa; misma empresa = nota) → `score_one` ×N vía `Send` (en paralelo, `max_concurrency=6`) → `remember`.
- Scoring con glm-5.3 sobre 9 vacantes reales de 24 h: el orden y las justificaciones son coherentes; la regla anti-falso-positivo se aplica.
- glm-5.3 envuelve el JSON en ```` ```json ```` aun en modo `json_object`, así que se extrae el objeto antes de validar.
- ATS: el cruce por frase exacta daba 10–41%. Con keywords de 1–3 palabras y cruce por palabras (prefijo, sin stopwords) da 58–71% en roles afines y 30% en roles ajenos.
- Opción `rescore_run_id` en el workflow para re-puntuar sin volver a buscar.
- Volumen diario observado: ~5,000 avisos → ~13 tras prefiltro → ~10 nuevas.

**2026-10-09 — Fase 4 (tracker + cron)**
- Nodo `track` (`tracker.py`): un Issue por vacante con score ≥ 75, o ≥ 60 si la empresa está en `watch_companies` (label `watch`; el match es por palabra completa). Cada Issue entra al Project v2 con Status=Nueva, Score, ATS antes, Empresa, Lane y Fecha. Además, un comentario diario en el Issue "📬 Digest diario".
- Prueba real: 4 Issues creados (Xertica 84, Periferia 80, INFORMÁTICA DELTA 78, Globant 73 watch) con sus campos en el tablero.
- Cron diario 07:00 Lima en el repo privado: corrida completa con `track` + `write_state`. Sin `PROJECT_TOKEN`, no trackea ni guarda estado, para que no se pierdan vacantes.
- Las vacantes con error de scoring no se guardan en `seen`, así se reintentan en la corrida siguiente.

**2026-10-09 — Fase 5 (postular, local)**
- `postular.py` tiene tres pasos: `fetch` (lee del Issue el bloque oculto `jobagent-meta` con keywords, idioma y brechas), `build` (copia el CV maestro y cambia solo el texto: titular, resumen, bullets por rol y líneas de skills; luego calcula el ATS después y cuenta páginas con Word COM) y `publish` (comenta en el Issue y pone la tarjeta en "CV listo" con ATS despues).
- La redacción la hace Claude Code con el skill `postular` del repo privado: solo logros `verified`, reformular sin inventar, regla de certificaciones vencidas y presupuesto de 2 páginas.
- Primer caso real, Xertica Data & AI Lead: **ATS 62% → 97%, 2 páginas**. Solo quedó fuera "AI-First", que es la metodología de la empresa y no se inventa. Se necesitaron 3 iteraciones para entrar en 2 páginas (titular en 1 línea y resumen ≤ 5 líneas).
- Perfil extendido revisado con Alejandro: 45 logros verified; CV maestros corregidos (Scrum Fundamentals, EXIN Cloud Computing Foundation).

**2026-10-14 — Fuente HireHive**
- Nuevo proveedor `hirehive` en `sources/boards.py` (API pública `https://<slug>.hirehive.com/api/v1/jobs`, paginada de a 30 por `nextPage`). Motivo: una vacante de arquitectura en un banco de inversión local estaba solo en su HireHive y JobSpy no la encontró (publicada antes de que existiera el cron y con un título fuera de los términos de búsqueda).

**2026-10-30 — Fuente Bumeran Perú**
- Nuevo nodo `source_bumeran` (`sources/bumeran.py`), en paralelo con boards y JobSpy. Motivo: una vacante de arquitectura de datos e IA en un holding financiero estaba solo en Bumeran.
- La API de búsqueda y las páginas de aviso tienen el desafío anti-bots de Cloudflare, y no se intenta saltarlo. Se usa el sitemap público de `robots.txt` (`sitemap_avisos_bum.xml`, ~36 mil avisos, `lastmod` igual para todos): solo título y empresa, sin descripción ni fecha.

**2026-11-01 — Bumeran: triage en vez de scoring por título**
- La primera corrida (31-oct) puntuó 45 avisos solo por el título y creó 8 Issues: el LLM puso compensación 100 con salario desconocido y calculó ATS/keywords sin requisitos reales.
- Los avisos de Bumeran sin descripción ya no se puntúan ni crean Issues: `fan_out` los manda a `passthrough` con banda `triage` y el digest los lista (empresas watch primero) con un enlace «evaluar» al formulario de intake prellenado.
- `jobagent.intake` (formulario `bumeran-intake.yml` del repo de datos) puntúa el aviso con la descripción completa pegada y actualiza ese mismo issue en el Project v2, con deduplicación por URL e historial de postulaciones; si faltan datos comenta qué corregir. `bumeran.enabled: false` apaga la fuente.
- Coincidencia por frase: las palabras del término en orden y contiguas, ignorando artículos y senior/sr, con género y plural plegados y sin prefijos ("arquitecturas" ya no es "arquitecto"). Se quitó el término "IA".
- Solo avisos con id mayor a `state/bumeran.json` (los ids son correlativos); `max_jobs: 25`. Reclutadoras frecuentes que no están en el sitemap de empresas (`RECRUITERS`, más `bumeran.companies`) se separan del título.

**2026-11-04 — Bumeran: descripción vía índice de búsqueda**
- Roles regionales (2026-11-06): `geo_rescue_places` + `geo_rescue_text` conservan avisos de otros países de la región cuyo texto los abre a toda la región; la estadística `geo_rescued` los cuenta.
- Fuente `exa` (2026-11-06): búsqueda web cada `exa_search.every_days` días, con la fecha en `state/exa.json`. Los resultados son páginas: se separa rol y empresa por patrones, se descarta lo que no parece aviso y se verifica con `is_closed` que la página siga viva. Se omite con `--skip exa`.
- Una postulación fallida con el mismo título ya no bloquea un aviso nuevo (`applied_match`): pasa al historial como "posible relanzamiento".
- Con `EXA_API_KEY`, `bumeran.enrich` pide a Exa (`/contents`) el texto de los avisos nuevos y estos se puntúan como cualquier otra fuente. Los que el índice no tenga, o todos si Exa falla o no hay clave, siguen yendo al triage del digest.
- Descartado Playwright: el contenido del aviso se carga con JavaScript tras el desafío de Cloudflare y pasarlo sería evadir la protección anti-bots. El motor no visita las páginas de aviso.

**2026-11-05 — Remoto internacional**
- Nuevo nodo `source_remote` (`sources/remote.py`), en paralelo con las demás fuentes: Himalayas (filtra por país y zona horaria), We Work Remotely (RSS) y Get on Board. Cada fuente falla sola. Remotive y RemoteOK se probaron y quedaron fuera por volumen o por falta de elegibilidad.
- En JobSpy, una ubicación puede buscar un subconjunto de términos (`terms`), para sumar remoto sin alargar toda la corrida.
- Elegibilidad en dos pasos: `eligibility_drop` en el prefiltro (sin LLM, solo fuera de `geo_local`) y `remote_eligibility` en el scoring. `restricted` es exclusión dura.
- Carril D con `scoring.lane_weights`, aplicado solo si la elegibilidad está confirmada. `scoring.total` es ahora el único cálculo, usado por `graph` e `intake`.
- Salario no publicado: compensación 60, no 100 (baja 2 puntos a esas vacantes). Un contractor sin fecha de fin ya no cuenta como temporal.

**2026-11-09 — Webs de empleo propias, Computrabajo, multilaterales y headhunters**
- Nuevos proveedores en `sources/boards.py`: `workday` (API JSON `wday/cxs`; `country` aplica la faceta de país, porque la búsqueda de texto también busca en descripciones y trae avisos de cualquier país), `successfactors` (RSS de Career Site Builder, 20 avisos por palabra clave; `place` se agrega con AND), `amazon` (amazon.jobs por país ISO-3) y `michaelpage` (lista de un área y JSON-LD `JobPosting` de cada aviso).
- Los cuatro leen primero una lista y solo descargan el detalle de los títulos que pasa el prefiltro (`boards.FILTERED`: `source_boards` les pasa `keep=Prefilter.title_ok`). Las claves extra de cada board en la config se pasan como argumentos.
- Exa: una consulta puede ser `{q, domains}` para buscar solo en esos sitios (`includeDomains`, y entonces no se aplica `exclude_domains`). Se usa para ATS chicos, Workday/SuccessFactors que no se pudieron configurar, Computrabajo, Torre, multilaterales y headhunters.
- Computrabajo responde 403 a clientes automáticos y no se intenta evadir: solo se usa lo que Exa tiene indexado. De su título se sacan rol, empresa y distrito; sus páginas de listado se descartan.
- Torre pide login en su API (401): solo vía Exa. Los nombres de sitio de Workday no se pueden deducir (422 con sitio equivocado, 406 en la raíz) y hubo que confirmarlos uno por uno.

**2026-11-09 — Autodescubrimiento de boards y Jobicy**
- `remember` agrega a `state/boards.json` el board de Greenhouse, Lever, Ashby o Workday detrás de cada vacante con score ≥ `tracker.watch_min` (URL del aviso o `apply_url`, que JobSpy trae como `job_url_direct`). `source_boards` lee esos boards junto a los de la config (`all_boards`). `discovery.enabled: false` lo apaga; Workday descubierto se filtra por `discovery.workday_country`.
- Nueva fuente remota `jobicy` (API pública, `geo=latam`). Su búsqueda por etiqueta no filtra (devuelve lo mismo con cualquier tag), así que se leen los 50 más recientes y decide el prefiltro.

**2026-11-22 — We Work Remotely: "Anywhere in the World" se verifica en el ATS de la empresa**
- La etiqueta "Anywhere in the World" de WWR no es confiable: las 3 revisadas a mano (LaunchDarkly, Grafana Labs, Storyblok) y 8 de 8 en una prueba con el feed real eran solo EE.UU. o Europa en el aviso original.
- Nuevo `sources/origin.py`: busca el aviso en Greenhouse, Lever o Ashby (link del RSS, o board con el nombre de la empresa y el mismo título; si hay varias variantes regionales no adivina) y usa esa ubicación y `apply_url`. Las páginas de WWR tienen desafío de Cloudflare y no se visitan.
- Si no se encuentra, o el ATS solo dice "Remote", el aviso queda con `Job.region_unverified`: el LLM recibe una nota y `scoring._apply_board_rule` baja `peru_ok` a `unclear` (sin pesos de carril).
- Las búsquedas en ATS solo se hacen para avisos que pasan el filtro de título y son nuevos (`keep`, como JobSpy).

**2026-12-13 — Tope diario de OpenRouter y avisos en portugués**
- Con Nemotron free (desde 2026-11-21) los días con más de ~50 vacantes nuevas quedaban sin puntuar hasta el día siguiente (05-dic: 33 de 102). Al recibir `429 ... free-models-per-day`, `llm.fall_back` pasa el resto de la corrida a MaaS (si `MAAS_BASE_URL` y `MAAS_API_KEY` están). Los 429 por minuto no cambian de proveedor.
- `LLMScore.lang` acepta cualquier idioma: "es" usa el CV ES y el resto (p. ej. "pt") el EN. Antes un aviso en portugués fallaba la validación en cada intento.

**2026-12-13 — Energía, petróleo y minería en Perú**
- Nuevos lectores: `smartrecruiters` (API pública de postings por país) y `hiringroom` (la página `<slug>.hiringroom.com/jobs` se genera en el servidor; se lee la lista y la descripción solo de los títulos que pasan el prefiltro). Ambos en `FILTERED`.
- `successfactors` ignora el ítem "No hay ofertas de trabajo disponibles" que algunos portales devuelven con la búsqueda vacía.
- Las empresas y portales concretos se configuran en el repo de datos.

**2026-12-15 — Descripciones de LinkedIn vacías en CI**
- Desde fines de noviembre, las vacantes de LinkedIn que creaba la corrida diaria llegaban sin descripción: desde GitHub Actions el lector de la página del aviso devuelve vacío (desde una conexión doméstica funciona). Se puntuaban solo por el título.
- Nuevo nodo `describe` entre `company_check` y `mark_applied`: pide al índice de Exa (`/contents`, mismo `EXA_API_KEY` que Bumeran) el texto de las vacantes nuevas de LinkedIn sin descripción y corta el pie de la página. No lee LinkedIn directamente ni rodea el bloqueo.
- Las que el índice no tiene quedan vacías y van a la lista de triage del Digest (`title_only`), en vez de puntuarse por el título. La estadística `linkedin_no_description` las cuenta.
