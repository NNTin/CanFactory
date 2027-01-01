# CanFactory

A local workshop for customizable, printable models. Adjust a provided model,
inspect its actual STL in 3D, and download the same file for your slicer.

See the [container and communication diagrams](docs/container-architecture.md)
for the current Docker layout, render flow, and proposed Kubernetes scaling path.

The first model is a fruit fly trap with adjustable dimensions, an optional
ventilation pattern, and advanced wall, handle, and slot controls.

The [window catio concept](docs/concepts/catio/README.md) includes six illustrated
design sheets and a live enclosure preview at `#/concepts/catio`, with window
clearance, a grass-level mesh floor and six assembly stages. It works before the
SCAD model exists and does not require the render service.

The [AI rubber ducks](docs/ai-rubber-duck.md) turn the
[concept gallery](docs/concepts/ai-rubber-ducks/README.md) into eight selectable
Claude, Codex, Anthropic, and OpenAI designs. Print their colored pieces
separately, then assemble them with keyed push-fit joints.

The [window cat guard](docs/window-cat-guard.md) closes the gaps of a tilted window with
honeycomb side panels and a top strip, sized to the window's height and width. Panels longer
than the print bed split into dovetailed segments, and the preview animates the assembly.

The [magnetic QR code tag](docs/qr-magnet-tag.md) sticks to a fridge or whiteboard: a border
with magnets in its back (glued in, or embedded at a print pause), and a centre with a QR code of your text and an optional SVG logo,
printed in two colours with one filament change. The centre clicks, twists or snaps into the border.

The [printed corner bracket](docs/printed-corner-bracket.md) and the [printed screen hook](docs/printed-screen-hook.md)
are the window catio insert's printed hardware, and its defaults: a flat L-shaped plate across each collar corner, sized from
the collar's members, and insect-screen hooks generated for your window's frame lip and seal gap, so nothing is bent on site.
Both size their countersunk holes for a DIN 7997 wood screw from the parts library; the bought steel brackets and hooks they
replace stay selectable on the window insert page.

The [spring ball detent](docs/spring-ball-detent.md) is a printed spring plunger, as Ganter's GN 615: a threaded (M6–M12) or plain
body that holds a steel ball out of its nose on a spring, for indexing and click-in retention. Choose the ball and the spring from
the parts library, how far the ball stands out and gives, and a press cap or a set screw to close the back, or a side opening the
ball and spring go in through, where the spring holds itself and the ball. The settings are checked
so that the spring never goes solid and every wall prints.

The [cat collar tag](docs/cat-collar-tag.md) is a name tag with your own text or SVG logo on each face, hung from the collar's
D-ring on a split ring, slid onto the strap, or hung from a printed clip or sleeve on the strap. An NFC tag or magnets can go in pockets in its back, or be sealed in at a print
pause; the tag is checked to be thick enough for them, and sized for real split rings, collars, NFC tags and magnets from the
parts library.

The [XIAO Sense camera housing](docs/xiao-sense-camera-housing.md) holds a Seeed Studio
XIAO ESP32-S3 Sense camera stack, with customizable camera, USB-C, battery-wire and
antenna openings, heat-set insert or captive-nut mounts, optional backside heatsinks
(enabled by default) with automatic housing-height clearance, an assembled/exploded
SVG card and a live assembly preview. Camera recognition and feeding-tracker software
are out of scope.

The [magnetic cat toy](docs/magnetic-cat-toy.md) is an original four-layer paw puzzle: bare
repositionable magnets in direct flush sockets on a thin tray (no holders/caps or raised grid
lines), configurable socket spacing and underside push-out holes, thickness-optimised ears
with matching screws, a thin smooth playing field,
a hollow ball with adjustable large grip holes and two rear-loaded magnets in centred/eccentric seats
behind thin touching printed floors with staggered magnet push-out holes,
and a screw-secured slotted cover. Both selectors support 10 × 2 and 8 × 1 mm discs
(default grid / ball); magnet thickness does not change the ball envelope. Its SVG card
and live assembly preview show all four layers.
Interactive physics starts fully assembled with empty sockets: drag the ball and toggle any grid position
without resetting it (approximate dipole forces/torques; virtual switches, not switchable hardware).
Physics assumes the ball stays closed; seam strength and grip-hole interaction require physical tests.

The [adjustable miter box](docs/miter-box.md) is an original saw guide whose two slotted posts stand on a turntable: set the
guide at any angle up to 45° either way and lock it with a knob, or drop the index pin into the 0, 22.5 or 45° stop. The base
is one print with the fence and takes no nuts: stainless dowel pins hold the turntable and the hold-downs in. Two hold-downs
press the stock onto the bed through free-turning thrust pads (the pressure pad's), sliding across for its width and screwing
down for its height. The slots are sized from your saw's kerf.

The [wand holder](docs/wand-holder.md) snaps onto a sisal scratching post from the side, at any height, and holds a feather or
spring wand toy upright beside it. One fixed C-shaped spring clip grips any post 90 to 110 mm across the rope; ridges inside press
into the sisal. The wand's handle end pushes into a 40 mm deep socket with crush ribs, sized for its diameter (8 mm by default).
Print it in PETG.

The [trolley-token and shopping-list holder](docs/trolley-token.md) is designed by
[jhappone](https://www.thingiverse.com/jhappone/designs) and published under CC BY 4.0 on
[Thingiverse](https://www.thingiverse.com/thing:4126950). The two printed pieces are available as a ZIP, fitted by CanFactory for an M2 × 16 screw as the pivot, an M2 nut in a trap and a stock torsion spring (Gutekunst T-16102L), with an assembly and paper-clamp movement preview that shows the hardware.

The [rubber band launcher](docs/rubber-band-launcher.md) is designed by [FerryTeacher](https://cults3d.com/en/users/FerryTeacher)
and published under CC BY-NC-SA on [Cults3D](https://cults3d.com/en/3d-model/game/rubber-band-launcher) (non-commercial use only;
adaptations share alike). It is one print: the trigger is printed in place on its pins inside the frame and turns once
freed; pulling it lifts the shot band (a #19 rubber band) out of the notch. CanFactory adds grooves for a #18 return band,
from the trigger's top end down the grip, that pulls the trigger back after each shot. Reconstructed from the original STL as editable SCAD and verified against it, with
a preview of a shot.

The [magnetic lighter keychain](docs/magnetic-lighter-keychain.md) puts a BIC Mini lighter (J25) on your keys: a sleeve with crush
ribs holds it, and two magnets sealed in its flat foot (dropped in at a print pause) pair with two in a small keychain plate with
an eyelet for a split ring. Pull it off, snap it back; the foot also sticks to the fridge. Two small fit checks try the lighter's
fit and the magnet floor first; the fits, the magnets and the split ring are parts-library settings.

The [PET-bottle treat dispenser](docs/treat-dispenser.md) is a gumball-style dispenser after bovineblitz's (CC BY-NC 4.0): an
inverted 0.5 l bottle over a two-pocket rotor that a 28BYJ-48 turns half a turn per press, a sprung TPU flap and a cavity against
jams, and an ESP32-C3 SuperMini with ESPHome firmware inside the body, all on one USB-C cable. Its Simulate mode drops real treats
through the mechanism (MuJoCo); press B on the case to dispense. A prototype: 0, 1 or a few treats per press, and treats can bridge
in the bottle's neck (#140).

The [ESP32-C3 SuperMini case](models/esp32-c3-supermini-case/CONVERSION.md) adds
independent toggles for LED holes, pin-header insulator openings and a taller
enclosure, all enabled by default, to Vinors3DLab’s two-part design.
Its live assembly shows the existing SuperMini board and two sourced eight-pin
headers; only the base and lid are printed. The adaptation uses the author’s
[CC BY-NC-SA release](models/esp32-c3-supermini-case/ATTRIBUTION.md), while the
supplied MakerWorld originals retain their CC BY-NC-ND notices. The reusable
[STEP-to-SCAD skill](.claude/skills/step-to-scad/SKILL.md) documents conversion and
verification against the supplied 3MFs.

## Run with Docker

Requires Docker Engine/Desktop and Docker Compose.

```sh
NODE_AUTH_TOKEN=$(gh auth token) docker compose up --build -d --wait
```

The image build installs the dev dependencies, which include `@nntin/tinytinkerer-embed` from GitHub Packages, and GitHub
Packages needs a token even to read (see [Development and verification](#development-and-verification)). Compose hands it to
the build as a BuildKit secret; it is never a build argument and never lands in an image layer.

- App: <http://localhost:5173>
- Interactive API documentation: <http://localhost:5173/api/docs>
- OpenAPI: <http://localhost:5173/api/openapi.json>

The API serves renders and their files, the original reference STLs, the visitor's market and the parts' offers. The
catalogue itself, the models and the parts library, is not an API: the web app bundles it from `@canfactory/contracts`.
Single parts and board layouts are also served read-only, for KiPrint (`GET /api/v1/parts/{id}` and `/layout`, see
[interfaces.md](docs/interfaces.md#parts-library)).

Compose runs the same storage as production: PostgreSQL for the render queue and
the seeded model revisions, Garage S3 for reference and generated files. A one-shot `release`
service creates the buckets, migrates and seeds before the API starts, and a
`maintenance` service recovers leases and removes expired renders every minute
(the chart's release Job and maintenance CronJob). Only the web port is
published, bound to `127.0.0.1`; everything else communicates inside Docker. Use `WEB_PORT=5180 docker compose up --build -d --wait` to select
another web port. The renderer initially uses at most two CPUs and 2 GB of RAM.
Three.js requires a browser with WebGL support.

```sh
docker compose logs -f api worker
docker compose ps
docker compose down
```

`docker compose down` preserves the named `canfactory_postgres` and
`canfactory_garage` volumes (the database, original reference STLs, and
temporary render artifacts); `docker compose down -v` removes them. Generated
jobs, parameters, and files expire after one hour and are cleaned up within the
next maintenance cycle (one minute). The API never serves expired artifacts. The browser remembers the last valid settings;
Reset restores model defaults. There are no accounts or backend saved designs.

### KiPrint locally

The optional `kiprint` profile adds KiPrint's MCP server (#152), which reads boards from the Compose API. Its image,
`ghcr.io/nntin/kiprint`, is private, so log in to GHCR with a token that can read it first. Any local token works, since it
only guards your own port:

```sh
gh auth token | docker login ghcr.io -u "$(gh api user --jq .login)" --password-stdin
KIPRINT_BEARER_TOKEN=$(openssl rand -base64 32) NODE_AUTH_TOKEN=$(gh auth token) \
  docker compose --profile kiprint up --build -d --wait
```

It listens on <http://localhost:8080> (`KIPRINT_PORT` selects another port, `KIPRINT_IMAGE` another image, by default the
`main` tag): `POST /mcp` with `Authorization: Bearer $KIPRINT_BEARER_TOKEN`, `GET /healthz`, and the download links that
`export_project` returns. Projects are kept in the `canfactory_kiprint` volume. The embedded assistant can't call this
server: the tinytinkerer edge only proxies public https hosts. Call it with an MCP client, or with `curl` as KiPrint's README
shows. The assistant uses KiPrint on the preview (`kiprint-preview.nntin.xyz`).

The provided model source and STL are preserved under
[`models/fruit-fly-trap/reference`](models/fruit-fly-trap/reference). The adapted
generator is [`generator.scad`](models/fruit-fly-trap/generator.scad). Attribution
and model licensing are recorded in [ATTRIBUTION.md](models/fruit-fly-trap/ATTRIBUTION.md).

## Development and verification

PR titles and commit messages follow Conventional Commits (`feat(calibration): …`, `fix: …`): see
[CONTRIBUTING.md](CONTRIBUTING.md#commit-messages-and-pr-titles).

Use Node.js 22.22 or newer, then install the locked dependencies:

```sh
NODE_AUTH_TOKEN=$(gh auth token) npm ci
npm run check
npm run build
npm run check:web-bundle
```

The embedded assistant's package, `@nntin/tinytinkerer-embed`, comes from GitHub Packages (`.npmrc`), which needs a token
with `read:packages` even for a public package: `gh auth token` works once `gh auth refresh -s read:packages` has granted the
scope. It is a dev dependency, because the web app bundles it, so `npm ci --omit=dev` (the api and worker images) needs no
token. In GitHub Actions every job that runs `npm ci` sets `NODE_AUTH_TOKEN` from the workflow's `GITHUB_TOKEN` with
`packages: read`.

The assistant (#152) is configured at runtime, by `/config.json`: the build ships
[`apps/web/public/config.json`](apps/web/public/config.json), which leaves it off, and the chart writes the real one from
`web.assistant` (`enabled`, `edgeBaseUrl`, `githubClientId`), along with the Content Security Policy that allows that edge.
Off, the page loads none of it; `check:web-bundle` checks a build's startup bundle for the package's runtime. GitHub sign-in
doesn't work on localhost (the OAuth App's callback covers `nntin.xyz` only); try the assistant on the preview.

`check` runs strict TypeScript, strict lint, OpenAPI/client drift checks, and the
contract/API/queue tests. The queue, API and worker tests run against a real
PostgreSQL and Garage: a Vitest global setup (`tools/unit-storage.ts`) starts
throwaway containers with Docker, migrates and seeds once, and removes them at
the end; the test files share that database, one file at a time. Without
Docker, point `TEST_DATABASE_URL` (a server where the user may create
databases), `TEST_S3_ENDPOINT`, `TEST_S3_ACCESS_KEY_ID` and
`TEST_S3_SECRET_ACCESS_KEY` (a key that may create buckets) at services you
run yourself; each run then creates and drops its own database. `npm run
test:renderer` and `npm run test:sweep` get their storage the same way.
`npm run test:storage` always starts its own containers, since it pauses them. Building also requires type checking. Application,
server, browser, configuration, and test code use TypeScript.

With the Compose application running:

```sh
npx playwright install chromium
npm run test:browser
```

On Linux, Playwright may need its documented browser system dependencies:
`npx playwright install --with-deps chromium`. Browser tests cover real STL
downloads, stale responses, validation, retries, persistence of browser settings,
and mobile layout. Screenshots and failure traces go to ignored test directories.

The renderer integration suite runs isolated containers using the pinned
OpenSCAD image and its own throwaway storage; it does not use or modify the
Compose database:

```sh
npm run test:renderer
```

It checks default, smooth, small, dense, and maximum-size geometry, including
closed edges, winding, connectivity, volume, dimensions, and identical
preview/download bytes. It takes roughly a minute on the development machine.
Geometric validation does not replace a physical test print.

`npm run test:restart` exercises recovery against the running Compose app. It
restarts the worker during a render, then restarts the API and worker to verify
reference-file and unexpired-artifact persistence.

To iterate on the frontend without rebuilding images, use native development:
`npm run api`, `npm run worker`, and `npm run dev` in separate terminals. The
native worker requires the same OpenSCAD build with Manifold support; Docker is
the supported reproducible path. The native API and worker need a PostgreSQL and
a Garage: set `DATABASE_URL` and the `S3_*` variables (see `compose.yaml` and
[interface contracts](docs/interfaces.md#operational-configuration)), then run
`npm run maintenance -- buckets release` once (and `npm run maintenance --
cleanup` to expire renders). To use Compose's, publish their ports to
`127.0.0.1` in an untracked `compose.override.yaml`, for example
`services: {postgres: {ports: ["127.0.0.1:5432:5432"]}, garage: {ports: ["127.0.0.1:3900:3900"]}}`,
and use `localhost` in place of the service names. Both native servers bind to
localhost; Vite proxies `/api` to port 3001.

The Python calibration tools (`tools/calibration`, `cfcal`) have their own venv and pytest suite: see
[their README](tools/calibration/README.md).

After changing public schemas or API routes:

```sh
npm run contracts:generate
npm run check
```

Commit both generated contract files. They are generated without a running
server or database. See [the system architecture](docs/system-architecture.md),
[interface contracts](docs/interfaces.md), [adding models](docs/adding-models.md), and
[the parts library](docs/adding-parts.md).
Use small Conventional Commits, for example `feat(renderer): add a model option`.

## Model settings

Measurements are millimetres. Funnel diameter excludes the brim. Brim width is
the radial extension on each side; displayed print dimensions also include
handles. Source defaults are 60 mm diameter, 60 mm height, a 10 mm brim, and a
3.5 mm central opening.

Basic limits are 20–200 mm diameter, 10–200 mm height, 1–30 mm brim width, and
1–30 mm central opening. Advanced settings retain the original source ranges.
Dependent constraints prevent an opening wider than its surrounding funnel,
nonpositive internal slot-cutter dimensions, and layouts over 10,000 slots.
Disable slots for a smooth funnel with only the central opening.

The worker allows 120 seconds per render; the queue holds up to 16 pending jobs.
The default model takes approximately 3 seconds and the maximum size roughly
43 seconds in the tested two-CPU environment. Actual times depend on hardware
and parameters. OpenSCAD is pinned to a tested dated development build because
it includes the Manifold engine; upgrades should repeat the renderer suite.
