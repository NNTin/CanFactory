import type { Part, PartFamily } from './schema.ts';
import { measured } from './sources.ts';

/**
 * Webcams and the mounts they come with, so that holders and mounting points can be designed around them. Each part has a
 * SCAD model with its dimensions as named values and that file rendered as an STL beside it (`partAssetPath`), like the
 * everyday objects. The EMEET PIXY's clip is the part to design against; the camera is drawn simplified at its published size
 * with its socket where it is. See docs/webcams.md, which also lists what to measure on a real clip.
 */
export const webcamFamily: PartFamily = {
  id: 'webcam', title: 'Webcams and mounts',
  description: 'Webcams and their monitor clips, modelled so that printed holders and mounting points fit them: the published size, the 1/4"-20 tripod thread, and the clip’s seat, hinges and leg, with estimated values marked as such.',
  attributes: [{ key: 'kind', label: 'Kind' }, { key: 'manufacturer', label: 'Manufacturer' }, { key: 'mount', label: 'Mount' }],
  dimensions: [
    { key: 'width', label: 'Width (X)', symbol: 'W', required: true },
    { key: 'depth', label: 'Depth, front to back (Y)', symbol: 'D', required: true },
    { key: 'height', label: 'Height (Z)', symbol: 'H', required: true },
    { key: 'thread', label: 'Tripod thread, major diameter (1/4"-20 UNC)', symbol: 'd', required: true },
    { key: 'baseDiameter', label: 'Round base', symbol: 'Dc', required: false },
    { key: 'socketDepth', label: 'Socket depth', symbol: 'ts', required: false },
    { key: 'seatHeight', label: 'Folded thickness: the seat the camera rests on', symbol: 'h', required: false },
    { key: 'studLength', label: 'Stud above the seat', symbol: 'l', required: false },
    { key: 'studFromFront', label: 'Stud axis from the front face', symbol: 'e', required: false },
    { key: 'topThickness', label: 'Top frame thickness', symbol: 't', required: false },
    { key: 'plateWidth', label: 'Stud plate, across', symbol: 'a', required: false },
    { key: 'plateLength', label: 'Stud plate, front to back', symbol: 'b', required: false },
    { key: 'flapThickness', label: 'Front flap thickness', symbol: 'tf', required: false },
    { key: 'knuckleWidth', label: 'Front hinge knuckle width', symbol: 'k', required: false },
    { key: 'legThickness', label: 'Rear leg thickness', symbol: 'tl', required: false },
  ],
};

const emeet = measured('manufacturer', 'emeet-pixy-product');
const thread = measured('standard', 'iso-1222');
const estimated = measured('estimated', 'canfactory-pixy-estimate');

export const webcamParts: Part[] = [
  {
    id: 'emeet-pixy-camera', family: 'webcam', title: 'EMEET PIXY dual-camera 4K PTZ webcam', designation: 'EMEET PIXY', aliases: ['EMDXBB-LD'],
    description: 'EMEET’s pan-and-tilt streaming webcam with two lenses (a 4K imaging camera and an AI tracking camera): a round pan base, an arm at the back and a tilting head, 54 × 53 × 74 mm. It screws onto its monitor clip, or any tripod, by the 1/4"-20 socket in the middle of its underside; USB-C at the back.',
    standard: null, product: { manufacturer: 'EMEET', sku: 'EMDXBB-LD', url: 'https://emeet.com/products/emeet-pixy' },
    attributes: { kind: 'webcam', manufacturer: 'EMEET', mount: '1/4"-20 UNC socket' },
    dimensions: {
      width: emeet(54.03), depth: emeet(53.07), height: emeet(73.74), thread: thread(6.35),
      baseDiameter: estimated(50.2), socketDepth: estimated(6),
    },
    sources: ['emeet-pixy-product', 'iso-1222', 'canfactory-pixy-estimate', 'digitalcameraworld-emeet-pixy'],
    notes: 'The size and the 1/4" thread are EMEET’s (the 56 × 43 × 22 mm many shops list is the Piko Dual’s; the PIXY Wireless is a larger, different camera). Width is over the tilt motor’s caps; depth from the arm’s back to the lenses. The shape is simplified from EMEET’s photographs (pan base, arm, head with two lenses, USB-C) and drawn at centred pan and tilt; the socket’s depth is the usual 6 mm, not published. 118–120 g (EMEET), 198 g on its clip (Digital Camera World).',
    preview: { kind: 'stl', path: 'parts/webcams/emeet-pixy-camera.stl' },
  },
  {
    id: 'emeet-pixy-monitor-clip', family: 'webcam', title: 'EMEET PIXY monitor clip (base)', designation: 'EMEET PIXY monitor clip', aliases: ['EMEET PIXY base'],
    description: 'The folding base the EMEET PIXY ships with: a top frame the camera sits on with a 1/4"-20 stud on a metal plate, a front flap on a knuckle hinge that hangs over a monitor’s bezel and a windowed leg that swings down its back; folded, a block about 34 × 39 × 12.5 mm. Drawn so that holders and mounting points can be designed around it.',
    standard: null, product: { manufacturer: 'EMEET', sku: 'included with EMDXBB-LD', url: 'https://emeet.com/products/emeet-pixy' },
    attributes: { kind: 'monitor clip', manufacturer: 'EMEET', mount: '1/4"-20 UNC stud' },
    dimensions: {
      width: estimated(34), depth: estimated(39), height: estimated(17), thread: thread(6.35),
      seatHeight: estimated(12.5), studLength: estimated(4.5), studFromFront: estimated(16), topThickness: estimated(5),
      plateWidth: estimated(20), plateLength: estimated(16), flapThickness: estimated(6.5), knuckleWidth: estimated(19), legThickness: estimated(5),
    },
    sources: ['iso-1222', 'canfactory-pixy-estimate', 'emeet-pixy-product', 'digitalcameraworld-emeet-pixy'],
    notes: 'EMEET publishes no drawing or dimension of the clip. Only the stud is certain (the camera’s 1/4"-20 socket, ISO 1222); every other value is estimated from product photographs (about ±2 mm outside, more inside) and is a named value in the SCAD model, to be corrected under the same name once measured: docs/webcams.md lists what to measure. Drawn folded, as it lies on a desk; height is to the stud’s top. It weighs about 78 g (198 g with the camera, 120 g without), so it is likely die-cast metal. Whether the stud plate slides in its recess is not known.',
    preview: { kind: 'stl', path: 'parts/webcams/emeet-pixy-monitor-clip.stl' },
  },
];
