# The parts library

The parts library is a catalogue of real-world parts that models are made to fit: screws, nuts, washers, magnets, threaded
inserts, bearings, pins, wood screws, staples, insert nuts for wood, levelling feet, toggle latches, insect screen hooks, flat corner brackets, set screws, steel balls, compression springs, torsion springs, split rings, NFC tags, cat collars, development boards, stepper motors and their driver boards, prototype boards (perfboard and stripboard), solid-core hookup wire, mesh and netting by the roll, webcams and their monitor clips, and everyday objects such as the BIC
Mini lighter the cigarette case holds. Every entry is one real
item, a size of a standard part (ISO 4762 M3 × 10) or a named product (supermagnete S-06-02-N), with its dimensions, their
tolerances where the source gives them, and the source of every value.

The data lives in `packages/contracts/src/parts/`, one file per family. The web app bundles it with the rest of
`@canfactory/contracts` (see [interfaces.md](interfaces.md); the API serves single parts and board layouts read-only, for KiPrint) and browses it on its own page, the parts library (`#/parts`). Each family page lists its parts with filters and search, shows the listed parts side
by side and true to size in a live 3D preview (hover one, in the preview or the list, to highlight it and read its
description), and shows the selected part's dimensions, sources and the models that use it.

## Schema

`packages/contracts/src/parts/schema.ts`:

- **`PartFamily`**: `id`, `title`, `description`, its `attributes` (the facets the page filters by, e.g. thread and head) and
  its `dimensions` (key, label, the symbol of the standard's drawing, and whether every part has it).
- **`Part`**: a stable `id`, its `family`, a plain `title`, the `designation` it is ordered by, `aliases` (e.g. the DIN number
  an ISO standard replaced), a `description` that tells it apart from its neighbours, the `standard` that defines it or the
  `product` (manufacturer, article number, page), `attributes`, `dimensions`, `sources`, `notes`, and its `preview`.
- **`Dimension`**: the nominal `value` in mm, `min` and `max` when the source gives them, the `basis` (`standard`,
  `manufacturer`, `estimated` or `measured`) and the `source` it was read from. A `measured` value also carries its
  `uncertainty` (± mm) and the validation `checks` it rests on ([below](#measured-dimensions)). The nominal value may lie outside its limits: an m6 pin is
  always oversize, and a hex socket is wider than its key. Design against the limit that matters: a pocket takes the `max`.
- **`PartSource`**: every source, by id, in `sources.ts`: its title, publisher, URL, `kind` and the date it was read. A
  `calibration` source also carries `calibration`, the reconstruction bundle it stands for.

## Sources

Prefer primary sources, and say where every number was read:

- A **standard part** cites its standard (`kind: 'standard'`, e.g. `iso-4762`). Standards are paywalled, so the numbers are read
  from a published copy of the standard's table, which is cited too (`kind: 'reference'`, e.g. the fasteners.eu table), and each
  dimension's `source` is that table. When a reference table has a misprint, correct it from the standard's other data and say
  so in the part's `notes` (ISO 4035's M3 pitch). When two references disagree, give only what they agree on and say so
  (DIN 562's least height).
- A **product** cites its manufacturer (`kind: 'manufacturer'`): the article's own page or data sheet (supermagnete), or the
  maker's dimension drawing (CNC Kitchen's table, ruthex's packaging drawings).
- A value no one publishes is `estimated`, with a source that explains how (the lighter's oval, from photographs).
- A value **measured from a CanFactory calibration session** is `measured`, with a `calibration` source: the session's
  reconstruction bundle, whose validation passed ([Measured dimensions](#measured-dimensions)).

Only the published values are used; a standard's text is never reproduced.

## Adding parts

- **More sizes of an existing standard or product line**: add rows to the family file's table. Each table is one row per size
  or product, expanded into parts, so that a standard is a few lines however many lengths it has.
- **A new standard or product line**: add a table (and its sources to `sources.ts`) to the family file, following the others.
- **A new family**: add a file with its `PartFamily` and parts, register both in `index.ts`, give it a builder in
  `packages/part-geometry/src/index.ts` (or STL previews) and an icon in `apps/web/src/PartsLibrary.tsx`. `index.ts` lists the families
  planned next.

Then add every new id to `packages/contracts/src/parts/ids.lock`. Part ids are permanent: models link to them. The test fails
if an id disappears from the library or a new one is missing from the lock. Rename a part through `aliases`, never by changing
its id; if a value was wrong, correct it under the same id.

`npm test` checks the whole library (`parts.test.ts`): the schema, that every part has its family's required dimensions and a
source for every value, unique ids, titles and descriptions, and physical sanity per family (a head is wider than its thread,
a nut's corners are wider than its flats, an insert's hole is smaller than the insert).

### Mesh and netting

The **`mesh`** family (`mesh.ts`) holds mesh sold by the roll and cut to size, for the window catio's panels:

- **TRIXIE's wire-reinforced cat net** (articles 44291–44295): 3 × 3 cm meshes, by size of the piece. The maker gives no
  cord thickness, so these have no `d`.
- **KrapTrap's welded wire mesh**, 19 × 19 mm of 1.45 mm wire, in 5, 12 and 20 m rolls about 1 m wide.

Dimensions: the opening `a`, the wire `d` (welded mesh only) and the roll's width `w` and length `l`. One part is one roll:
a page that uses it lists a roll and the pieces cut from it, never a fraction. `CATIO_MESH_PARTS` (`concepts.ts`) names
the two the catio pages offer. The preview draws a piece eight meshes square, not the roll.

### Balls, springs and set screws

Three families added for the [spring ball detent](spring-ball-detent.md). Their sizes are scoped to what that model needs, not a
whole catalogue:

- **`ball`** (`balls.ts`): ISO 3290-1 / DIN 5401 chromium-steel (100Cr6) balls of grade G100, 2.5 to 6 mm. One dimension, the
  diameter `d`, whose limits are the grade's boundary dimensions (±47.5 µm, read from Kugel Pompel's DIN 5401 data sheet).
  A bore takes the `max`.
- **`spring`** (`springs.ts`): Gutekunst compression springs by article (short ones for a capped detent, longer ones to span a side
  opening), each read from its own page on federnshop.com:
  - dimensions: wire `d`, outer diameter `De` (± its tolerance), free length `L0` (± its tolerance), the least length in static
    use `Ln` (the solid length plus EN 13906-1's least coil gaps: never compress it further) and in dynamic use `Lndyn`;
  - attributes: the spring rate (`rate`, read with `springRate(part)`) and the largest force.
  - The test checks that the rate times `L0 − Ln` is the maker's largest force. The inner diameter is `De − 2d`.
- **`set-screw`** (`set-screws.ts`): ISO 4026 hexagon socket set screws with a flat point, M3 to M8. Dimensions: `d`, `pitch`,
  `l`, the point `dp` (max/min), the key `s` and the socket depth `t`.

`npm run check:assembly` checks them as the parts library draws them (`@canfactory/part-geometry`). A set screw is drawn at its
nominal diameter: a hole it is turned into must be cut to clear it (as a tap-drill hole does not), or the check counts its
thread.

### Torsion springs

The **`torsion-spring`** family (`torsion-springs.ts`) was added for the [trolley token](trolley-token.md)'s clamp, which turns on
an M2 screw. It holds Gutekunst's stainless T-1610xL line, read from each article's page on federnshop.com: 0.5 mm wire, 2.5 mm
inside, 25 mm straight tangential legs, in the four leg positions 0°, 90°, 180° and 270°.

- **Dimensions:** wire `d`, inner diameter `Di` (± its tolerance), outer diameter `De` (`Di + 2d`: the maker gives no `De`), the
  mandrel `Dd` (its `min` and `max` are the maker's Ddmin and Ddmax: the pin or screw it may turn on), the coil body's length
  `Lk` (Lk0) and the leg length `Ls`.
- **Attributes:** the leg position, the total coils, the coiling direction, the largest torque Mn and angle αn, and the rate,
  which is Mn / αn (the maker gives none).
- **The leg position:** it is the coils' fraction of a turn, so 4.5 coils is 180°. With tangential legs, 180° means the legs
  leave the coil at opposite sides and lie side by side, pointing the same way; 0° means they leave at the same side, pointing
  opposite ways.
- **The test:** it checks that the coil is closely wound (`Lk` = (coils + 1) × `d`), that the leg position is the coils' fraction,
  and that the mandrel fits inside the coil.

The parts library draws a spring as sold: the coil's axis along Z, its first leg along −X. A model draws it as fitted, and
`partGeometry(part, shape)` takes that shape:
- `wind`: the degrees it is wound in its coiling direction, which turns its second leg;
- `legs`: the lengths its legs are cut to.

An assembly gives the wind in the spring reference's pose (`Pose.wind`, interpolated between motion frames) and the cut lengths
on the reference (`legs`). The editor and `npm run check:assembly` both build the spring that way, so a leg that bears on a seat
is checked against it at every frame.

### Pin headers

The `pin-header` family (`pin-headers.ts`) starts with Würth Elektronik's WR-PHD
61300811121: one straight row of eight 0.64 mm square contacts at 2.54 mm pitch.
The manufacturer's drawing supplies the footprint, body size, 3 mm solder tails,
6 mm mating posts, overall length and stated tolerances. One instance is one
strip; the SuperMini case uses two.

The procedural preview uses nominal dimensions: row along Y, centred XY,
solder-tail tips at z=0, plastic from z=3 to 5.54, mating tips at z=11.54.
It omits moulding notches and tip chamfers. Rotate about X by 180° to point the
mating pins down. The SuperMini case defaults to 21.07 × 3.09 mm floor openings,
clearing the maximum insulator envelope by 0.2 mm per side so it can seat against
the PCB. The independent Taller enclosure switch adds 0.84 mm below the PCB,
aligning the case bottom with seated insulator bottoms. Disabling it keeps the
original shorter case. Disabling Flush pin headers restores the narrow slots:
spacers stay outside the floor and only solder tails pass through. Check actual tail reach
and solder access before fitting generic replacement strips. The taller case
with external spacers needs longer tails for through-board soldering: the
nominal 3 mm tails enter the PCB by only 0.36 mm in that combination.

### Development boards

The **`dev-board`** family (`dev-boards.ts`) holds small microcontroller boards that a print holds (a smart lamp's controller):

- **ESP32-C3:** the ESP32-C3 SuperMini (Nologo) and the Waveshare ESP32-C3-Zero.
- **ESP32-C6:** the Waveshare ESP32-C6-Zero and the Seeed Studio XIAO ESP32C6.
- **ESP32-S3:** the Seeed Studio XIAO ESP32-S3 Sense, with expansion PCB and camera; see the
  [camera housing](xiao-sense-camera-housing.md#hardware-provenance-and-coordinate-frame). Components can carry a `base`
  height relative to the main PCB top, for stacked boards and underside components (zero when omitted); top heights are local
  to that base. This board is 15 mm tall including its camera, not a flat MCU board.

Besides its dimensions (board `L` × `W` × `t`, corner `r`, pitch `e`, row spacing `e1`, first pin `a` from the USB end, hole `d`,
the USB-C receptacle's width, height and overhang, and the overall height `H`), each board has a layout, `devBoardLayout(part)`:

- **Frame:** millimetres, the PCB's underside on z = 0 with its corner at the origin, the width along X and the length along Y,
  the USB-C receptacle at the +Y end and the antenna at y = 0, seen from the component side.
- **`pins`:** each pin's name and hole centre (`castellated`: a half hole at the edge beside each).
- **`usb`:** the receptacle's box, past the board's end.
- **`components`:** every component taller than the small 0201 and 0402 parts: its `kind`, its body as a box with its height
  above the PCB, and the source of its size.
  - **Buttons:** each has its plunger (`top`: shape, size and the height of its top) and its `travel`. A printed actuator rests
    on the plunger's top and pushes it down by the travel.
  - **LEDs:** an LED with a lens has the lens as its `top`, which is where a light pipe or a thin window goes.
  - **Connectors and shields:** a U.FL receptacle has its post as its `top`; a shield can is one box.
  - `componentTop(component)` is the highest point of any component.
- **`externalAntenna`:** how an external antenna reaches the radio, so that a case leaves room for it and a way out for its
  cable. It is one of:
  - **A `connector`:** the XIAO's U.FL. Its position and the height a mated plug reaches (2.5 mm at most), and `select`, the GPIO
    that switches to it.
  - **`solder points`:** the C3 SuperMini, where Nologo shows a coax core soldered to the chip antenna's feed pad and its shield
    to a ground pad.
  - **`null`:** the maker documents no way (the two Zeros).
- **`bottomPads`:** flat pads on the underside (the C6-Zero's extra GPIO, the XIAO's JTAG, BOOT and battery pads). A floor under
  the board leaves them free to reach.
- **`antennaKeepout`:** where to keep metal, PCBs and thick walls away.
- **`bareUnderside`:** whether the board can lie flat.

Each board's own data:

- **ESP32-C3 SuperMini (Nologo):**
  - Nologo gives 22.52 × 18 mm, the 15.24 mm row spacing and the pinout.
  - Its schematic names 3 × 4 × 2 mm two-pin tact switches. They are drawn as XUNPU's TS-1088 of that size: a 3.9 × 3.0 × 1.5 mm
    body and a Ø1.8 mm plunger, 2.0 mm high, with 0.2 mm travel.
  - The rest is read off Nologo's to-scale render (39.4 px/mm) and is `estimated`.
- **Waveshare ESP32-C3-Zero:**
  - Waveshare's drawing gives 23.5 × 18 mm, R1 corners, 2.54 mm pitch, first pin (1.59 mm) and row inset (1.38 mm).
  - The RGB LED (XL-0807RGBC-WS2812B) is its data sheet's: a 2.0 × 1.8 mm base, 0.28 mm thick, under a 1.34 mm lens, 0.8 mm high.
  - No data sheet names the buttons. Their body (3.5 × 4.2 × 1.5 mm) and beige oval plunger (2.4 × 3.2 mm, top 1.8 mm) are read
    off Waveshare's photographs (14.6 px/mm).
- **Waveshare ESP32-C6-Zero:**
  - Waveshare publishes a dimensioned drawing, a DXF and a STEP model. Everything comes from them, moved into the layout's frame:
    the 1.6 mm PCB, 4.85 mm overall, the Ø0.9 mm holes, the seven Ø1.15 mm pads underneath, the mid-mounted receptacle, and the
    buttons (4.12 × 2.5 × 1.4 mm, Ø1.5 mm plunger to 1.75 mm).
  - The exceptions are the RGB LED (its data sheet), the regulator (missing from the model, placed from the photographs) and the
    buttons' travel (assumed).
- **Seeed Studio XIAO ESP32C6:**
  - Seeed publishes its KiCad design, which gives the outline (20.955 × 17.78 mm, R1.905), the 1.6 mm stack-up, the pins and every
    footprint's place.
  - The parts' sizes are their makers' data sheets:
    - the GCT USB4105 receptacle: 8.94 × 7.35 × 3.31 mm;
    - the Alps SKTAAAE010 buttons: 2.6 × 1.6 × 0.53 mm, 0.11 mm travel;
    - the Hirose U.FL-R-SMT-1: a Ø2 mm post 1.25 mm high, 2.5 mm mated.
  - The shield can over the radio is not in the KiCad design. It is estimated from Seeed's rendered pinout.

Where the makers give nothing, values are `estimated` (source `canfactory-dev-board-estimate`):

- **Read off the drawings:** places read off the makers' to-scale drawings. Expect about ±0.2 mm.
- **Usual package sizes:** QFN32 5 × 5, SOT23-5, a 3.16–3.26 mm high top-mount USB-C receptacle.
- **Assumed:** the C3 boards' 1.0 mm PCB and 1.0 mm holes.

Measure a board before a tight fit, and correct the value under the same id. Copies of the SuperMini from other shops may place
components slightly differently. There is no ESP32-C6 SuperMini: no maker publishes a drawing of one, and the third-party figures
disagree.

The parts library draws a board from its layout (`@canfactory/part-geometry`), and `npm run check:assembly` checks that same
drawing, so a case's assembly can check its walls
and openings against the receptacle and the components, the plungers, the lens and the U.FL post included. The test checks the
layout:
- the pins on their grid;
- the receptacle centred at the USB end;
- every component inside the outline and clear of the holes;
- each plunger and lens inside its body;
- the two buttons standing above everything round them;
- the Zero's LED as its data sheet gives it;
- the pads underneath clear of the holes;
- the external antenna consistent with its connector or near the antenna;
- the antenna inside its keep-out.

### Stepper motors and driver boards

Two families for prints built round the 28BYJ-48 geared stepper motor and the ULN2003 board it is sold with. Neither part has
one canonical maker: many shops sell copies, which differ slightly. Each entry is one documented version, and its notes say how
copies differ.

- **`stepper-motor`** (`stepper-motors.ts`): the 28BYJ-48, 5 V (`kiatronics-28byj-48-5v`).
  - **The drawing:** Kiatronics's data sheet (published by Mouser) gives the body, the ears and their holes, the offset shaft with
    its flats and boss, the wire housing and the lead. These values are `manufacturer`, with the drawing's tolerances.
  - **The rest** comes from Joe's detailed model (Printables 343236) and is `estimated`: the ears' thickness and the blue wire
    housing. Only its measured values are used, never its file (CC BY-NC-ND). The housing's values:
    - its length from the mounting face;
    - the side ledges down the body, with their chamfer into the housing's side and where they stop short of the mounting face;
    - the wire slot in the outer face;
    - the lip over the body's back rim, with its middle gap;
    - the body's rounded back edge.
  - **Flats:** both 343236 and Philip McGaw's fit-check model (Printables 121424) orient them parallel to the line through the
    holes.
  - **Conflicts:** where a model differs from the drawing (343236's body 19.3 mm long and housing 14.5 mm wide, 121424's body
    20 mm long), the drawing is used.
  - **The plug:** the JST XHP-5 at the end of the lead is JST's catalogue.
  - **The 12 V version:** Changzhou Fulling's drawing is cited in the notes; it is not a separate part yet.
  - **Preview frame:** the body's back on z = 0, the mounting face at z = `L`, the body's axis at the origin, the ears along X, the
    shaft at y = +`e`, the wire housing towards −Y. Diameters and lengths are at their largest, as a bracket's pocket must take
    them.
- **`stepper-driver`** (`stepper-drivers.ts`): the green ULN2003 board (`uln2003-stepper-driver-board`).
  - **Source:** no maker publishes a drawing. Every value is read off Karaneko's public-domain STEP model (Printables 1404255),
    which draws the board with its parts and the motor's plug in place, and is `estimated`.
  - **Exceptions:** the motor connector's 2.5 mm pitch (JST). The header pins are drawn at the 2.54 mm pitch of a pin header,
    centred where the model has them (it spaces them 2.47 mm apart).
  - **Layout,** `stepperDriverLayout(part)`: the PCB's underside on z = 0 with its corner at the origin, W along X and L along Y.
    It holds the mounting holes, the pins (`motor`, `input`, `power`), the components (the ULN2003 in its DIP socket, the
    connector, the headers, the LEDs and their resistors) and the motor's `plug` in its connector.
  - **Heights:** `H` is to the chip's top, `Hm` to the plug's.
  - **Not in the model:** the order of the input and supply pins, the jumper, and the leads under the PCB.

The test checks:
- **The motor:** the holes outside the body and inside the ears, the width over the ears, the boss on the body's face, the flats
  inside the shaft, the housing's ledges, slot and lip, and the plug's size.
- **The board:** the holes in the corners, each header's pitch, every part on the board and clear of the holes, every pin inside
  its header, the plug above its connector, and both heights.

Measure your motor and board before a tight fit, and correct a value under the same id.

### Prototype boards

The **`prototype-board`** family (`prototype-boards.ts`) holds boards on the 2.54 mm grid that circuits are soldered on. It
was added for KiPrint's wire-routing guides, which sit on the component side and address holes by (column, row):

- **Adafruit Perma-Proto, quarter, half and full (1608, 1609, 1606):** a breadboard's layout as a PCB. Each column has two
  5-hole strips (A–E, F–J), and four power rails run the board's length.
  - Every position comes from Adafruit's EAGLE files ([Adafruit-Perma-Proto-PCB](https://github.com/adafruit/Adafruit-Perma-Proto-PCB),
    CC BY-SA; only its values are used), which give the outline, the R2.54 corners, the Ø1.2 mm holes in Ø1.93 mm pads through
    both sides, the strips and rails as nets, the printed labels and the Ø3.2 mm mounting holes. A one-off check compared the
    layouts with the files hole by hole and net by net, and they matched.
  - Adafruit's pages give the drill, the plating, the gold finish, the unmasked bottom, the mounting-hole spacing and (quarter
    and full) 0.063" FR4. The half-sized page gives no thickness, so that board's 1.6 mm is `estimated`.
- **Roth Elektronik laboratory cards, 100 × 160 mm:** RE200-HP (FR2) and RE200-LF (FR4), with isolated Ø2.2 mm pads, and
  RE212-HP, whose Ø2.1 mm pads are all linked by thin traces for cutting. Roth's data sheets give the material, the copper,
  the finish, the pads and the hole, and a drawing that dimensions the 61 × 38 grid to the board's edges. The RE212-HP's trace
  width (0.3 mm) is not given and is drawn so. Roth's strip boards have no data sheet that could be found, and none are listed.
- **BusBoard StripBoard Size1, ST1 (single-sided) and ST1-D (double-sided, plated):** 80 × 50 mm, 31 × 19 holes of Ø0.94 mm,
  19 strips along the length, and four Ø3.18 mm mounting holes on the grid, 2.800" × 1.600" apart, all from BusBoard's data
  sheets.
  - The margins are not dimensioned: the grid is centred, as the mounting holes are, and `x0`/`y0` are `estimated`.
  - The strip width (2.0 mm) and the ST1-D's top pads (Ø1.8 mm) are read off BusBoard's drawings and photograph, and are
    `estimated`.
  - The mounting holes are wider than a strip, so strips 2 and 18 are broken there.
- **Generic green double-sided boards, 4 × 6, 5 × 7, 7 × 9 and 8 × 12 cm:** no maker draws them, so every value is
  `estimated` (source `canfactory-prototype-board-estimate`), as follows.
  - Hole counts are the ones sellers most often state: 20 × 14, 24 × 18, 30 × 24 and 42 × 28. Sellers differ.
  - Ø1.0 mm plated holes in Ø1.8 mm round pads on both sides, 1.6 mm FR4 under green mask (as ProtoSupplies gives for its
    8 × 12 cm board).
  - An Ø2 mm mounting hole 2.5 mm from both edges in each corner, and the grid centred on the board.
  - Count and measure your board, and correct a value under the same id.
- **Not listed:** Vero stripboard (Vero Technologies publishes no dimensioned drawing; BusBoard's is the same 0.1" stripboard
  pattern).

Dimensions:

- **Outline:** `L` along X and `W` along Y (not the longer and shorter side: the quarter Perma-Proto's `L` is the shorter), `t`,
  and the corner `r` (square corners when omitted).
- **Grid:** the pitch `e`, and `x0`, `y0`, the centre of hole (0, 0) from the edges at x = 0 and y = 0.
- **Holes and copper:** the drill `d`, the round pad `D` (`pad`), the strip width `sw` (stripboard) and the mounting hole `dm`.

The attributes give the pattern (isolated pads, linked pads, strips, or breadboard strips and rails), the grid (columns × rows),
the hole count, the plating, whether copper is on one side or both, the material, the solder mask and the maker.

Each board has a layout, `prototypeBoardLayout(part)`:

- **Frame:** as the development boards': millimetres, the underside on z = 0 with the board's corner at the origin, seen from the
  component side. For a single-sided board that is the bare side, with the copper underneath; Roth's drawings show the copper
  side, so left and right are swapped. The board runs from x = 0 to `L` and from y = 0 to `W`.
- **Columns and rows:** columns are counted along +X and rows along +Y, both from 0. Hole (column, row) is at
  `point(column, row)` = (`x0` + column × `e`, `y0` + row × `e`), and `hole(column, row)` is the drilled hole there (undefined
  where the grid is empty, such as the Perma-Proto's middle channel, or off the grid).
- **Labels:** `columnLabels` and `rowLabels` are what the board prints, and each hole's `label` joins them. `holeByLabel('A1')`
  finds a hole by its label.
  - The Perma-Proto prints columns 1–N and rows A–J, so A1 is (0, 3), E1 is (0, 7), F1 is (0, 10) and J30 is (29, 14) on the
    half-sized board.
  - Its rails are rows 0 and 1 (`bottom +`, `bottom -`) and rows 16 and 17 (`top +`, `top -`), with hole labels such as
    `top + 5`.
  - The other boards print no labels.
- **`pads`:** the pad on each side (round or square, its size), null on a side without copper.
- **`traces`:** the copper between neighbouring holes, with its side and width: the stripboards' strips, the Perma-Proto's
  strips and rails, and the RE212's links.
- **`nets`:** the holes the traces connect, each with an `id` (`strip 3`, `strip 1A-E`, `rail top +`, `all pads`) and a `kind`.
  Each hole has its `net`, null for an isolated pad.
  - `prototypeBoardConnections(layout, traces)` gives the nets that remain when some traces are left out, which is how a cut
    strip or link is modelled.
- **`mountingHoles`:** centre, diameter, unplated.
- **Surfaces:** `outline`, `surface` (mask colour per side), `material` and `finish`.

The test checks:

- every hole on its grid, once, inside the outline with its pad, and found by its position and its label;
- every trace one pitch long between drilled holes;
- the nets equal to what the traces connect;
- the mounting holes clear of every hole;
- the attributes matching the layout;
- for the Perma-Protos, their strips, rails, labels and mounting-hole spacing;
- for the Roth cards, the drawing's grid and margins;
- for the BusBoards, their strips and mounting-hole pattern.

The preview (`@canfactory/part-geometry`) draws the board with every hole cut through it, the pads, strips and traces as 35 µm
copper, and the slab in its top surface's colour. Circles are drawn as octagons so that a 2318-hole board stays light.

The wires routed on a board and their guide prints are a [wire-guide design](wire-guide.md), which addresses holes by
`[column, row]` in this frame.

### Webcams and mounts

The **`webcam`** family (`webcams.ts`) holds webcams and the mounts they come with, so that holders and mounting points can be
designed around them: the EMEET PIXY (`emeet-pixy-camera`) and its folding monitor clip (`emeet-pixy-monitor-clip`). Both are STL
previews (`parts/webcams/`). Only the camera's size and its 1/4"-20 thread (ISO 1222) are published; the clip's every other value
is estimated from photographs and named in its SCAD file. [webcams.md](webcams.md) gives the sources, the clip's values with
their confidence and what to measure on a real clip. The test keeps the library, the SCAD files and the rendered STLs equal, and
checks that the camera's socket takes the clip's stud.

### Hookup wire

The **`hookup-wire`** family (`hookup-wires.ts`) holds solid-core wire for the wires routed on a prototype board and laid in a
printed guide. One part is one wire (gauge, insulation and maker), sold by the reel:

- **Alpha Wire 3051/1 (22 AWG) and 3050/1 (24 AWG):** solid tinned copper under a nominal 0.016" PVC wall.
  - Alpha's product pages give the conductor, the insulated diameter with its ± 0.002" tolerance, and UL AWM styles 1007
    (80 °C) and 1569 (105 °C), 300 V. The library lists 105 °C.
- **Generic 26 AWG solid PVC (UL 1007):** no maker draws it.
  - The conductor is ASTM B258's.
  - The insulation is drawn as Alpha's: the same 0.016" wall and ± 0.002", all `estimated`. Measure your reel.
- **Jonard 30 AWG Kynar wire-wrap wire:** solid silver-plated copper under a 0.005" Kynar wall, 0.020" (0.50 mm) overall.
  - Jonard gives no tolerance for these.
  - The conductor is ASTM B258's 30 AWG.

Dimensions:

- **`d`:** the conductor's diameter.
- **`D`:** the insulation's outer diameter, with its limits when the maker gives them. A guide's channel takes the `max`:
  `hookupWireChannelWidth(part, clearance)` is `D` max plus the clearance.
- **`t`:** the nominal insulation wall.

The attributes give the gauge (`awg`), the cross-section (`crossSection`, from ASTM B258), the conductor, the insulation
material, the temperature and voltage rating, the UL style and the maker. `hookupWireRating(part)` reads the gauge, the
cross-section and the temperature as numbers.

The test checks that `D` is about `d` plus two walls with its value inside its limits, that the conductor and the
cross-section match the gauge, and the channel width. The preview draws a 40 mm piece lying along X, its ends stripped for
5 mm, at the insulation's largest diameter.

## Measured dimensions

An object measured with the calibration workflow (the Calibration epic, #181: printed tag36h11 markers, photos, `cfcal`) enters
the library as an ordinary part, whose dimensions are `measured`. Nothing is uploaded and the web app runs no photogrammetry:
an agent commits the result, and `measured.test.ts` checks it. The owner's accuracy target applies (#181, question 9): ±0.3 mm
on features under 50 mm and ±0.5 % overall.

**`basis: 'measured'`** means *measured from a CanFactory calibration session*. Such a dimension has

- `source`: a source of `kind: 'calibration'` in `sources.ts`, whose `calibration` names the session (`sessionId`) and the
  bundle's three files (`session`, `report`, `mesh`, paths from the repository root);
- `uncertainty`: its ± in mm. Never tighter than the target for its length (`lengthToleranceMm`: 0.3 mm under 50 mm, else
  0.5 %), which is what the scale checks validate, nor than the tolerance of a `bbox-*` check it cites;
- `checks`: the ids of the session's `validation.checks` it rests on. Each must have **passed**. A check that failed or was
  `not_checked` never backs a measured value. **It must cite a passed direct dimension check**: `bbox-x`, `bbox-y` or
  `bbox-z`, the mesh's size along that axis against a reference measured independently (`cfcal validate --expect`), and its
  value must agree with what that check measured. Beside it, it cites the scale checks (`marker-edge-length-max`,
  `holdout-marker-distance`, `mesh-integrity`). **The scale checks alone never back a dimension read from a mesh**: they
  validate the frame's scale, not the mesh's surface. On #194's dense end-to-end run every scale check passed while the
  cleaned mesh was 4–5 mm oversize. A dimension no direct check covers (a clip's thickness inside the outline) stays
  `estimated`, with a source that says so. `measured.ts` refuses a measured dimension without a passed `bbox-*` check;
- `min` and `max`: `null`, unless a published tolerance exists as well. The uncertainty is not a tolerance of the part.

The parts page shows such a value as **Measured ±u**, with the session and the checks in its tooltip.

### The reconstruction bundle

What an agent commits, side by side in a `references/` directory next to the part (`parts/<directory>/references/`; for a
model, its existing `models/<id>/reference/`), all with one base name, usually the part id:

| File | What |
| --- | --- |
| `<name>.stl` | The validated mesh, in mm, byte for byte: its sha256 is the session's `reconstruction.mesh.sha256`. |
| `<name>.calibration.json` | The session, reduced: markers, cameras, images (their metadata; the photos are not committed), solution, reconstruction and validation, with the provenance and `extensions["cfcal.validate"]`. The per-image `observations` and every other extension (the bulky part) are dropped. It is still a valid `canfactory.calibration-session` ([calibration.md](calibration.md)). |
| `<name>.validation.md` | The report of `cfcal validate`, saying **PASS**. |

`cfcal bundle` writes it (tools/calibration/README.md, “cfcal bundle”), and only from a session whose verdict is PASS. Photos
are excluded by default. Commit one only when it shows something the numbers cannot, keep it small (a downscaled JPEG well
under 200 KB), and put it beside the bundle as `<name>.photo-<n>.jpg`.

### The handoff

1. **Reconstruct and validate** by following [calibration-workflow.md](calibration-workflow.md) (the `photo-reconstruction`
   skill is its index; `cfcal run` chains the steps): `apriltag-detection`, `camera-calibration`, `marker-reconstruction`,
   `dense-reconstruction`, then `reconstruction-validation` (`cfcal mesh-clean`, `cfcal validate -o`).
   Give `--expect` for every dimension measured independently (calipers, the maker's figure): those become the `bbox-*`
   checks, and only an axis whose `bbox-*` passed can give a measured dimension. Without `--expect` the report says
   **DIMENSIONS UNVERIFIED** and no dimension may be measured. Use the mesh only if the verdict is **PASS**, with no tolerance loosened.
2. **Bundle it:** `cfcal bundle <session> --name <part-id> --out parts/<directory>/references`.
3. **Add the source** to `sources.ts`: `kind: 'calibration'`, `url: null` (or the report's URL on GitHub), `accessed` the day
   it was validated, and `calibration: { sessionId, session, report, mesh }`.
4. **Make the editable SCAD** with the [`stl-to-scad` skill](../.claude/skills/stl-to-scad/SKILL.md), with the bundle's STL as
   the scanned reference. The SCAD is `parts/<directory>/<part-id>.scad`, its dimensions as named values. The STL beside it is
   rendered from it, as for every STL preview ([Previews](#previews)). Verify it against the bundle's STL. The mesh is in the
   session's world frame, so the SCAD places the part as the reconstruction did behind a switch
   (`RECONSTRUCTION_POSE`, default `false`), and `verify -D RECONSTRUCTION_POSE=true` compares the two.
5. **Add the part** with its measured dimensions: each one's `value` from the validated mesh or the check, its `uncertainty`,
   its `checks`, and its `source` the new calibration source. Name the session in `notes`.
6. `npm run check`. `measured.test.ts` reads the bundle and fails if a file is missing, the STL is not the one validated,
   the session is not reduced, any check failed, a required check is not `pass` (verdict not PASS), a cited check did not
   pass, or an uncertainty is tighter than the evidence.

**Worked example:** `packages/contracts/src/parts/fixtures/` is #186's `ring-seed-1` box, taken through these steps by
#192's tooling: `references/synthetic-box.*` (the bundle), `synthetic-box.scad` and its `VERIFICATION.md`, and
`synthetic-box.ts` (the source and the part). It is a test fixture, not listed in the library.

## Previews

Most parts are built from their dimensions by `partGeometry` (`packages/part-geometry`): simplified shapes, but every size is
the part's own. It is the only drawing of such a part: the parts library, the editor's reference objects and
`npm run check:assembly` all use it, so a new family needs one builder there and nothing in `parts/`. Draw it as closed solids
(the check casts rays through it), at the largest size a pocket must take, and as installed where that differs (a heat-set
insert at its hole's diameter). A part whose shape cannot be built that way, such as an everyday object, has an STL preview: a SCAD file under `parts/`
with the real dimensions as named values, and the STL beside it, rendered with
`openscad --backend Manifold --export-format binstl <file>.scad -o <file>.stl`. Render the STL again after changing the SCAD file;
for a reference object, `npm run check:assembly` fails until you do.

## Linking a model to the library

- **A setting that chooses a part**: set `part: { family, attribute }` on the enum control (see
  [adding-models.md](adding-models.md), “Real-world parts”). The plank connector's screw holes link each size to the screws of
  that thread: `part: { family: 'screw', attribute: 'thread' }`.
- **A setting that chooses one part** (a part id per option): `partControl` for the options and `partDefines` for the geometry;
  the cigarette case's magnet snap sizes its pockets from the chosen magnet (see [adding-models.md](adding-models.md)). A
  `part.filter` offers only the parts that match another setting: the litter shovel's inserts, nuts and screws follow its thread.
- **An object the model holds**: add it to `assembly.references` with `referencePart(poseId, partId)`, as the cigarette case
  does with the lighter; or, when it depends on the settings, return it from `linkedReferences`, as the case does with its magnets.

Either way the library lists the model under the part's “Used by” (`partUsage`).
- **A concept page** (not a model, e.g. the catio window insert, `#/concepts/catio/window-insert`): list the parts it uses in
  `packages/contracts/src/concepts.ts`; the library lists the page under “Used by” with `kind: 'concept'`.

## Where to buy

A part can link to shops: add a curated offer for it to `packages/contracts/src/parts/offers.ts` (an Amazon ASIN or an
Awin advertiser's product, one row per market, with the pieces per pack). Without one, the part links to a search of the
visitor's Amazon for its designation. See [affiliate-offers.md](affiliate-offers.md).

### Compact adhesive heatsinks

The **`heatsink`** family (`heatsinks.ts`) contains Seeed's XIAO-specific
10 × 10 mm sink and Same Sky's HSB02-101007 dimensional alternative. `W`, `L`
and `H` exclude thermal adhesive. Seeed publishes the footprint but **not the
height**: the 10 mm height is explicitly estimated. Same Sky's drawing supplies
10 × 10 × 7 mm with ±0.38 mm general tolerance. Never silently promote an
estimated dimension into a manufacturer value.

The procedural preview (which `npm run check:assembly` also uses) has a centred XY
frame, adhesive face at Z=0, fins towards +Z, using tolerance maxima. Fin/base
shapes are illustrative, not thermal simulation geometry. A library instance
means **one sink**, even when its SKU is a two-piece retail pack. The XIAO
housing rotates the sink under the PCB, moves it with the camera stack and
raises the housing automatically for height, adhesive and an air gap. Its
extra-height parameter accommodates measured variation; no fan parts remain.
