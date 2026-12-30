# Webcams and mounts

The **`webcam`** family (`packages/contracts/src/parts/webcams.ts`) holds webcams and the mounts they come with, so that
printed holders and mounting points can be designed around them. Each part is an STL preview: a SCAD model under
`parts/webcams/` with every dimension as a named value, rendered beside it (see [adding-parts.md](adding-parts.md#previews)).

It starts with the **EMEET PIXY** (dual-camera 4K PTZ webcam, EMDXBB-LD) as two parts:

- **`emeet-pixy-camera`**: the camera, simplified but recognisable, at EMEET's published size, with its 1/4"-20 socket and
  USB-C port where they are.
- **`emeet-pixy-monitor-clip`**: the folding base it ships with. This is the part to design against: its seat, stud,
  hinges, flap and leg are modelled as accurately as the sources allow, and every value can be corrected by name.

Not to be confused with the **PIXY Wireless** (78.5 × 78.5 × 128 mm, 440 g), a different, larger camera.

## Sources

No 3D model of the PIXY or its clip could be found. Web searches covered Printables, MakerWorld, Thingiverse, Cults3D, Thangs,
GrabCAD and STLFinder; the "Pixy" models there are for the unrelated CMUcam5 Pixy, and the sites' own searches sit behind bot
checks. EMEET publishes no drawing of either part, and no FCC filing with external photographs could be found. The user manual
could not be read (EMEET's page loads it in the browser, and the mirrors block automated reads). What there is:

| Source | What it gives |
| --- | --- |
| [EMEET's product page](https://emeet.com/products/emeet-pixy) | “Dimension (W x H x D) 54.03\*53.07\*73.74mm”, “Weight 120±5g”, “1/4" Threaded Hole”; gallery: “the universal 1/4" threaded hole at the bottom” |
| ISO 1222 (tripod connections) | the 1/4"-20 UNC camera screw: 6.35 mm major diameter, 20 threads per inch |
| [Digital Camera World's review](https://www.digitalcameraworld.com/tech/webcams/emeet-pixy-dual-camera-ptz-4k-webcam-review-keeps-you-in-the-picture-at-all-times) | 120 g, 198 g on its stand: the clip weighs about 78 g |
| EMEET's and Amazon's product photographs | the shapes, and every other value (below) |

Many shops and reviews list the PIXY as **56 × 43 × 22 mm**. That is EMEET's figure for the **Piko Dual**, copied over. EMEET's
own 54.03 × 53.07 × 73.74 mm is used. The photographs show that 73.74 mm is the height, not the depth as EMEET's “W x H x D”
order suggests: scaled to that height, the front and side views measure 52.8 and 51.6 mm, within 3 % of EMEET's width and depth.

## How the clip was measured

There is no published dimension of the clip, so its values were read off photographs:

- **Scale:** EMEET's front, side and back photographs of the camera scaled to its 73.74 mm height (about 14 px/mm). This gives the camera's
  round base, about 50 mm across. The USB-C opening measures 9.5 × 3.6 mm at that scale, the size of a USB-C port's opening,
  which confirms it.
- **Front face:** EMEET's main photograph (the camera on its unfolded clip) gives the clip's front face against the camera's base,
  together with the flap's height and its knuckle.
- **Side face and top:** the photograph of the folded clip beside the camera gives the side face, the top frame, the opening, the plate and the stud
  against the 6.35 mm stud and the camera's base, both faces seen at about 40°.
- **Shape:** how the parts fold and hinge, from the photographs of the clip on a monitor.

The results agree between photographs to about ±2 mm on the outside. The clip's volume as modelled (9.7 cm³) would weigh
about 64 g in die-cast zinc. Add the steel plate and stud and this is close to the 78 g the clip weighs, so the outside is not far off.

### The clip as modelled

Frame of the SCAD model: folded flat as it lies on a desk, the underside on z = 0, the stud's axis on the Z axis, +Y towards
the front (where the lenses look and the flap hangs), X along the monitor's edge.

| Value | SCAD name | mm | Basis | Confidence |
| --- | --- | --- | --- | --- |
| Stud thread | `STUD_D` | 6.35 (1/4"-20 UNC) | standard (ISO 1222, EMEET) | certain |
| Width | `WIDTH` | 34 | estimated | ±2 |
| Depth over the flap | `DEPTH` | 39 | estimated | ±3 |
| Folded thickness (the camera's seat) | `STACK_H` | 12.5 | estimated | ±1.5 |
| Stud above the seat | `STUD_L` | 4.5 | estimated | ±1 |
| Stud's axis from the front face | `STUD_FROM_FRONT` | 16 | estimated | ±3: low |
| Top frame thickness | `TOP_T` | 5 | estimated | ±1 |
| Stud plate, across × front to back × thick | `PLATE_W`, `PLATE_L`, `PLATE_T` | 20 × 16 × 1.5 | estimated | ±2: low |
| Plate's top below the seat | `PLATE_DROP` | 0.5 | estimated | low |
| Opening through the frame, width / rim behind it | `WINDOW_W`, `WINDOW_BACK` | 16 / 4 | estimated | low |
| Front flap thickness | `FLAP_T` | 6.5 | estimated | ±1.5 |
| Front hinge knuckle width / diameter | `KNUCKLE_W`, `KNUCKLE_D` | 19 / 5 | estimated | ±2 |
| Rear leg thickness | `LEG_T` | 5 | estimated | ±1.5 |
| Leg's rails / solid foot | `RAIL_W`, `FOOT_L` | 5 / 9 | estimated | low |
| Cheeks carrying the leg's pin | `CHEEK_T` | 2 | estimated | low |
| Hinge pins | `PIN_D` | 2 | estimated | low |
| Leg / flap angle | `LEG_ANGLE`, `FLAP_ANGLE` | 0 / 0 (folded) | pose | set 90 for the leg down a monitor's back |

The camera's own values (round base Ø 50.2 mm, socket 6 mm deep, the head, arm and lenses) are estimated the same way. Only its
overall size and thread are EMEET's.

### Not known

- whether the stud plate slides along its recess (it sits in a stepped recess with the opening behind it, as if it could);
- the hinges' friction and their range;
- the flap's inner face (flat or with a pad);
- whether the leg's opening goes through;
- rubber pads under the leg or the flap.

## Measure your clip

Calipers on a real clip, folded, settle the estimates. Correct the value in `parts/webcams/emeet-pixy-monitor-clip.scad` and
`webcams.ts` under the same name, and render the STL again (`npm run stl-scad -- render parts/webcams/emeet-pixy-monitor-clip.scad
-o parts/webcams/emeet-pixy-monitor-clip.stl`); the test keeps the three equal. In order of importance for a holder:

1. **Width** across the flap and **depth** front to back over the flap (`WIDTH`, `DEPTH`).
2. **Folded thickness**: desk to the seat the camera rests on (`STACK_H`).
3. **Stud**: its protrusion above the seat (`STUD_L`), and its axis from the flap's front face and from one side (`STUD_FROM_FRONT`;
   is it centred across?). Check that it is 1/4"-20.
4. **Stud plate**: its size and how far it sits below the seat (`PLATE_W`, `PLATE_L`, `PLATE_T`, `PLATE_DROP`), and whether it slides.
5. **Top frame**: its thickness at the side (`TOP_T`), and the opening's width and its rim at the back (`WINDOW_W`, `WINDOW_BACK`).
6. **Front flap**: its thickness and its height below the top frame (`FLAP_T`, `STACK_H − TOP_T`), and the knuckle's width and
   diameter (`KNUCKLE_W`, `KNUCKLE_D`).
7. **Rear leg**: its thickness, its width, its length from the pin to its end, its rails and its foot (`LEG_T`, `RAIL_W`, `FOOT_L`).
   Measure also the cheeks (`CHEEK_T`) and where the pin sits, from the back and from the desk.
8. **Largest monitor**: the thickest monitor it grips, between the flap's inner face and the leg at its widest opening.
9. **Corner radius** in plan (`CORNER_R`) and the weight (about 78 g).
