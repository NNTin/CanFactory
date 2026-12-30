// EMEET PIXY webcam (dual-camera 4K PTZ), the parts library's `emeet-pixy-camera` (packages/contracts/src/parts/webcams.ts,
// which lists the same dimensions with their sources; a test keeps them equal). A simplified but recognisable body: the
// round pan base, the arm and the tilting head with its two lenses, at EMEET's published size, with the parts that
// matter to a holder exactly where they are: the 1/4"-20 socket in the middle of the underside, which screws onto the
// monitor clip's stud (emeet-pixy-monitor-clip.scad), and the USB-C port at the back. The parts library loads
// emeet-pixy-camera.stl, which is this file rendered (see docs/adding-parts.md); render it again after any change here.
//
// Overall size: EMEET's product page, “Dimension (W x H x D) 54.03*53.07*73.74mm”; the photographs show the 73.74 mm is
// the height and the 54.03 mm the width over the tilt motor's caps. (The 56 x 43 x 22 mm many shops list is the Piko
// Dual's.) The thread is EMEET's “universal 1/4" threaded hole at the bottom”, ISO 1222's 1/4"-20 UNC. Everything else is
// ESTIMATED from EMEET's front, side and back photographs scaled to that height (about 14 px/mm), docs/webcams.md; it is
// close enough to show the camera on its clip and to keep a holder clear of it, not for a fitted pocket.
//
// Frame: millimetres, Z up, the underside on z = 0, the socket's axis on the Z axis. +Y is where the lenses look (the
// front); the width runs along X. Pan and tilt at their centred position.

$fn = 64;

// --- Manufacturer (EMEET) ---
WIDTH = 54.03;          // over the head's tilt caps (X)
DEPTH = 53.07;          // from the arm's back to the lenses (Y)
HEIGHT = 73.74;         // underside to the top of the head

// --- Standard: the socket (ISO 1222, 1/4"-20 UNC) ---
SOCKET_D = 6.35;        // drawn at the thread's major diameter, so that a stud drawn at its nominal size fits

// --- Estimated from photographs ---
SOCKET_DEPTH = 6;       // usual for a webcam's tripod socket
SOCKET_RING_D = 10;     // the metal insert round it, flush with the underside
BASE_D = 50.2;          // the round base (the pan motor's housing)
BASE_H = 24.8;          // to the groove under the turntable
BASE_FLAT_D = 40;       // the flat ring it stands on
BASE_ROUND_H = 9;       // the height of the rounding into that ring
PAN_D = 48.2;           // the turntable on top of the base
PAN_TOP = 30.8;         // its top
PAN_CHAMFER = 1.5;
ARM_W = 22.8;           // the arm, across X
ARM_T = 6.7;            // its thickness (Y), a post at the back
ARM_BACK = 25.1;        // its back face behind the axis
HEAD_Z0 = 46.2;         // the head's underside (at centred tilt)
HEAD_BODY_W = 42.9;     // the head between its tilt caps
HEAD_BACK = 18.8;       // the head's back behind the axis
HEAD_R = 9;             // its rounded edges seen from the side
HEAD_PLAN_R = 5;        // and seen from above
CAP_D = 23.6;           // the tilt motor's caps on each side
CAP_Y = 9.8;            // their centre in front of the axis
CAP_Z = 61;             // and their height: the tilt axis
REAR_CAP_D = 25.4;      // the arm's round cap on the back of the head
REAR_CAP_T = 2.6;       // how far it stands behind the arm's back
LENS_SPACING = 14.1;    // between the two lenses
LENS_Z = 60.4;
LENS_RING_D = 8.9;
FACE_W = 37;            // the dark lens window on the front, a stadium
FACE_H = 22;
USB_W = 9.5;            // the USB-C port's opening at the back
USB_H = 3.6;
USB_Z = 13.9;

// --- Derived ---
FRONT = DEPTH - (ARM_BACK + REAR_CAP_T);       // the lenses in front of the axis
CAP_T = (WIDTH - HEAD_BODY_W) / 2;

module rounded_rect(x0, x1, y0, y1, r) {
  hull() for (x = [x0 + r, x1 - r], y = [y0 + r, y1 - r]) translate([x, y]) circle(r);
}

// The head's body: its side profile (a rounded rectangle, HEAD_R) along X, cut to its plan (rounded at HEAD_PLAN_R).
module head_body() {
  intersection() {
    rotate([90, 0, 90]) translate([0, 0, -HEAD_BODY_W / 2]) linear_extrude(HEAD_BODY_W) rounded_rect(-HEAD_BACK, FRONT, HEAD_Z0, HEIGHT, HEAD_R);
    translate([0, 0, HEAD_Z0 - 1]) linear_extrude(HEIGHT - HEAD_Z0 + 2) rounded_rect(-HEAD_BODY_W / 2, HEAD_BODY_W / 2, -HEAD_BACK, FRONT, HEAD_PLAN_R);
  }
}

// Base and turntable, one revolved profile: the flat ring, the rounding up to the full diameter, the groove, the turntable.
module base() {
  rotate_extrude() polygon(concat(
    [[0, 0], [BASE_FLAT_D / 2, 0]],
    [for (a = [10 : 10 : 90]) [BASE_FLAT_D / 2 + (BASE_D - BASE_FLAT_D) / 2 * sin(a), BASE_ROUND_H * (1 - cos(a))]],
    [[BASE_D / 2, BASE_H - 0.6], [BASE_D / 2 - 0.6, BASE_H], [PAN_D / 2, BASE_H + 0.3], [PAN_D / 2, PAN_TOP - PAN_CHAMFER],
     [PAN_D / 2 - PAN_CHAMFER, PAN_TOP], [0, PAN_TOP]]));
}

module arm() {
  // the post, rising from the turntable's back into the cap on the head's back, with a fillet onto the turntable
  translate([-ARM_W / 2, -ARM_BACK, PAN_TOP - 0.5]) cube([ARM_W, ARM_T, CAP_Z - PAN_TOP + 0.5]);
  hull() {
    translate([-ARM_W / 2, -ARM_BACK, PAN_TOP - 0.5]) cube([ARM_W, ARM_T + 6, 0.3]);  // its edge below the top, not on it
    translate([-ARM_W / 2, -ARM_BACK, PAN_TOP - 0.5]) cube([ARM_W, ARM_T, 6]);
  }
  // its round cap on the back of the head
  translate([0, -ARM_BACK - REAR_CAP_T, CAP_Z]) rotate([-90, 0, 0]) cylinder(h = REAR_CAP_T + ARM_T, d = REAR_CAP_D);
}

module head() {
  difference() {
    union() {
      head_body();
      for (x0 = [HEAD_BODY_W / 2 - 0.5, -WIDTH / 2]) translate([x0, CAP_Y, CAP_Z]) rotate([0, 90, 0]) cylinder(h = CAP_T + 0.5, d = CAP_D);
    }
    // the lens window, a shallow stadium on the front, and the two lenses in it
    translate([0, FRONT, LENS_Z]) rotate([90, 0, 0]) {
      translate([0, 0, -0.01]) linear_extrude(1) hull() for (x = [-1, 1]) translate([x * (FACE_W - FACE_H) / 2, 0]) circle(d = FACE_H);
      for (x = [-1, 1]) translate([x * LENS_SPACING / 2, 0, -0.01]) cylinder(h = 2.5, d = LENS_RING_D);
    }
  }
}

difference() {
  union() { base(); arm(); head(); }
  // the 1/4"-20 socket and its insert's ring
  translate([0, 0, -0.01]) cylinder(h = SOCKET_DEPTH + 0.01, d = SOCKET_D);
  translate([0, 0, -0.01]) cylinder(h = 0.3, d = SOCKET_RING_D);
  // the USB-C port at the back
  translate([0, -BASE_D / 2 + 2.5, USB_Z]) rotate([90, 0, 0]) linear_extrude(4) hull() for (x = [-1, 1]) translate([x * (USB_W - USB_H) / 2, 0]) circle(d = USB_H);
}
