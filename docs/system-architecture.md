# System architecture: subsystems and how they relate

A map of the repository as it is on `develop` (2026-10-16): the workspaces under `apps/` and `packages/`, the subsystems built
on them (model library, render pipeline, parts library, affiliate offers, browser preview, physics, catio concept pages), and
the real dependencies between them. Each relationship below was checked against imports, HTTP calls, shared storage or
deployment manifests, not taken from older docs.

This file adds to the existing docs and does not replace them. Deployment details stay in
[container-architecture.md](container-architecture.md) and [kubernetes-tech-plan.md](kubernetes-tech-plan.md), the API in
[interfaces.md](interfaces.md), offers in [affiliate-offers.md](affiliate-offers.md), and physics in
[physics-plan.md](physics-plan.md).

## Goals and non-goals

This pass only maps what exists. It refactors nothing, removes no duplication and adds no abstractions. The
[findings](#known-gaps-stale-docs-and-likely-duplication) at the end are recorded for later work.

**Rule for the architecture work that follows:** the aim is to **actually reduce duplicated code**, not to add abstraction
layers. A new indirection that only hides duplication (a wrapper, an adapter or a "shared" module that the duplicate copies
still sit behind), or a layer that removes no code, does not count as progress. Measure a change by the duplicate
implementations, registrations and data copies it deletes.

## Workspaces at a glance

| Workspace | Kind | Responsibility | Depends on (imports) |
| --- | --- | --- | --- |
| `packages/contracts` | Library (pure TS, no I/O) | Holds everything as data and pure functions: TypeBox API schemas, the **model registry** (`models.ts`, `ModelDefinition`), assembly and BOM helpers, the **parts library** (`parts/`), curated **offers** and the **matcher**, **concept pages** (`concepts.ts`), and **physics mechanism specs** (`physics.ts`, `*Physics.ts`, `physicsPieces.ts`). | none (only `typebox`) |
| `packages/server` | Library (Node) | Storage and render support for the API, worker and tools: `PostgresStorage` with Garage S3 `ObjectStorage` (the only backend), `runtimeStorage()` to build it from the environment, the queue (enqueue, claim, lease, fencing, cleanup), STL inspection and repair (`mesh.ts`), the renderer fingerprint and limits (`config.ts`), and Awin feed ingest (`awin.ts`). | contracts |
| `packages/client` | Library (browser) | A typed `openapi-fetch` client over the generated `schema.d.ts`. | none (generated from the API) |
| `packages/physics` | Library (Node and browser) | MuJoCo WebAssembly physics: scene compiler (spec to MJCF), simulation, scenario runner, interactive session, V-HACD decomposition. | contracts (types and materials only) |
| `packages/part-geometry` | Library (Node and browser, Three.js) | `partGeometry(part)`: the one drawing of a procedural parts-library part, from its dimensions. The parts library, the editor's reference objects and the assembly check use it. | contracts |
| `apps/api` | Process (Fastify) | The public HTTP API: render jobs and artifacts, model reference STLs, market and offers. Also serves OpenAPI. The catalogue and parts library are bundled into the web app; single parts and board layouts are also served read-only (`/api/v1/parts/{id}`, `/layout`) for KiPrint. | contracts, server |
| `apps/worker` | Process (no HTTP) | Claims render jobs, runs **OpenSCAD** in a subprocess, validates the meshes, and publishes STL or ZIP artifacts. | contracts, server |
| `packages/catio` | Library (Node and browser, no Three.js) | The catio's pure domain: the planner's project document, commands, history and `evaluateProject`, and the layouts, parts lists, steps and checks of the enclosure, window insert, tunnel and couplings. Nothing in it reads storage or draws. | contracts |
| `apps/web` | Browser SPA (React, Vite, Three.js) | Model library and editor, viewer with assembly and physics modes, parts library pages, buy list, and the catio planner and sub-assembly pages. | catio, client, contracts, physics, part-geometry |
| `tools/` | CLI scripts (`tsx`) | Release, migration and cleanup (`maintenance.ts`), Awin ingest (`offers.ts`), OpenAPI and client generation, renderer, storage and restart tests, geometry sweep, assembly and physics checks, slicer checks, STL-to-SCAD, preview tracking. | contracts, server, physics, part-geometry, `apps/api` (OpenAPI generation; the renderer and storage tests serve their renders through it) |
| `models/` | Data (SCAD, reference STLs, fonts) | One directory per catalogue model. A model is its SCAD generator(s) plus a `ModelDefinition` in contracts. | (read by the worker and tools) |
| `parts/` | Data (SCAD and STL) | The SCAD source and STL of each part with an STL preview (an everyday object). Other parts are drawn by `packages/part-geometry`. | (read by tools; STLs bundled into web) |
| `charts/canfactory` | Helm chart | Kubernetes workloads: web, api and worker Deployments; release Job; maintenance and offers CronJobs. | (deploys the images) |

### Workspace dependency graph

Solid arrows are TypeScript imports. Dashed arrows are runtime channels (HTTP, SQL/S3, subprocess, file reads, Web Worker
messages, code generation).

```mermaid
flowchart LR
    subgraph pkgs["packages/"]
        contracts["@canfactory/contracts<br/>schemas · model registry · parts · offers · concepts · physics specs"]
        server["@canfactory/server<br/>storage · queue · mesh · Awin ingest"]
        client["@canfactory/client<br/>openapi-fetch + generated schema.d.ts"]
        physics["@canfactory/physics<br/>MuJoCo WASM · V-HACD"]
        partgeom["@canfactory/part-geometry<br/>library parts from dimensions"]
    end
    subgraph apps["apps/"]
        web["apps/web<br/>React SPA + Three.js"]
        api["apps/api<br/>Fastify"]
        worker["apps/worker<br/>render loop"]
    end
    subgraph tl["tools/"]
        maint["maintenance.ts<br/>migrate · seed · cleanup"]
        offerstool["offers.ts ingest-awin"]
        gen["generate-openapi.ts"]
        checks["check-assembly · check-physics<br/>test-renderer · sweep-geometry · slicer"]
    end
    scad[("models/*.scad · parts/*.scad<br/>models/fonts")]
    openscad{{"OpenSCAD binary<br/>(pinned image)"}}
    stores[("PostgreSQL + Garage S3")]

    server --> contracts
    physics --> contracts
    api --> contracts
    api --> server
    worker --> contracts
    worker --> server
    web --> contracts
    web --> client
    web --> physics
    web --> partgeom
    partgeom --> contracts
    maint --> server
    offerstool --> server
    gen --> api
    checks --> contracts
    checks --> server
    checks --> physics
    checks --> partgeom

    gen -.->|"writes docs/openapi.json + schema.d.ts"| client
    web -.->|"HTTP /api/v1/*"| api
    api -.->|"SQL + objects"| stores
    worker -.->|"SQL claim/lease + upload"| stores
    maint -.-> stores
    offerstool -.->|"awin_feeds / awin_offers"| stores
    worker -.->|"execFile"| openscad
    openscad -.->|"reads"| scad
    checks -.->|"native / docker / wasm"| openscad
```

Every workspace depends on `@canfactory/contracts`, and contracts depends on nothing. The API and the worker never call each
other. They share only the database and the object store. `packages/physics` never reaches the render pipeline or OpenSCAD.
The web app reaches the backend only over HTTP through `@canfactory/client`. It also bundles contracts directly, so the
browser carries its own copy of the whole model registry, parts library, offers and concept data (see
[findings](#known-gaps-stale-docs-and-likely-duplication)).

## Subsystem map

```mermaid
flowchart TB
    subgraph C["packages/contracts: data and pure logic (bundled into web, api, worker, tools)"]
        registry["Model registry<br/>models.ts: 18 ModelDefinitions<br/>schemas · controls · scadMapping · partDefines<br/>assembly · physics()"]
        reqUnion["RenderRequestSchema union<br/>index.ts: derived from registeredModels"]
        partsLib["Parts library<br/>parts/: 25 families · sources · ids.lock"]
        offersData["Curated offers + accounts<br/>offers.ts · affiliateAccounts.ts"]
        matcher["Matcher<br/>matcher.ts: matchOffers · markets"]
        bom["BOM<br/>bom.ts: modelBom · BomLine"]
        concepts["Concept pages<br/>concepts.ts: catio hardware · ConceptPage · modelUsage"]
        phySpec["Mechanism specs<br/>physics.ts · *Physics.ts · physicsPieces.ts · spurGear.ts"]
        helpers["Model-specific geometry helpers<br/>toggleLatchMechanism · pressurePad · windowCatGuard ·<br/>printedCornerBracket · qrMagnetTag · …"]
    end

    subgraph R["Render pipeline (server side)"]
        apiRenders["api: POST /renders · GET /renders/{id}[/stl|/zip]"]
        queue[("Job queue + catalogue<br/>PostgreSQL")]
        workerR["worker: renderJob → OpenSCAD → inspectStl → publish"]
        artifacts[("Artifacts<br/>Garage S3")]
        scadFiles[("models/*/ SCAD")]
    end

    subgraph O["Affiliate offers"]
        apiOffers["api: GET /market · GET /offers"]
        awinDb[("awin_feeds · awin_offers")]
        cron[["offers CronJob<br/>tools/offers.ts → server/awin.ts"]]
        awinNet(("Awin feed API"))
    end

    subgraph W["apps/web (browser)"]
        editor["Model library + editor<br/>App.tsx · useRender.ts"]
        viewer["Viewer.tsx (Three.js)<br/>STL/ZIP + assembly slider + reference objects"]
        partGeo["@canfactory/part-geometry<br/>parts drawn from dimensions"]
        partsUi["Parts library pages<br/>PartsLibrary · PartsViewer"]
        shop["Shopping: shopping.ts · Shopping.tsx<br/>Where to buy · Hardware · buy list"]
        catio["Catio planner + sub-assembly pages<br/>Catio*.tsx · catio*.ts (26 modules, ~5.4k lines)<br/>domain: @canfactory/catio (22 modules, ~6.3k lines)"]
        pworker["physicsWorker.ts (Web Worker)"]
    end

    subgraph P["packages/physics"]
        engine["build · mjcf · simulation · scenario · interactive · decompose"]
    end

    registry --> reqUnion
    registry -->|"partDefines, linked references"| partsLib
    registry --> phySpec
    registry --> helpers
    concepts --> partsLib
    concepts --> helpers
    matcher --> offersData
    offersData -->|"covers partId"| partsLib
    bom --> matcher

    editor -->|"HTTP"| apiRenders
    apiRenders --> queue
    queue --> workerR
    workerR --> scadFiles
    workerR --> artifacts
    apiRenders -->|"stream bytes"| artifacts
    registry -.->|"seed: source fingerprints + reference objects"| queue
    registry -.->|"findModel, validateParameters, scadDefines"| workerR

    editor --> viewer
    viewer --> partGeo
    viewer -->|"Simulate"| pworker
    pworker --> engine
    engine -->|"PhysicsSpec types, materials"| phySpec
    editor -->|"definition.physics(params), resolveAssembly"| registry

    partsUi -->|"bundled: partFamilies, partUsage"| partsLib
    partsUi --> partGeo

    shop -->|"HTTP"| apiOffers
    apiOffers --> matcher
    apiOffers --> awinDb
    cron --> awinNet
    cron --> awinDb
    editor -->|"modelBom"| bom
    catio -->|"BomLine → bomRequirements"| bom
    catio --> shop

    catio -->|"part dimensions, hardware ids,<br/>toggleLatchMechanism, model helpers"| concepts
    catio -->|"HTTP: toggle latch rendered once at its defaults"| apiRenders
```

### Model library and the render pipeline

- **Registration.** A model is a directory under `models/<id>/` (SCAD generator or generators, a reference STL where one is
  small and permanent, `LICENSE` and attribution) plus a `ModelDefinition` in `packages/contracts/src/models.ts`. The
  definition holds the TypeBox parameter schema, editor controls, defaults, `scadMapping` (parameter to `-D` name),
  `partDefines` (dimensions of chosen library parts passed to SCAD), and, for assemblies, `parts[]`, `assembly` or
  `assemblyForParameters`, `linkedReferences` and optionally `physics()`. Each model is registered **once**, in the
  `registeredModels` tuple (`models.ts`); `models` and the branches of `RenderRequestSchema` (`index.ts`) derive from it. After that,
  `npm run contracts:generate` regenerates `docs/openapi.json` and `packages/client/src/schema.d.ts` from the live Fastify
  routes (`tools/generate-openapi.ts` imports `apps/api/src/app.ts`). See [adding-models.md](adding-models.md).
- **Catalogue.** `PostgresStorage.seed()` writes one catalogue row per registered model: its `sourceFingerprint` (hash of
  every SCAD/asset path), which `enqueue` and `claim` check, and the reference object behind
  `GET /api/v1/models/{id}/reference.stl`. It runs in the release Job (`tools/maintenance.ts release`), which Compose runs
  too. The browser does not read these rows: it bundles the model definitions from contracts.
- **Submit.** The browser (`useRender.ts`) debounces, validates locally with the same `RenderRequestSchema`, and
  `POST /api/v1/renders`. The API checks again with `findModel` and `validateParameters`, then `enqueue`s with a cache key
  built from the parameters and the model, source and renderer fingerprints. An identical unexpired job is reused.
- **Render.** `apps/worker` polls `claim()`, re-checks the model, version, fingerprint and parameters, and runs
  `openscad --backend Manifold --export-format binstl` with `-D` defines from `scadDefines()`. An assembly renders once per
  active part (identical calls are de-duplicated) and is zipped with `fflate`. Every STL goes through
  `repairFloat32Slivers`, gets an attribution stamp and passes `inspectStl` (`packages/server/src/mesh.ts`). It is then
  published with a fenced `complete()`: an immutable S3 object, then a DB commit.
- **Deliver.** The browser polls `GET /renders/{id}` and then fetches `/stl` or `/zip`. The same bytes serve preview and
  download. The sequence diagrams in [container-architecture.md](container-architecture.md#render-request-and-stl-delivery)
  remain accurate.

### Browser preview ("live renderer")

The only geometry *renderer* is OpenSCAD in the worker. The browser *previews*:

- `Viewer.tsx` loads the rendered STL or ZIP with Three.js, places parts by the model's `Assembly` poses (assembly slider and
  motion frames come from `assembly.ts` in contracts), and adds **reference objects** (`referenceObjects.ts`). These are
  parts-library hardware drawn in Three.js from their dimensions by `@canfactory/part-geometry`, or a part's STL from `parts/`,
  bundled through `import.meta.glob`.
- Model-specific **SVG/React illustrations** (`*Illustration.tsx`) draw side views and mechanisms from geometry helpers in
  contracts (for example `toggleLatchMechanism`), not from rendered STLs.
- The same `@canfactory/part-geometry` drives the parts library's 3D preview (`PartsViewer.tsx`) and the reference objects
  that `npm run check:assembly` and `check:physics` collide.

### Parts library

- **Data:** `packages/contracts/src/parts/` has one file per family (25 families), a `schema.ts` for the shape of `Part`,
  `PartFamily` and `Dimension`, cited `sources.ts`, and `ids.lock` to keep part ids permanent. A part with an STL preview
  (an everyday object) has its SCAD and STL in `parts/<family>/`; every other part is drawn by `@canfactory/part-geometry`.
- **Bundled** into the web app from contracts (`partFamilies`, `partsOfFamily`, `findPartSource`); no storage holds it.
  The API serves single parts and board layouts from the same bundle, read-only, for KiPrint (`GET /api/v1/parts/{id}`,
  `/layout`; [interfaces.md](interfaces.md#parts-library)). Its "used by" lists come from `partUsage()`, which merges the model registry (part-linked controls and reference
  objects) with `concepts.ts` (catio pages).
- **Consumed by** the models (`partDefines` sizes SCAD from part dimensions, part-linked controls offer only parts that
  fit), by the editor's reference objects, by the physics specs (library hardware becomes exact primitives), by the catio
  pages (dimensions and hardware ids), by `tools/assembly-meshes.ts` (checks hardware as `@canfactory/part-geometry` draws it), and by the
  offers matcher (offers `cover` part ids).
- **UI:** `PartsLibrary.tsx` and `PartsViewer.tsx` at `#/parts[/family[/part]]` (hash routes in `route.ts`) show the
  "Where to buy" block from the offers subsystem.

### Affiliate links and offers

Details in [affiliate-offers.md](affiliate-offers.md). Relationships:

- **Static half (contracts):** the curated `offers.ts` (Amazon ASINs and Awin products per market, `covers` part ids),
  `affiliateAccounts.ts` (a `null` account turns a network off), `matcher.ts` (`matchOffers`, markets, URL builders), and
  `bom.ts` (`modelBom` from a model's assembly references, `bomRequirements` from catio `BomLine`s).
- **Dynamic half (server):** the `offers` CronJob (`tools/offers.ts ingest-awin` → `packages/server/src/awin.ts`) downloads
  changed Awin feeds and stores only the curated products in `awin_feeds` and `awin_offers`
  (`packages/server/migrations/0002_awin_offers.sql`).
- **API:** `GET /api/v1/market` (from `CF-IPCountry`) and `GET /api/v1/offers` (the matcher plus the stored Awin rows).
- **Web:** `shopping.ts` (market, offers cache and buy list in `localStorage`) and `Shopping.tsx`. The editor's "Hardware
  for this build", the parts pages' "Where to buy", the catio pages' Buy column and `#/buy-list` all use them.
- Current state: no Awin programme has accepted yet, so every curated offer is an Amazon listing and the ingest stores
  nothing useful.

### Physics engine

Status from [physics-plan.md](physics-plan.md): **implemented** (spikes 1–5 done, plus permanent magnets).

- **Spec in contracts:** `PhysicsSpec` with bodies, joints, springs, collision source, magnets and CI scenarios, plus cited
  `PHYSICS_MATERIALS`. Mechanisms sit next to their models: `springBallDetentPhysics` (models.ts), `toggleLatchPhysics`
  (toggleLatchMechanism.ts), `cigaretteCasePhysics`, `magneticCatToyPhysics`, and the `spurGear` fixture. Four catalogue
  models have `physics()`. Exact convex pieces for mechanism surfaces come from `physicsPieces.ts`, computed from the same
  numbers as the SCAD files.
- **`packages/physics`:** depends on contracts only for types and materials. Inputs are the spec, poses and mesh bytes.
  Outputs are poses, contacts and forces.
- **Interactive:** the editor's Simulate mode (`Viewer.tsx`) starts `apps/web/src/physicsWorker.ts`, a Web Worker running
  `InteractiveSession`. It receives the meshes the viewer already loaded from the render API, decomposes them with V-HACD
  and caches the result in IndexedDB.
- **CI:** `tools/physics/check-physics.ts` renders parts with OpenSCAD through `tools/assembly-meshes.ts`, then runs the
  scenarios in Node (`integration.yml` → `npm run check:physics`).
- No Kubernetes service. Physics never runs on the server.

### Catio planner and sub-assembly pages

The catio is a **concept**, not a catalogue model: no SCAD of its own and no physics. Its one render job is the
toggle-latch model at its defaults, rendered once and cached (`catioPrintedLatchScene.ts`, through `completedRender` in
`useRender.ts`), so the printed latch shows the model's own STLs.

Routes:

- `#/concepts/catio` is a short overview (`CatioOverview.tsx`) that links to the planner and to each sub-assembly.
- `#/concepts/catio/planner` is the catio planner (`CatioPlannerRoute.tsx`, `CatioPlanner.tsx`), where the whole catio is
  designed.
- `#/concepts/catio/<window-insert|insert-tunnel-coupling|tunnel|tunnel-tunnel-coupling>` are the sub-assembly pages
  (`CatioSubassemblyPage.tsx`).

The planner replaced the concept page's Direct and Modular modes in #116. No second scene or settings model is left.

- **The domain is `@canfactory/catio`** (`packages/catio`). It holds the designs (`catioTunnel.ts`,
  `catioWindowInsert.ts`, `catioCoupling.ts`, `catioDoor.ts`, `catioPort.ts`, `catioEnclosure.ts`, …) and the planner's
  project:
  - the versioned document `catioProject.ts`, read through `catioProjectMigrate.ts`;
  - its commands `catioProjectCommands.ts` and their undo history `catioProjectHistory.ts`;
  - `evaluateProject` in `catioProjectEvaluate.ts`, which derives layouts, checks and the parts list from the document.

  Every function takes its inputs explicitly. None reads storage or draws.
- **Geometry is drawn in the browser.** The web app's Three.js scenes (`catioPlannerScene.ts` and the sub-assemblies'
  `*Scene.ts`) draw timber, mesh and hardware with `three` directly. They use part dimensions (`findPart`, `dimensionOf`),
  hardware ids and helpers from `concepts.ts`, and geometry helpers of real catalogue models (`toggleLatchMechanism`,
  `pressurePad`, `printedCornerBracket`, `printedScreenHook`). The planner and the sub-assembly pages draw the cat ports and
  enclosures with the same builders (`catioEnclosureScene.ts`, `catioDoorScene.ts`).
- **Relation to models:** `concepts.ts` lists, per sub-assembly, the catalogue models it uses (`models: ConceptModelLink[]`)
  and the library parts (`parts`). `modelUsage()` lets a model's editor link back to the catio pages, and `partUsage()` lists
  catio pages under "used by" in the parts library.
- **Relation to offers:** every sub-assembly page builds `BomLine`s, turns them into requirements with `bomRequirements`,
  and shows the Buy column and "add to buy list" through `shopping.ts`.
- **Relation to physics:** none. Neither `docs/physics-plan.md` nor `packages/physics` mentions the catio, and no catio
  module imports physics.
- **State:**
  - The planner's project is in `localStorage` (`canfactory.catio.planner.v1`, `catioPlannerSaved.ts`), with JSON import
    and export.
  - The sub-assembly pages take the window's sizes and the cat ports' settings from that project (`plannerCatPorts` in
    `catioSaved.ts`).
  - Until #117 the pages keep their own settings per page, shared between pages by `catioSubassembly.ts` (`saveShared`,
    `dependentsOf`) and checked against each other (`CatioCrossPage.tsx`).
  - The old concept page's `canfactory.catio.v1` is read only by the planner's one-time **Import my existing catio**
    (`catioLegacyImport.ts`), when the owner asks for it. It is never written.

### Calibration

Status: the document only (#182). The page and the tools follow in #183–#194; see the epic #181 and
[calibration.md](calibration.md).

Calibration is **contracts plus web plus tools**. It has **no API and no worker part**: CanFactory never receives, stores or
processes the photos.

- **Contracts:** `packages/contracts/src/calibration/` holds `CalibrationSession` (TypeBox), `CALIBRATION_LIMITS` and
  `validateCalibrationSession`. `npm run contracts:generate` exports it to `docs/schemas/calibration-session.schema.json` for
  the Python tools.
- **Web:** the `#/calibration` page (#183–#185) explains the method, prints markers and keeps the marker inventory in
  `localStorage`. It exports the inventory as a `canfactory.marker-inventory` document.
- **Tools:** `tools/calibration` (#186–#192, Python, the `cfcal` CLI in a local `uv` venv) and the agent skills run locally.
  They read the inventory and the photos, and write the session document, the report and the STL. Reconstructions then enter
  the parts and models workflow (#193). `cfcal synth` generates synthetic scenes with known ground truth to test them against,
  and the **Calibration tools** workflow runs their pytest suite on synthetic data only.

## Where data lives

| Data | Source of truth | Copies and consumers |
| --- | --- | --- |
| Model definitions, parts, offers, concepts, physics specs | `packages/contracts` source (git) | Bundled into the web JS, API, worker and tools. The DB catalogue holds only each model's source fingerprint and reference object. |
| SCAD generators, fonts, reference STLs | `models/`, `parts/` (git) | Packaged into the API and worker images. Reference STLs are seeded to the Garage catalogue bucket. Part STLs are bundled into web. |
| Render jobs, leases, worker heartbeats | PostgreSQL (Kubernetes, Compose, CI and local) | api and worker only |
| Generated STLs and ZIPs (1 h TTL) | Garage `generated` bucket | Streamed by the API |
| Awin feed rows | `awin_feeds` and `awin_offers` tables | Written by the offers CronJob, read by `/offers` |
| Buy list, editor settings, catio planner project, catio sub-assembly settings | Browser `localStorage` | Browser only; the planner's project also as an exported JSON file |
| Physics decompositions | Browser IndexedDB, `node_modules/.cache` in CI | Speed-up only |

## Deployment topology

The deployment diagram is in [container-architecture.md](container-architecture.md#live-kubernetes-deployment--production-and-preview):
the RKE2 workloads (web, api, worker, the release Job, and the maintenance and offers CronJobs), the production and preview
hostnames, the offers CronJob's Awin egress, and the Vercel preview path. Local Compose is drawn in the same file.

- Images (`Dockerfile`): `api` (Node; the release, maintenance and offers jobs also use the api image), `worker` (the pinned
  `openscad/openscad` image with Node copied in), and `web` (nginx plus `apps/web/dist`).
- CI: `quality.yml` (typecheck, lint, contract drift, unit tests, build), `integration.yml` (Compose stack with PostgreSQL and Garage,
  Playwright, renderer, `check:assembly`, sweep sample, slicer, `check:physics`), `kubernetes.yml` (chart checks,
  `test:storage` against PostgreSQL and Garage, image and chart publication), and `geometry-sweep.yml` (nightly).
- Type and lint policy: `tsconfig.json` is `strict` with `noUncheckedIndexedAccess` and `exactOptionalPropertyTypes`, and
  `eslint.config.ts` uses `strictTypeChecked`, rejecting explicit `any`, non-null assertions and `@ts-ignore`/`@ts-nocheck`
  (`@ts-expect-error` only with a description). `npm run check` runs both, plus contract drift and unit tests.

## Known gaps, stale docs and likely duplication

Noted while mapping and **not fixed here**. Each fix is a PR based on `docs/system-architecture-overview` (issues #89–#96). Candidates for the follow-up phase, judged by the
[goal above](#goals-and-non-goals): delete duplicates, don't wrap them.

### Stale or incomplete docs

1. ~~**`docs/architecture.md` is stale.**~~ **Resolved in #89: deleted.** Its stale Compose/SQLite statements are dropped.
   What was still true is recorded in its owner: the editor's debounce and polling, cache keys, leases and retry in
   `interfaces.md` (which already held them; the 16-job queue limit is added there), and the strict TypeScript and lint
   policy under [Deployment topology](#deployment-topology). Links to it (README) now point at this file.
2. ~~**`container-architecture.md` leaves out the `offers` CronJob.**~~ **Resolved in #89.** Its Kubernetes diagram now
   shows the offers CronJob and its Awin egress, both hostnames, and the Vercel preview path, which calls the production API.
   The supplementary diagram that stood in for it here is deleted, so one deployment diagram is left.
3. `README.md` and `interfaces.md` have no map of the subsystems. Before this file, no doc related physics, offers, parts and
   concepts to each other.

### Likely duplication to investigate

1. ~~**Two storage backends with their own queue logic.**~~ **Resolved in #90: PostgreSQL only.** `Store` (SQLite), its
   Drizzle `schema.ts` and SQL, `ArtifactStore`, `LocalStorage`, `asyncStorage()`, the `STORAGE_BACKEND` switch and the
   API's in-process maintenance loop are deleted. `PostgresStorage` with Garage S3 is the only backend, and its SQL moved to
   `packages/server/migrations/`. Compose runs PostgreSQL, Garage and the release and maintenance jobs like the chart,
   and the unit tests run against a real PostgreSQL and Garage (`tools/unit-storage.ts`).
2. ~~**Models registered twice by hand.**~~ **Resolved in #91: one registration.** The 17 hand-written
   `RenderRequestSchema` branches in `index.ts` are deleted. `RenderRequestSchema` maps over the `registeredModels` const
   tuple in `models.ts` (which `models` is), and a mapped tuple type keeps the per-model `Static<>` union.
3. ~~**Three geometries for library parts.**~~ **Resolved in #92: one drawing per family.** The twelve generic
   `parts/<family>/*.scad` files and `GENERIC_MODELS` are deleted. `partGeometry.ts` moved to `packages/part-geometry`, and
   `tools/assembly-meshes.ts` checks reference objects as it draws them, so the editor and the collision check show the same
   screw. The physics primitives stay: they are authored per mechanism in its spec, not drawn from a family's dimensions
   (`docs/physics-plan.md`, “Library hardware”).
4. ~~**Model geometry rewritten outside SCAD.**~~ **Resolved in #93: the one redraw is deleted; the rest is not a redraw.**
   `toggleLatchMeshes.ts`, the catio's hand-extruded toggle latch, is deleted. The catio now shows the model's own STLs, from
   one cached render at the model's defaults (`catioPrintedLatchScene.ts`, through `completedRender` in `useRender.ts`).
   `toggleLatchMechanism.ts` stays: it is the only copy of the latch's kinematics, which the editor, physics, the card and the
   catio all need synchronously. The illustrations are card art drawn from the contracts layouts, and the catio draws the
   bracket, pad and hook as boxes and cylinders sized from those layouts. Two copies remain on purpose, each kept equal by a
   test. One is the latch's side profiles, copied from the frozen, verified STL reconstructions in `reference/`. The other is
   the generators' derived formulas, which contracts needs synchronously while each SCAD stays a standalone generator.
   Removing either is a convention decision (issue #93, phase 1 comment).
5. ~~**Several ways to run OpenSCAD.**~~ **Resolved in #94: one runner, one per-part loop.** `packages/server/src/openscad.ts`
   holds the only OpenSCAD invocation (`openScadArgs`, the worker's `runOpenScad`, the Docker and wasm runners) and the only
   runner choice (`selectRunner`, `OPENSCAD_RUNNER`). `renderJob` and `renderActiveParts`, the per-part define logic, moved
   from `apps/worker` to `packages/server/src/render.ts`. `tools/renderers.ts`, `tools/stl-to-scad/openscad.ts`, the Docker
   copy in `tools/test-storage.ts`, the per-part loop in `tools/assembly-meshes.ts` and the second `FONTS_DIR` are deleted. A
   snapshot test (`render-invocations.test.ts`) pins the worker's command lines, so `RENDERER_FINGERPRINT` still holds.
6. ~~**Mixed import styles.**~~ **Resolved in #94.** Tools import `@canfactory/contracts`, `@canfactory/physics` and
   `@canfactory/server`, not `../../packages/*/src` or `apps/worker`. Only the API's own tests, the OpenAPI generator and the
   renderer and storage tests (`tools/test-renderer.ts`, `tools/test-storage.ts`, which serve renders through the app) import
   `apps/api`; nothing imports `apps/worker`.
7. ~~**Catalogue data reaches the browser two ways.**~~ **Resolved in #95: bundled contracts only.** The web app reads models
   and parts from the bundled `@canfactory/contracts` (`ModelDefinition`, `partFamilies`, `partUsage`, …) and no longer fetches
   them. `GET /api/v1/models`, `/models/{id}`, `/part-families`, `/part-families/{id}` and `/parts/{id}`, their response
   schemas (`ModelSummary`, `ModelDetail`, `PartFamilySummary`, `PartFamilyDetail`, `PartDetail`), the seeded `detail`
   projection and `listModels` are deleted. The seed keeps what renders need: the source fingerprint that `enqueue` and
   `claim` check, and the reference object behind `/models/{id}/reference.stl` (migration `0003` stops filling `detail`).
8. ~~**Catio pages are a separate geometry stack.**~~ **Resolved in #93 for catalogue models.** The catio's only redraw of a
   catalogue model, the printed toggle latch, now comes from the model's render (see 4). The remaining hand-built geometry is
   the catio's own: timber, netting, doors, and schematic boxes for hardware. That geometry follows the sliders and feeds
   layout, BOM and clash checks, so a render round trip per change would not fit. Hardware ids in `concepts.ts`, BOMs in web
   and the `BomLine` re-export belong to finding 9 (#96).
9. ~~**Assembly or BOM spread.**~~ **Not duplication (#96, closed without a code change).** `modelBom` (a model's placed
   references, one each) and `bomRequirements` (a catio parts list's library lines) are one-line adapters over the same
   `countParts`. Their inputs differ: a model has no timber, cut mesh or "where it goes" text. The `*_HARDWARE` ids in
   `concepts.ts` are the single source that the web design modules import. `ConceptPage.parts` is the union over every
   setting, with the library's own "Used by" labels, and `partUsage` in contracts reads it. Deriving it would mean running the
   web-only BOMs over a hand-picked setting space. The catio tests ("links every library part it can use back to this page")
   keep it equal to the BOMs. The `BomLine` re-export in `catioSubassembly.ts` is a one-line import convenience, not a copy.

### Other gaps

- ~~CI tests the SQLite path (Compose) on every PR.~~ **Resolved by #90:** Compose in `integration.yml` and the unit tests
  run PostgreSQL and Garage, like the chart.
- The Awin ingest runs hourly in Kubernetes although no Awin programme has accepted.
- `apps/web/src/styles.css` (2.3k lines) and `App.tsx` (700 lines) each hold the editor, the library and routing together.
- "Live renderer" in the request has no single module. It is the browser preview described above, built from
  `Viewer.tsx`, `@canfactory/part-geometry`, `stage.ts` and the illustrations.
