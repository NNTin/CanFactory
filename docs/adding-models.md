# Adding a model

1. Create `models/<model-id>/` containing original reference assets, attribution,
   and a self-contained editable SCAD generator. Preserve the original source
   and STL unchanged. The generator must produce one connected closed solid,
   with units interpreted as millimetres.
2. Define a TypeBox parameter object with `additionalProperties: false`. Document
   each property’s title, meaning, units, default, and numeric bounds/steps. The
   current generic editor supports numeric fields, boolean switches, enums and short text (a `Type.Enum` string parameter with an
   `enumControl` listing each value's label and description, or a `Type.String` with `maxLength` and a `textControl`; the value reaches SCAD as a quoted string, see
   [cigarette-case-snap.md](cigarette-case-snap.md)). A number control can also carry `bands` (named sub-ranges; the editor
   names the one the value is in) and `recommended` (a list of enum controls, each with a sub-range per value; the editor
   highlights the range that suits all their current values on the slider, and names the controls whose range the value is
   outside of; the slider also marks the control's default); both are advice only. `visibleWhen` shows a control only while
   another enum control has one of the listed values (e.g. a detent's engagement only in `detent` mode); its value still
   applies, so the SCAD file must only use it in those modes. See the cigarette case's `clearance`.
3. Add a `ModelDefinition` with stable ID, explicit version, display metadata,
   reference/source paths, control grouping, defaults, SCAD variable mapping,
   dependent validation, and derived metadata. Variable names must use uppercase
   letters/underscores. Validate all finite ranges and bound geometry complexity.
4. Register the definition once, in the `registeredModels` tuple in
   `packages/contracts/src/models.ts`. `models` and the model's typed branch of
   `RenderRequestSchema` derive from it. The React editor, API routes, and
   worker need no model-specific changes.
5. Add contract and real-render cases, including extremes and invalid
   combinations. Verify closed edges, winding, connectedness, positive volume,
   expected dimensions, and a preview matching the downloaded STL.
6. Run `npm run contracts:generate`, `npm run check`, `npm run test:renderer`, and
   browser tests. Rebuild Compose to include the model in the catalogue.

If the only source is an STL, reconstruct the SCAD with the `stl-to-scad` skill (`.claude/skills/stl-to-scad/`,
tooling in `tools/stl-to-scad/`, `npm run stl-scad -- --help`): inspect and dedupe the mesh, rebuild it from primitives,
and prove the result with `verify` (bounding box, volume, IoU and one closed manifold body). Commit the SCAD next to the
original in `reference/` together with a manifest and the generated `VERIFICATION.md`; `models/moss-planter/reference/`
is the worked example.

If the source is a **reconstruction** (an object measured with the calibration tools, #181), the STL comes in a
reconstruction bundle: `<name>.stl`, the reduced `<name>.calibration.json` and the `<name>.validation.md` of
`cfcal validate`, written by `cfcal bundle` into the model's `reference/` directory. Treat it as a scanned reference for the
`stl-to-scad` skill, as above. Values the generator takes from it are measured only if the validation passed (verdict PASS),
and only those backed by checks that passed. A real object that models are sized around belongs in the parts library
instead, as an everyday object with `measured` dimensions. That is the usual destination (#181, question 7), and
[adding-parts.md](adding-parts.md#measured-dimensions) walks through the full handoff.

For STEP/STP sources, use the [`step-to-scad` skill](../.claude/skills/step-to-scad/SKILL.md)
and `tools/step-to-scad/convert.py`. Inspect each BRep solid, preserve its source
placement, and derive print and assembly transforms explicitly. A fixed technical
format conversion may use a compact, verified, self-contained `polyhedron()`;
retain the STEP as the editable CAD source. This is an exception to the editable
generator convention above, for format conversions that preserve the design
(e.g. a NoDerivatives source). Do not expose resizing or remix controls for these
models. Record tessellation settings, source hashes and verification results.
The ESP32-C3 SuperMini case is the worked example.

### Multi-part assemblies

A model that is really a set of independent parts (e.g. moss-planter's five: ground spike, planting helper, cover cap,
and two lattice segments) uses `ModelDefinition.parts: { id, title, sourcePath, scadMapping? }[]` instead of
`sourcePath`. This changes the shape end to end, generically (no per-model code elsewhere): the worker
(`renderJob` in `packages/server/src/render.ts`) renders each part with its own OpenSCAD invocation, validates each with the same
`inspectStl`, and packages them as one ZIP (`packages/server/src/mesh.ts`'s `combineParts`); the artifact is served from
`/api/v1/renders/{id}/zip` instead of `/stl` (`artifactFormat()` in `packages/contracts` decides which); and the web
viewer loads every part and arranges them on an auto-sized grid instead of one centred mesh (see the assembly slider below). Each part must
independently be one closed, connected solid — `inspectStl` rejects multi-body meshes, so parts are never merged into
a single STL before validation. `referencePath` is optional: omit it (as moss-planter does) when there is no small,
permanent original file to preserve — do not point it at a large STL that will not stay in the repository, since
the release job's seed (`PostgresStorage.seed()`) uploads it on every release.

**Parameters are model-wide, mappings are per part.** The model has one `parameterSchema`/`controls`/`defaults` (and an
empty model-level `scadMapping`); each part's own `scadMapping` names the parameter keys it consumes and the SCAD
variable each becomes, and the worker passes only those as `-D`. One key may feed several parts (moss-planter's
`towerDiameter` feeds all five, which is what makes their threads mate), and several parts may share a source file with
different mappings (both lattice segments are `raute.scad`, with `ROWS` fed by `shortRauteRows` or `tallRauteRows`). A part that only exists for some settings (the cigarette case's `case-text`) sets `ModelPart.includedWhen`; the worker renders
`activeParts(model, parameters)`, and `separateBodies` relaxes the one-connected-body check for a part that is several closed
bodies by design (see [cigarette-case-text.md](cigarette-case-text.md)). `sealedVoids` lets a part enclose sealed voids by design, such as
cavities for magnets dropped in at a print pause: one outer shell, with inward-facing shells inside it (see
[qr-magnet-tag.md](qr-magnet-tag.md#embedded-magnets-print-pause)). A
model with no adjustable parameters simply leaves every mapping empty (empty `parameterSchema`, no controls); the catalogue then reports `customizable: false` and the web app shows it as an assembly preview. The cigarette case is registered this way: its five parts point at the verified static reconstructions in `models/cigarette-case/reference/`, and a later iteration replaces them with parametric generators (add the parameters, bump the version). Part
mappings are part of the cache fingerprint, as are all part sources. Because a part receives no other `-D`, its own
constants (`ROUNDNESS` etc.) apply exactly as written.

**Print-in-place parts.** Bodies that are printed together and cannot be put together afterwards, but move once printed
(a trigger printed on its pins inside a frame), are one part: one SCAD file and one STL in the ZIP, never separate prints.
List the bodies in `ModelPart.bodies` (`{ id, title, point }`, the point inside that body, in the part's frame), which also
allows the part to be several closed bodies. The preview and `npm run check:assembly` split the STL into those bodies
(`splitBodies` in `packages/contracts/src/printBodies.ts`), keep them together on the print bed as printed, and pose and move
each on its own: the assembly's poses, steps and movements name the bodies, not the part. Give such an assembly `lift: 0`
(nothing is lifted or laid out; the slider's first stop reads “As printed”) and no step that inserts or mounts a body; a
step with no travel can name what is done to the print, such as freeing a body. The rubber band launcher is the example
([rubber-band-launcher.md](rubber-band-launcher.md)).

**Rubber bands in an assembly.** A reference rubber band is drawn as a loose round loop unless its entry in `references`
has a `loop`: the convex outline (in the band's own XY plane, its width along Z) it is stretched round, e.g. the hull of two
pegs or of a barrel's outline. The band then hugs that outline from outside, as one closed shell that `check:assembly`
collides like any part. A movement can stretch it further with its pose's `scale` along the outline (the launcher's return
band follows the trigger this way).

A shared generator can select a physical piece with `ModelPart.scadConstants`
(e.g. the AI duck's `{ PART: 'face' }`). These are trusted number, boolean or
string literals, not editable parameters. `scadDefines` validates their
uppercase names and rejects collisions with mapped variables. Constants are
included in the cache fingerprint, and both the worker and assembly checker
pass them to OpenSCAD.

**Values that are not plain literals.** The worker writes each mapped value after `-D NAME=` with `scadLiteral`: JSON for
numbers, booleans and strings (which OpenSCAD reads as they are), unless the model's `scadEncode` has a function for that key.
The cigarette case's `logo` uses one: the parameter is a validated logo string, and `logoScad` writes it as a vector of numbers.
Its control is of kind `svg`: the editor reads an SVG file the user picks into that string, in the browser
(`packages/contracts/src/svgLogo.ts`, see [cigarette-case-text.md](cigarette-case-text.md)), so a file never reaches the server.
An encoder gets all the (validated) parameters too, for a value that depends on others: the QR tag's `qrText` becomes the
code's module rectangles at the chosen error correction, with the logo's knockout cleared (`qrScad`, see
[qr-magnet-tag.md](qr-magnet-tag.md)); the text itself never reaches OpenSCAD.

**Structured documents.** A parameter may be a whole JSON document rather than a number, boolean or string: the prototype wire
guide's `design` is a `WireGuideDesign`. Its control is of kind `document` (`documentControl`). Its property in
`parameterSchema` is the document's schema, and the model lists it in `documents`:

- `issues` checks a value, with JSON Pointer paths. `validateParameters` reports them as fields under the key
  (`design/wires/3/path/1`) instead of the schema's errors, in the API and the worker alike.
- `scad` writes a valid value for `-D` with trusted code, as numbers only.

Bound the document's size in `issues`. The API takes request bodies up to 256 KiB. Name the parts-library families its
geometry reads in `linkedFamilies`, so that their data is part of the cache fingerprint. See [wire-guide.md](wire-guide.md#the-guide-prints).

**Derived notes (optional).** `derived(parameters)` may return `notes`: short facts worked out from valid settings, which the
editor shows under the basic settings, e.g. the QR tag's filament-change height and its code's size.

**Assembly slider (optional).** An assembly may also set `ModelDefinition.assembly` (`AssemblySchema` in
`packages/contracts/src/models.ts`): the assembled `poses` of its parts (position in mm and optional rotation in degrees,
in the parts' own SCAD frame, Z up), the ordered `steps` that put them together (each lists the parts that move together
and the offset `from` which they start), and a `lift` for the exploded layout. The catalogue serves it, and the live
preview then shows a slider below the viewer: the parts rise from the print-bed grid into the exploded layout, then each
step plays in turn until the finished assembly stands on the floor (`assemblyState`/`assemblyOffset` in
`packages/contracts/src/assembly.ts` do the maths, for the web app and for the check). Give every part a pose, including
optional ones such as the cigarette case's `case-text`. Derive the poses from the geometry, never by eye, and prove them
with `npm run check:assembly -- <model-id>`. It renders the parts and measures the volume shared by colliding parts: in
the assembled state, in the exploded layout and along each step's path (see [cigarette-case-assembly.md](cigarette-case-assembly.md)).
Under the slider, a parts list names every part and reference object (their `title`s). All of them are shown by default, and each
button hides or shows its part, at any point of the slider, so that the parts inside can be seen. Nothing needs to be added to the
model for this. Models without `assembly` keep the plain grid.

**Squeezed parts (optional).** A pose may set `scale` (per axis, about the part's own origin, before its rotation): a part drawn at
one size and shown at another, such as a compression spring from the parts library drawn at its free length and compressed to its
installed length. A step may set `scaleFrom`: the scale its parts start the step with, reaching the next step's `scaleFrom`, else
their pose's, as it plays (`assemblyScale`). The spring ball detent's spring comes in through a side opening squeezed this way and
is let go in the next step. Movement frames may scale too: its "Push the ball in" movement shortens the spring by the travel. The
viewer and `npm run check:assembly` apply the same scale.

**Movements (optional).** An assembly that moves once it is put together (a latch opening and closing, a lid on a hinge) adds
`motion`: a list of movements, each a `title` and `frames` of rigid poses for the parts it moves, evenly spaced in time. The
slider plays them after the steps, one stop per movement, each from the poses the previous one ended in (`motionFrames`,
`motionPose`); between two frames the viewer moves each part rigidly (position linearly, rotation along the shorter arc), so
sample densely enough that a joint does not stray (the toggle latch samples every 3°: under 0.01 mm). Compute the frames from
one kinematic model of the real joints, never by eye; `npm run check:assembly` checks every frame for collisions. The Play button
beside the slider runs the whole story, steps and movements, from the start. See [toggle-latch.md](toggle-latch.md#mechanism).

For dimensions or optional pieces that change the layout,
`assemblyForParameters(parameters)` returns the matching poses and steps;
keep `assembly` as the default catalogue layout. `resolveAssembly` applies
this function before adding linked reference objects. Poses need only name
the active pieces for these parameters. Optional `assembly.partColors` maps
part ids to suggested `#RRGGBB` filament colors. The viewer uses these colors
for the meshes and part-list swatches; they are not encoded in STL. The editor
keeps assembly metadata with the completed render while newer settings are
being rendered or downloaded. See [AI rubber ducks](ai-rubber-duck.md).

**Reference objects (optional).** `assembly.references` lists real-world objects the assembly holds, such as the lighter that
the cigarette case's round bay is sized for. They get poses and steps like parts, so the preview shows how they fit, but they are
never printed: they are not in `parts`, the worker does not render them and they are not in the ZIP. Each is a parts-library
entry, either procedural or with an STL preview (see [adding-parts.md](adding-parts.md)). Procedural entries use the same shared geometry builder as the library; add `{ id, part, title }` to the assembly's `references` and a matching pose. Titles may add a row/location label after the library title. For an STL entry, use `referencePart(poseId, partId)`: its SCAD file
under `parts/` has the real dimensions as named values, and the STL beside it is that file rendered with
`openscad --backend Manifold --export-format binstl`, which the web app bundles (`apps/web/src/referenceObjects.ts`). Render the
STL again after changing the SCAD file: `npm run check:assembly` renders the SCAD file, fails if the committed STL's bounds
differ, and includes the object in its collision checks.

**Real-world parts.** When a setting chooses a real part (a screw size, a magnet), link the control to the parts library: set
`part: { family, attribute }` on it. With `attribute: null` each option value is a part id; otherwise each value is a value of
that attribute (the plank connector's `screwHoles` = `M3` stands for every M3 screw). The editor then links the chosen option to
the library, and the library lists the model under the part's “Used by”. Take the sizes a model needs (e.g. `ISO_273_CLEARANCE_HOLES`, or `clearanceHoles`
for any library screw, wood screws included) from the library rather than copying them. For a setting whose values are part ids (e.g. the cigarette case's `magnet`):

- **The control:** `partControl(schema, key, group, family, partIds)` names and describes each option from the library. Offer only the
  parts the geometry can take, and prove it with a test (the case's `magnetFits`, the litter shovel's `handleScrewFits`).
- **Parts that must match another setting:** `part.filter = { control, attribute }` offers only the parts whose attribute equals
  that (enum) control's value. The litter shovel's inserts, nuts and screws are filtered by `handleThread`. The editor lists only
  those and, when the other control changes, moves the choice to the first part it now offers that the model accepts. While the
  control is shown, `validateParameters` rejects any other part (`offeredOptions`, `partOptionOffered`).
- **The geometry:** `partDefines` on the part (or the model) passes the chosen part's dimensions to the SCAD file:
  `{ magnet: { MAGNET_D: ['diameter', 'max'], MAGNET_T: ['thickness', 'max'] } }` gives `-D MAGNET_D=6.1` for a 6 ± 0.1 mm magnet.
  Size a pocket from the `max`. Not every part of a family has every dimension. A list takes the first one the part has
  (`NUT_H: [['h', 'm'], 'max']`: a nylon-insert nut's overall height, else the nut's height). `{ attribute: 'shape' }` passes an
  attribute as a string. The worker and `npm run check:assembly` both use `scadDefines`, and the library data behind every
  selectable part is part of the cache fingerprint (`linkedPartData`).
- **The preview:** `linkedReferences(parameters)` returns reference objects that depend on the settings: the part, its pose, the part
  it is mounted in (`movesWith`), or a `step` of its own after the assembly's steps (the litter shovel's screws, driven in once
  the parts are together). `resolveAssembly` adds them to the assembly for the editor and the collision check. An assembly's own steps may also
  name a linked reference by its id, to move it in among the printed parts: the pressure pad's screws and nuts go in between
  its extenders this way (`pressurePadAssembly`). Parts without an
  STL are built from their dimensions (`@canfactory/part-geometry`), and the check collides that same drawing. A screw's thread
  crests and a nut's or insert's bore are both at the thread's diameter, so a screw in its nut does not count as a collision. An
  insert is drawn as the hole it is melted into.

Generators for continuous parameters need extra care. Choose which dimensions scale with each parameter and record it in
the SCAD header (moss-planter: tube radius, thread and end rings scale with the tower diameter; strut width and row
pitch do not). Every reachable parameter combination must yield one closed solid, and `inspectStl` rejects zero-area
triangles: avoid coincident faces between separately built features (pull a clip surface 0.05 mm off the surface it
would otherwise share, end a thread 0.01 mm short of a flush face, scale a profile point by point instead of with
`scale()` when it must stay coincident with another). Sweep the parameter ranges with a real renderer; the
`tools/test-renderer.ts` cases and the contract's dependent-validation rules (e.g. minimum spike length, lattice
complexity limit) are where a failing region is excluded.

`npm run test:sweep` (`tools/sweep-geometry.ts`) renders every model at each parameter's minimum, one step above it
and its maximum, every option, and seeded random settings (`SWEEP_SAMPLES`, `SWEEP_SEED`, `TEST_ONLY`), and prints
the settings that differ from the defaults for anything that fails. Pull requests run a small fixed-seed sample of it;
the nightly Geometry sweep workflow runs it wide with a new seed each night. It fails not only on failed renders but
also on float32 sliver repairs: the worker repairs those so that users still get their model, but each one marks
geometry that is valid only by a micrometre, and the next setting over may not be.

Bump the model version when parameter meanings or defaults change. Browser
preferences are isolated by version and stale API requests receive a conflict.
Source/schema/mapping changes also alter the cache fingerprint. The current
fingerprint assumes a self-contained generator: if adding includes, libraries,
or imported geometry, extend fingerprinting to cover every dependency first.

**Used by a concept page (optional).** A model a concept page prints (e.g. the catio window insert's pressure pads, corner
brackets and screen hooks) is listed in that page's `models` (`packages/contracts/src/concepts.ts`): the model's editor then names
the page under “Used by” (`modelUsage`), and the page's parts-list line links to the model (`BomLine.modelId`).

Do not accept arbitrary uploaded SCAD or construct shell commands from parameter
values. Provided models are trusted repository code; users supply only values
validated against the registered schema.
