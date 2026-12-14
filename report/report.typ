// Final Project Report — Monster Tamers (MESA Group)
// Structure aligned with docs_blob/Towards_the_Deadline_2026-27.pdf (English, deliver PDF in docs/).

#set document(
  title: "Monster Tamers — Final Project Report",
  author: ("Enrico Fiasco", "Mario Stabile", "Simone Infantino", "Antonio Tamborrino"),
)

#set page(
  paper: "a4",
  margin: (x: 2.2cm, y: 2.2cm),
  numbering: "1 / 1",
  header: context {
    if counter(page).get().first() > 1 [
      #set text(size: 8.5pt, fill: luma(110))
      Monster Tamers — MESA Group
      #h(1fr)
      ASE 2026/27
      #line(length: 100%, stroke: 0.4pt + luma(200))
    ]
  },
)

#set text(
  font: "New Computer Modern",
  lang: "en",
  size: 10.5pt,
)

#set par(justify: true, leading: 0.65em)
#set heading(numbering: "1.1")

#show heading: it => block(above: 1.3em, below: 0.6em)[#it]
#show table: set text(size: 9.5pt)
#set table(
  stroke: 0.5pt + luma(180),
  inset: 6pt,
)

// Helper callout for sections still to be filled in.
#let todo(body) = block(
  fill: luma(246),
  stroke: (left: 2.5pt + rgb("#1f4e79")),
  inset: 8pt,
  width: 100%,
  [*TODO:* #body],
)

// ============================================================================
// Title Block
// ============================================================================
#align(center)[
  #text(size: 9.5pt, fill: luma(90))[
    University of Pisa — Department of Computer Science \
    Advanced Software Engineering (Lab) — Academic Year 2026/27
  ]
  #v(0.8em)
  #text(size: 21pt, weight: "bold")[Monster Tamers] \
  #v(0.2em)
  #text(size: 12pt, fill: luma(70))[Final Project Report — MESA Group]
  #v(0.8em)
  #line(length: 100%, stroke: 0.6pt + luma(180))
]

#v(0.4em)
#grid(
  columns: (1fr, 1fr),
  gutter: 12pt,
  [
    *Authors:* \
    Enrico Fiasco (`634330`) \
    Mario Stabile (`715424`) \
    Simone Infantino (`723462`) \
    Antonio Tamborrino (`564647`)
  ],
  [
    *Instructor:* Antonio Brogi, Alessandro Bocci \
    *Group:* MESA \
    *Repository:* `Group-MESA/Mesa-Dictator` \
    *Github:* \ `https://github.com/Group-MESA/Mesa-Dictator`
  ],
)

#v(0.6em)
#block(
  fill: luma(250),
  stroke: 0.5pt + luma(210),
  inset: 9pt,
  width: 100%,
)[
  *Abstract:* #todo[Write a concise 4--6 line summary of the implemented system, architecture, security model, and verification results.]
]

#v(0.4em)
#outline(indent: auto, depth: 2)
#pagebreak()

// ============================================================================
// 1. Group and Members (max 1 page)
// ============================================================================
= Group and Members

#table(
  columns: (auto, auto, 1fr),
  table.header([*Member*], [*Primary Role*], [*Owned Components*]),
  [Enrico Fiasco], [Game Logic & Frontend], [`cards_team`, `duels`, `frontend`, coordination & docs],
  [Simone Infantino], [Identity & Auth], [`registration`, `login` (Bloom filter, Argon2id, RS256 JWT)],
  [Antonio Tamborrino], [Edge & Integration], [`gateway`, integration tests, Locust benchmarks],
  [Mario Stabile], [Infra, Security & Logging], [`logger`, `secrets/`, `compose.yaml`, CI & security scans],
)

// ============================================================================
// 2. Monsters Overview (1-2 pages)
// ============================================================================
= Monsters Overview

#todo[
  Summarize the Monster Tamers domain: 20 collectible cards (10 DX / 10 SX across Levels 1--3) plus the unobtainable Boss `gabibbo`, card stats (`HP`, `ATK`, `DEF`, `Charisma`), Level 3 passives, and how players collect cards.
]

// ============================================================================
// 3. Architecture (1-3 pages)
// ============================================================================
= Architecture

#todo[
  Insert a readable architecture diagram (frontend, gateway, internal services, dedicated datastores, pull-based logger, omitted repeated auth arrows explained in caption).
]

// #figure(
//   image("img/architecture.png", width: 95%),
//   caption: [System architecture and service boundaries.],
// )

== Microservices Summary

#table(
  columns: (auto, auto, auto, 1fr),
  table.header([*Service*], [*Port*], [*Datastore*], [*Responsibility & Key APIs*]),
  [`gateway`], [`8443`], [Stateless], [Public HTTPS ingress, rate limit, JWT/revocation check, routing],
  [`registration`], [`8001`], [SQLite + Redis], [User creation, Argon2id + wrapped DEK, Bloom filter],
  [`login`], [`8002`], [Redis], [OAuth2 `/token`, RS256 issuance, `jti` revocation, `/jwks`],
  [`cards_team`], [`8003`], [SQLite + Avatars], [Catalog, starter init, collection, 5-card team validation],
  [`duels`], [`8004`], [Redis AOF + SQLite], [Linear stages `stage_1..8`, FSM turns, crash recovery],
  [`logger`], [`8005`], [MongoDB (`mesa_logs`)], [Pull scheduler (`GET /internal/logs`), log sanitization, `GET /logs`],
  [`frontend`], [`4173`], [None (standalone)], [SvelteKit 5 UI outside Compose network targeting `:8443`],
)

== Design Rationale, Data Ownership & Anti-Smells

#todo[
  Explain responsibility/data split, why connected services communicate, server-side reward/history updates, security boundaries, and how the acyclic DAG avoids architectural smells.
]

// ============================================================================
// 4. User Stories (1-2 pages)
// ============================================================================
= User Stories

#todo[
  Distinguish mandatory Red/Yellow stories from optional Green bonus stories (and declared `Not Supported`: `US-07`, `US-13`, `US-26`, `US-27`). Reference `docs/backlog` and trace key stories to Bruno tests.
]

#table(
  columns: (auto, auto, 1fr, auto, auto),
  table.header([*ID*], [*Priority*], [*Endpoint(s)*], [*Service(s)*], [*Bruno Ref*]),
  [`US-01`], [Red], [`POST /api/v1/auth/register`], [`gateway`, `registration`], [`08`, `09`],
  [`US-14`], [Red], [`PUT /api/v1/team`], [`gateway`, `cards_team`], [`19`],
  [`US-25`], [Yellow], [`GET /api/v1/duels/active`], [`gateway`, `duels`], [`23`],
)

// ============================================================================
// 5. Game Rules (1-2 pages)
// ============================================================================
= Game Rules

#todo[
  Describe player objective, card attributes (`HP`, `ATK`, `DEF`, `Charisma`, passives), 5-card valid team rules (3 active + 2 reserve), homogeneous `DX`/`SX` faction bonus (`+5% ATK` / `+5% DEF`), linear progression (`stage_1..stage_8` Boss Gabibbo), rewards, and `100%` guaranteed `ESCAPE`.
]

// ============================================================================
// 6. Game Flow (1-2 pages)
// ============================================================================
= Game Flow

#todo[
  Show the ordered API sequence for an authenticated player (`Prepare -> Encounter -> Result -> Progress`), state/reward persistence across services, and at least one failure/invalid-input case (e.g., locked encounter `403`).
]

// ============================================================================
// 7. Testing (1-2 pages)
// ============================================================================
= Testing

== Component & Integration Suites

#todo[
  List internal microservices tested in isolation (`2xx` + `4xx`, stubs/mocks used), Gateway integration tests (`tests/integration/`), boundary/acceptance assertions beyond HTTP status, and reproducibility pointers (`README.md`, `tests/`).
]

== Performance (Locust)

#todo[
  Describe the `MonsterTamersPlayer` workload targeting `https://localhost:8443`, selected endpoints and rationale, and summarize key metrics (throughput, `p50`/`p95`/`p99`, error rate, Argon2id vs gameplay latency).
]

// ============================================================================
// 8. Security -- Data (1-2 pages)
// ============================================================================
= Security -- Data

#todo[
  Detail one non-auth input validation/sanitization flow (e.g., `logger` recursive sanitization or avatar magic-bytes/size validation), sensitive data encrypted at rest per datastore (wrapped DEK, HKDF + AES-256-GCM), and secret distribution without committing keys.
]

// ============================================================================
// 9. Security -- Authentication and Authorization (1-2 pages)
// ============================================================================
= Security -- Authentication and Authorization

#todo[
  Explain OAuth2 Password Grant + distributed RS256 validation (`jwt_private.pem` in `login`, `jwt_public.pem` + `jti` Redis revocation in `gateway`, `X-Internal-Service-Token` on `/internal/*`), exact JWT claims format, and `claims["sub"]` ownership isolation.
]

// ============================================================================
// 10. Security -- Analyses (~1 page)
// ============================================================================
= Security -- Analyses

#todo[
  Summarize `bandit`, `pip-audit`, `trivy fs` / `trivy image`, `ruff`, and GitHub Actions CI checks. Highlight key findings fixed (e.g., Debian OS package upgrades in Dockerfiles, `WARNING.md` telemetry fix) and insert summary screenshots.
]

// ============================================================================
// 11. Security -- Threat Model (1-2 pages)
// ============================================================================
= Security -- Threat Model

#todo[
  Identify main assets, attack surface, and trust boundaries, followed by a concise diagram + STRIDE table (Threat, Category, Target, Mitigation).
]

// ============================================================================
// 12. Use of Generative AI (~1 page)
// ============================================================================
= Use of Generative AI

#todo[
  Report AI tools used, target activities (implementation, tests, docs, CI), observed benefits/limitations, verification steps, and usage of `GEMINI.md` / `GUIDELINE.md`.
]

// ============================================================================
// 13. Additional Features (as needed)
// ============================================================================
= Additional Features

#todo[
  Document optional Green stories (`US-04`, `US-08`, `US-21`, `US-22`) and extra engineering features (centralized pull-based `logger`, `scripts/inspect_dbs.sh`, `scripts/run_tests.sh`, `Makefile` automation).
]
