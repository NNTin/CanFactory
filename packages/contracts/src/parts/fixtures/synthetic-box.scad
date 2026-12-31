// Synthetic calibration box (test fixture): the 60 x 45 x 50 mm box proxy of cfcal synth's ring scene, seed 1, reconstructed
// from its reconstruction bundle (references/synthetic-box.*: validated, PASS) with the stl-to-scad skill. A test fixture of
// the measured-dimension contract (docs/adding-parts.md, "Measured dimensions"); not a library part.

// Measured (references/synthetic-box.validation.md: bbox-x, bbox-y, bbox-z passed), mm.
WIDTH = 60;     // x, the longer horizontal side, +-0.3
THICKNESS = 45; // y, +-0.3
HEIGHT = 50;    // z, +-0.25

// The placement the reconstruction found, in the session's world frame: the upright box turned about world z
// (extensions["cfcal.validate"].bbox.turnDeg), centred on the mesh's bounding box. Only for `verify -D RECONSTRUCTION_POSE=true`
// against references/synthetic-box.stl; the library draws the part upright, centred, on z = 0.
RECONSTRUCTION_POSE = false;
TURN_DEG = 131.2923;
CENTRE = [93.89445, 172.59715, 0];

module part() { translate([-WIDTH / 2, -THICKNESS / 2, 0]) cube([WIDTH, THICKNESS, HEIGHT]); }

if (RECONSTRUCTION_POSE) translate(CENTRE) rotate([0, 0, TURN_DEG]) part();
else part();
