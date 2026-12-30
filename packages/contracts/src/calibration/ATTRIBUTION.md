# Calibration: third-party data

## The tag36h11 codebook (`tag36h11.ts`)

The 587 tag36h11 codes and the family's bit layout (`bit_x`, `bit_y`, `width_at_border = 8`, `total_width = 10`) are copied
from [`tag36h11.c`](https://github.com/AprilRobotics/apriltag/blob/8948f956fe271014948eeb87f7f9bbc25646fd0a/tag36h11.c) of
[AprilRobotics/apriltag](https://github.com/AprilRobotics/apriltag), commit `8948f956fe271014948eeb87f7f9bbc25646fd0a`
(file SHA-256 `38ff6e308067eb32ccf624e9cc5e7a75b45ad82b3cf9f80980cb86ebaa88512b`).

> Copyright (C) 2013-2016, The Regents of The University of Michigan. All rights reserved.
> This software was developed in the APRIL Robotics Lab under the direction of Edwin Olson, ebolson@umich.edu.

Licensed under the **BSD 2-Clause License**: [LICENSE-AprilTag.txt](LICENSE-AprilTag.txt). Only the data table and the cell
layout are used; the detector is not part of CanFactory. Printed sheets and SVGs that CanFactory generates are renderings of
these codes; the licence asks redistributions in binary form to reproduce the notice in their documentation, which this file
and the page's credit line do.

## Golden test images (`fixtures/tag36h11/*.png`)

`tag36_11_00000.png`, `…00001`, `…00007`, `…00042`, `…00300` and `…00586` are unmodified copies of the official renders in
[AprilRobotics/apriltag-imgs](https://github.com/AprilRobotics/apriltag-imgs/tree/f3fd9a7add5bfd82a886fc65240fdb8e3c9ac5a1/tag36h11),
commit `f3fd9a7add5bfd82a886fc65240fdb8e3c9ac5a1`, Copyright (c) 2013-2016, The Regents of The University of Michigan,
BSD 2-Clause License: [fixtures/tag36h11/LICENSE-apriltag-imgs.txt](fixtures/tag36h11/LICENSE-apriltag-imgs.txt). They are
used only by `tag36h11.test.ts`.

"AprilTag" is the name of the University of Michigan's fiducial system; CanFactory is not affiliated with the APRIL lab.
