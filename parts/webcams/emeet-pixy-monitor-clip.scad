// EMEET PIXY monitor clip: the folding base the PIXY webcam screws onto, the parts library's `emeet-pixy-monitor-clip`
// (packages/contracts/src/parts/webcams.ts, which lists the same dimensions with their sources; a test keeps them equal).
// It is drawn so that holders and mounting points can be designed around it, so its outside and the parts that touch the
// camera, a monitor or a printed holder are modelled: the top frame, the 1/4"-20 stud on its plate, the front flap on its
// knuckle hinge and the rear leg on its hinge. The parts library loads emeet-pixy-monitor-clip.stl, which is this file
// rendered (see docs/adding-parts.md); render it again after any change here.
//
// EMEET publishes no drawing of the clip and no dimension of it. Only the stud is certain (EMEET: “the universal 1/4"
// threaded hole at the bottom” of the camera; ISO 1222's 1/4"-20 UNC tripod screw). Every other value below is ESTIMATED
// from EMEET's and Amazon's product photographs, scaled by the camera's published height (73.74 mm), the camera's
// cylinder seen beside the clip and the stud's 6.35 mm (docs/webcams.md, “How the clip was measured”). Expect about ±2 mm on
// the outside dimensions and more on the inner details. Measure your clip and correct the values here and in webcams.ts
// under the same names; docs/webcams.md lists what to measure.
//
// Frame: millimetres, Z up, folded flat as it lies on a desk, its underside on z = 0. The stud's axis is the Z axis.
// +Y is the front, the side the camera looks to, where the flap hangs over a monitor's bezel; the width runs along X,
// along the monitor's top edge. Folded, the leg lies under the top frame and the flap hangs in front of both, so the
// clip is one block STACK_H thick. On a monitor the top frame rests on the monitor's top edge, the flap hangs down its
// front and the leg swings down its back (LEG_ANGLE = 90 or more for a thicker monitor).

$fn = 48;

// --- Standard: the camera screw (ISO 1222, 1/4"-20 UNC) ---
STUD_D = 6.35;          // major diameter, drawn plain at its nominal size (no thread)

// --- Estimated: the outline (folded) ---
WIDTH = 34;             // across X, along the monitor's edge
DEPTH = 39;             // front to back (Y), over the flap
STACK_H = 12.5;         // folded thickness, the flap's height: the flap reaches the desk beside the folded leg
CORNER_R = 2;           // the frame's corners in plan

// --- Estimated: the top frame (the camera's seat) ---
TOP_T = 5;              // the frame's thickness; its top (z = STACK_H) is where the camera's underside rests
STUD_FROM_FRONT = 16;   // the stud's axis from the flap's front face
STUD_L = 4.5;           // how far the stud stands above the frame's top
PLATE_W = 20;           // the metal plate the stud stands on, across X
PLATE_L = 16;           // along Y
PLATE_T = 1.5;          // its thickness
PLATE_DROP = 0.5;       // its top below the frame's top (it sits in a stepped recess)
WINDOW_W = 16;          // the opening through the frame under and behind the plate, across X
WINDOW_BACK = 4;        // the frame's rim behind the opening
HEAD_D = 10;            // the stud's head under the plate, inside the opening
HEAD_T = 2;

// --- Estimated: the front flap and its hinge ---
FLAP_T = 6.5;           // the flap's thickness (Y)
FLAP_ANGLE = 0;         // 0: hanging straight down; positive swings its foot forward (away from a monitor)
FLAP_EDGE_R = 1.5;      // its rounded edges (seen from the side)
KNUCKLE_W = 19;         // the top frame's knuckle in the notch at the flap's top centre, across X
KNUCKLE_D = TOP_T;      // its diameter
PIN_D = 2;              // the hinge pins (both hinges)
HINGE_GAP = 0.3;        // between moving parts

// --- Estimated: the rear leg and its hinge ---
LEG_T = 5;              // the leg's thickness
LEG_ANGLE = 0;          // 0: folded under the top frame; 90: hanging straight down behind a monitor
CHEEK_T = 2;            // the frame's two cheeks at the back that carry the leg's pin, outside the leg
RAIL_W = 5;             // the leg's side rails
FOOT_L = 9;             // the solid foot at the leg's free end (rounded)
LEG_WINDOW_FROM_PIVOT = 6; // the leg's opening starts this far from the pivot

// --- Derived ---
Y_FRONT = STUD_FROM_FRONT;                     // the flap's front face
Y_BACK = Y_FRONT - DEPTH;                      // the back of the frame
FLAP_AXIS = [Y_FRONT - FLAP_T / 2, STACK_H - TOP_T / 2];
LEG_R = LEG_T / 2;
LEG_AXIS = [Y_BACK + LEG_R, LEG_R];
LEG_W = WIDTH - 2 * (CHEEK_T + HINGE_GAP);
LEG_L = (Y_FRONT - FLAP_T - HINGE_GAP) - LEG_AXIS[0];  // pivot to the foot's end, stopping short of the flap
TOP_Z0 = STACK_H - TOP_T;
PLATE_Z0 = STACK_H - PLATE_DROP - PLATE_T;
FRAME_FRONT = Y_FRONT - FLAP_T - HINGE_GAP;    // the frame's front edge, behind the flap (the knuckle reaches past it)

assert(TOP_T + LEG_T < STACK_H, "the folded leg must fit under the top frame");
assert(PLATE_L / 2 < FRAME_FRONT, "the plate must lie inside the frame");

module rounded_plan(x0, x1, y0, y1, r) {
  hull() for (x = [x0 + r, x1 - r], y = [y0 + r, y1 - r]) translate([x, y]) circle(r);
}

// A cylinder along X from x0 to x1 through (y, z).
module x_cylinder(x0, x1, y, z, d) {
  translate([x0, y, z]) rotate([0, 90, 0]) cylinder(h = x1 - x0, d = d);
}

module top_frame() {
  difference() {
    union() {
      translate([0, 0, TOP_Z0]) linear_extrude(TOP_T)
        rounded_plan(-WIDTH / 2, WIDTH / 2, Y_BACK, FRAME_FRONT, CORNER_R);
      // the knuckle and the web that joins it to the frame
      x_cylinder(-KNUCKLE_W / 2, KNUCKLE_W / 2, FLAP_AXIS[0], FLAP_AXIS[1], KNUCKLE_D);
      translate([-KNUCKLE_W / 2, FRAME_FRONT - 0.01, TOP_Z0]) cube([KNUCKLE_W, FLAP_AXIS[0] - FRAME_FRONT, TOP_T]);
      // the two cheeks at the back, down to the leg's pivot
      for (side = [-1, 1]) hull() {
        translate([side * (WIDTH / 2 - CHEEK_T / 2) - CHEEK_T / 2, Y_BACK + CORNER_R, TOP_Z0]) cube([CHEEK_T, 2 * LEG_R, 0.01]);
        translate([side * (WIDTH / 2 - CHEEK_T / 2) - CHEEK_T / 2, Y_BACK, TOP_Z0]) cube([CHEEK_T, 2 * LEG_R, 0.01]);
        x_cylinder(side * (WIDTH / 2 - CHEEK_T / 2) - CHEEK_T / 2, side * (WIDTH / 2 - CHEEK_T / 2) + CHEEK_T / 2, LEG_AXIS[0], LEG_AXIS[1], LEG_T);
      }
    }
    // the stepped recess the plate lies in, and the opening through the frame under and behind it
    translate([-PLATE_W / 2 - HINGE_GAP, Y_BACK + WINDOW_BACK, PLATE_Z0]) cube([PLATE_W + 2 * HINGE_GAP, PLATE_L / 2 - (Y_BACK + WINDOW_BACK), STACK_H]);
    translate([-WINDOW_W / 2, Y_BACK + WINDOW_BACK, TOP_Z0 - 1]) cube([WINDOW_W, PLATE_L / 2 - (Y_BACK + WINDOW_BACK), TOP_T + 2]);
  }
}

// The plate lies on the recess's ledges, the stud stands up through the camera's seat and its head hangs under the plate.
module stud_plate() {
  translate([-PLATE_W / 2, -PLATE_L / 2, PLATE_Z0]) cube([PLATE_W, PLATE_L, PLATE_T]);
  translate([0, 0, PLATE_Z0 + PLATE_T - 0.01]) cylinder(h = STACK_H + STUD_L - 0.5 - (PLATE_Z0 + PLATE_T - 0.01), d = STUD_D);
  translate([0, 0, STACK_H + STUD_L - 0.5]) cylinder(h = 0.5, d1 = STUD_D, d2 = STUD_D - 1);  // its chamfered tip
  translate([0, 0, PLATE_Z0 - HEAD_T]) cylinder(h = HEAD_T + 0.01, d = HEAD_D);
}

// The flap, hanging from its pin: a block the full width, its top level with the camera's seat and its edges rounded,
// notched at the top for the knuckle.
module flap() {
  translate([0, FLAP_AXIS[0], FLAP_AXIS[1]]) rotate([-FLAP_ANGLE, 0, 0]) translate([0, -FLAP_AXIS[0], -FLAP_AXIS[1]])
    difference() {
      hull() for (y = [Y_FRONT - FLAP_T + FLAP_EDGE_R, Y_FRONT - FLAP_EDGE_R], z = [FLAP_EDGE_R, STACK_H - FLAP_EDGE_R])
        x_cylinder(-WIDTH / 2, WIDTH / 2, y, z, 2 * FLAP_EDGE_R);
      // the notch the knuckle turns in
      translate([-KNUCKLE_W / 2 - HINGE_GAP, Y_FRONT - FLAP_T - 1, FLAP_AXIS[1] - KNUCKLE_D / 2 - HINGE_GAP]) cube([KNUCKLE_W + 2 * HINGE_GAP, FLAP_T + 2, STACK_H]);
    }
}

// The leg: two rails joined at the pivot and by the rounded foot, with an opening between them.
module leg() {
  translate([0, LEG_AXIS[0], LEG_AXIS[1]]) rotate([-LEG_ANGLE, 0, 0])
    difference() {
      hull() {
        x_cylinder(-LEG_W / 2, LEG_W / 2, 0, 0, LEG_T);
        x_cylinder(-LEG_W / 2, LEG_W / 2, LEG_L - LEG_R, 0, LEG_T);
      }
      translate([-LEG_W / 2 + RAIL_W, LEG_WINDOW_FROM_PIVOT, -LEG_T]) cube([LEG_W - 2 * RAIL_W, LEG_L - FOOT_L - LEG_WINDOW_FROM_PIVOT, 2 * LEG_T]);
    }
}

// The pins: through the cheeks and the leg, and through the flap and the knuckle.
module pins() {
  x_cylinder(-WIDTH / 2, WIDTH / 2, LEG_AXIS[0], LEG_AXIS[1], PIN_D);
  x_cylinder(-WIDTH / 2, WIDTH / 2, FLAP_AXIS[0], FLAP_AXIS[1], PIN_D);
}

union() {
  top_frame();
  stud_plate();
  flap();
  leg();
  pins();
}
