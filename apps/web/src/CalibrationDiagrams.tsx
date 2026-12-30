import type { ReactElement } from 'react';

/**
 * The calibration page's diagrams, hand-drawn SVG like the model illustrations. The tags in them are drawn the way a tag36h11 marker
 * looks (a black square of 8 × 8 cells with a 6 × 6 data area, inside a white margin), but their bit patterns are made up: they are
 * pictures, not printable markers (the generator on the same page prints real ones).
 */

const INK = '#2f3a30', MUTED = '#7d8178', ACCENT = '#bd5839', GREEN = '#4d6b38', PAPER = '#fffefa';

/** A made-up but stable 6 × 6 pattern for a picture of tag `seed`. */
function pattern(seed: number): boolean[] {
  let state = (seed * 2654435761) >>> 0 || 1;
  return Array.from({ length: 36 }, () => {
    state ^= state << 13; state >>>= 0; state ^= state >>> 17; state ^= state << 5; state >>>= 0;
    return (state & 4) !== 0;
  });
}

/** A tag picture centred on (x, y) whose black square is `size` wide, turned by `angle` degrees. */
export function Tag({ x, y, size, angle = 0, seed = 1 }: { x: number; y: number; size: number; angle?: number; seed?: number }): ReactElement {
  const cell = size / 8, half = size / 2;
  const bits = pattern(seed);
  return <g transform={`translate(${x} ${y}) rotate(${angle})`}>
    <rect x={-half - cell} y={-half - cell} width={size + 2 * cell} height={size + 2 * cell} fill={PAPER} stroke="#c9cabf" strokeWidth={Math.max(0.3, cell / 6)} />
    <rect x={-half} y={-half} width={size} height={size} fill={INK} />
    {bits.map((on, i) => on && <rect key={i} x={-half + cell * (1 + (i % 6))} y={-half + cell * (1 + Math.floor(i / 6))} width={cell + 0.05} height={cell + 0.05} fill={PAPER} />)}
  </g>;
}

/** A small camera seen from above (or the side), pointing along +x before it is turned by `angle` degrees. */
function Camera({ x, y, angle = 0, scale = 1 }: { x: number; y: number; angle?: number; scale?: number }) {
  return <g transform={`translate(${x} ${y}) rotate(${angle}) scale(${scale})`}>
    <rect x={-9} y={-6} width={13} height={12} rx={2} fill={INK} />
    <path d="M4 -4 L10 -6.5 L10 6.5 L4 4 Z" fill={INK} />
  </g>;
}

const label = { fontSize: 9, fill: MUTED, fontFamily: 'ui-monospace, SFMono-Regular, Consolas, monospace' } as const;

/** Concept 1: the camera's own geometry: focal length, principal point and lens distortion. */
export function IntrinsicsDiagram() {
  const grid = [-2, -1, 0, 1, 2];
  // Barrel distortion: straight lines bow outwards, more the further they are from the centre.
  const bow = (t: number) => 3.2 * t;
  return <svg viewBox="0 0 220 130" role="img" aria-labelledby="cal-intrinsics-title" className="calibration-diagram">
    <title id="cal-intrinsics-title">Camera intrinsics: the focal length f between lens and sensor, the principal point where the optical axis meets the sensor, and a lens that bends straight lines</title>
    <line x1={20} y1={65} x2={100} y2={65} stroke={MUTED} strokeDasharray="3 3" />
    <rect x={14} y={35} width={8} height={60} fill="#cfd5c6" stroke={INK} strokeWidth={0.8} />
    <ellipse cx={70} cy={65} rx={5} ry={24} fill="#dfe8f0" stroke={INK} strokeWidth={0.8} />
    <line x1={22} y1={104} x2={70} y2={104} stroke={ACCENT} markerStart="url(#cal-arrow)" markerEnd="url(#cal-arrow)" />
    <text x={46} y={118} textAnchor="middle" {...label}>f</text>
    <text x={18} y={28} textAnchor="middle" {...label}>sensor</text>
    <text x={70} y={34} textAnchor="middle" {...label}>lens</text>
    <g transform="translate(160 65)">
      <rect x={-46} y={-46} width={92} height={92} fill={PAPER} stroke="#c9cabf" />
      {grid.map(t => <path key={`v${t}`} d={`M${t * 18} -40 Q${t * 18 + bow(t)} 0 ${t * 18} 40`} fill="none" stroke={INK} strokeWidth={0.7} />)}
      {grid.map(t => <path key={`h${t}`} d={`M-40 ${t * 18} Q0 ${t * 18 + bow(t)} 40 ${t * 18}`} fill="none" stroke={INK} strokeWidth={0.7} />)}
      <path d="M-4 0 H4 M0 -4 V4" stroke={ACCENT} strokeWidth={1.4} />
      <text x={0} y={58} textAnchor="middle" {...label}>(cx, cy) + distortion</text>
    </g>
    <defs><marker id="cal-arrow" viewBox="0 0 6 6" refX={3} refY={3} markerWidth={5} markerHeight={5} orient="auto-start-reverse"><path d="M0 0 L6 3 L0 6 Z" fill={ACCENT} /></marker></defs>
  </svg>;
}

/** Concept 2: one photo's pose relative to one tag: rays from the camera to the tag's four corners, and the tag's axes. */
export function PoseDiagram() {
  // The tag lies on the ground, drawn in a simple oblique projection.
  const corners: [number, number][] = [[50, 92], [120, 92], [140, 116], [30, 116]];
  return <svg viewBox="0 0 220 130" role="img" aria-labelledby="cal-pose-title" className="calibration-diagram">
    <title id="cal-pose-title">Camera pose: a camera above and to the side of a tag lying on the ground; rays to the tag's four corners give the camera's position and the direction it points</title>
    <polygon points={corners.map(c => c.join(',')).join(' ')} fill={INK} stroke="#c9cabf" strokeWidth={4} strokeLinejoin="round" paintOrder="stroke" />
    {corners.map(([x, y], i) => <line key={i} x1={176} y1={30} x2={x} y2={y} stroke={ACCENT} strokeWidth={0.8} strokeDasharray="3 2" />)}
    <Camera x={182} y={26} angle={150} scale={1.3} />
    <g transform="translate(85 104)" strokeWidth={1.6}>
      <line x1={0} y1={0} x2={34} y2={0} stroke="#c0462f" /><text x={38} y={3} {...label}>x</text>
      <line x1={0} y1={0} x2={-14} y2={-16} stroke={GREEN} /><text x={-22} y={-18} {...label}>y</text>
      <line x1={0} y1={0} x2={0} y2={-40} stroke="#3c6a9e" /><text x={4} y={-40} {...label}>z</text>
    </g>
    <text x={176} y={60} textAnchor="middle" {...label}>position +</text>
    <text x={176} y={71} textAnchor="middle" {...label}>orientation</text>
  </svg>;
}

/** Concept 3: a known black-square size gives millimetres, and a tag two photos share links them. */
export function MetricDiagram() {
  return <svg viewBox="0 0 220 130" role="img" aria-labelledby="cal-metric-title" className="calibration-diagram">
    <title id="cal-metric-title">Marker-based metric reconstruction: the tag's black square has a known edge of 100 millimetres, and two cameras that both see it are linked through it</title>
    <Tag x={110} y={78} size={48} seed={10} />
    <line x1={86} y1={46} x2={134} y2={46} stroke={ACCENT} markerStart="url(#cal-arrow-m)" markerEnd="url(#cal-arrow-m)" />
    <text x={110} y={40} textAnchor="middle" {...label} fill={ACCENT}>s = 100 mm</text>
    <path d="M30 32 L86 54 M30 32 L86 102" stroke={MUTED} strokeDasharray="3 2" strokeWidth={0.8} fill="none" />
    <path d="M190 32 L134 54 M190 32 L134 102" stroke={MUTED} strokeDasharray="3 2" strokeWidth={0.8} fill="none" />
    <Camera x={24} y={28} angle={35} scale={1.2} />
    <Camera x={196} y={28} angle={145} scale={1.2} />
    <text x={24} y={124} {...label}>photo A</text>
    <text x={196} y={124} textAnchor="end" {...label}>photo B</text>
    <defs><marker id="cal-arrow-m" viewBox="0 0 6 6" refX={3} refY={3} markerWidth={5} markerHeight={5} orient="auto-start-reverse"><path d="M0 0 L6 3 L0 6 Z" fill={ACCENT} /></marker></defs>
  </svg>;
}

/** Concept 4: many cameras, many surface points, every ray refined together. */
export function BundleDiagram() {
  const cameras: [number, number, number][] = [[22, 40, 25], [110, 16, 90], [198, 40, 155]];
  const points: [number, number][] = [[84, 92], [102, 80], [120, 86], [136, 98], [96, 108], [126, 112], [110, 100]];
  return <svg viewBox="0 0 220 130" role="img" aria-labelledby="cal-bundle-title" className="calibration-diagram">
    <title id="cal-bundle-title">Photogrammetry and bundle adjustment: three cameras see the same surface points; rays from every camera to every point are refined together until they agree</title>
    <path d="M70 116 Q76 78 110 74 Q146 78 150 116 Z" fill="#e6dfcf" stroke="#a89f8c" strokeWidth={0.8} />
    {cameras.flatMap(([cx, cy], c) => points.map(([px, py], p) => <line key={`${c}-${p}`} x1={cx} y1={cy} x2={px} y2={py} stroke={GREEN} strokeOpacity={0.45} strokeWidth={0.6} />))}
    {points.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={2.2} fill={ACCENT} />)}
    {cameras.map(([x, y, angle], i) => <Camera key={i} x={x} y={y} angle={angle} scale={1.1} />)}
    <text x={110} y={127} textAnchor="middle" {...label}>refine all together</text>
  </svg>;
}

/** Guide: tags in two rings around the object, seen from above, each turned differently. */
export function PlacementRingsDiagram() {
  const ring = (radius: number, count: number, offset: number, size: number, seed: number) =>
    Array.from({ length: count }, (_, i) => {
      const a = (offset + i * 360 / count) * Math.PI / 180;
      return <Tag key={`${radius}-${i}`} x={160 + radius * Math.cos(a)} y={120 + radius * 0.82 * Math.sin(a)} size={size} angle={(i * 47 + seed) % 360} seed={seed + i} />;
    });
  return <svg viewBox="0 -16 320 256" role="img" aria-labelledby="cal-rings-title" className="calibration-diagram calibration-diagram-wide">
    <title id="cal-rings-title">Placement from above: the object in the middle, an inner ring of five small tags close around it and an outer ring of seven larger tags, every tag turned to a different angle</title>
    <ellipse cx={160} cy={120} rx={62} ry={51} fill="none" stroke={MUTED} strokeDasharray="4 4" />
    <ellipse cx={160} cy={120} rx={118} ry={97} fill="none" stroke={MUTED} strokeDasharray="4 4" />
    <path d="M136 104 Q160 86 186 102 Q196 126 176 140 Q150 150 134 132 Q126 116 136 104 Z" fill="#e6dfcf" stroke="#a89f8c" />
    <text x={160} y={124} textAnchor="middle" {...label} fill={INK}>object</text>
    {ring(62, 5, -60, 14, 3)}
    {ring(118, 7, -80, 20, 20)}
    <text x={160} y={-5} textAnchor="middle" {...label}>outer ring: larger tags</text>
    <text x={160} y={236} textAnchor="middle" {...label}>inner ring: smaller tags, close to the object</text>
  </svg>;
}

/** Guide: from the side, tags flat, raised on blocks, tilted on wedges and standing up, so the tags are not all in one plane. */
export function HeightsAnglesDiagram() {
  /** A tag seen edge-on at an angle: a short dark slab. */
  const slab = (x: number, y: number, angle: number) => <g transform={`translate(${x} ${y}) rotate(${-angle})`}><rect x={-15} y={-2.5} width={30} height={3} fill={INK} /><rect x={-18} y={0.5} width={36} height={2} fill="#c9cabf" /></g>;
  return <svg viewBox="0 0 320 150" role="img" aria-labelledby="cal-heights-title" className="calibration-diagram calibration-diagram-wide">
    <title id="cal-heights-title">Mixed heights and angles from the side: one tag flat on the table, one raised on a block, one tilted on a wedge, one standing almost upright, around the object in the middle</title>
    <line x1={8} y1={122} x2={312} y2={122} stroke={MUTED} />
    {slab(36, 119, 0)}
    <rect x={70} y={92} width={34} height={30} fill="#d6ccb6" stroke="#a89f8c" />{slab(87, 89, 0)}
    <path d="M136 122 L180 122 L180 98 Z" fill="#e6dfcf" stroke="#a89f8c" />
    <rect x={196} y={64} width={44} height={58} rx={10} fill="#e6dfcf" stroke="#a89f8c" />
    <text x={218} y={98} textAnchor="middle" {...label} fill={INK}>object</text>
    {slab(158, 108, 29)}
    <path d="M272 122 L300 122 L300 76 Z" fill="#d6ccb6" stroke="#a89f8c" opacity={0.6} />
    {slab(281, 98, 62)}
    <text x={36} y={140} textAnchor="middle" {...label}>flat</text>
    <text x={87} y={140} textAnchor="middle" {...label}>raised</text>
    <text x={158} y={140} textAnchor="middle" {...label}>tilted</text>
    <text x={284} y={140} textAnchor="middle" {...label}>steep</text>
  </svg>;
}

/** Guide: a camera path from above: photos all the way round at two heights, each view overlapping its neighbours. */
export function CameraPathDiagram() {
  const stations = (radius: number, count: number, offset: number) => Array.from({ length: count }, (_, i) => (offset + i * 360 / count) * Math.PI / 180)
    .map(a => ({ x: 160 + radius * Math.cos(a), y: 115 + radius * 0.78 * Math.sin(a), toward: Math.atan2(115 - (115 + radius * 0.78 * Math.sin(a)), 160 - (160 + radius * Math.cos(a))) * 180 / Math.PI }));
  const low = stations(128, 12, 0), high = stations(92, 8, 22.5);
  const wedge = ({ x, y, toward }: { x: number; y: number; toward: number }, key: string, color: string) =>
    <path key={key} d="M0 0 L70 -30 L70 30 Z" transform={`translate(${x} ${y}) rotate(${toward})`} fill={color} fillOpacity={0.09} stroke={color} strokeOpacity={0.3} strokeWidth={0.6} />;
  return <svg viewBox="0 0 320 230" role="img" aria-labelledby="cal-path-title" className="calibration-diagram calibration-diagram-wide">
    <title id="cal-path-title">Camera path from above: twelve photos in an outer circle at a low height and eight in an inner circle from higher up, every view overlapping its neighbours on the object and its tags</title>
    {low.map((s, i) => wedge(s, `lw${i}`, GREEN))}
    {high.map((s, i) => wedge(s, `hw${i}`, '#3c6a9e'))}
    <ellipse cx={160} cy={115} rx={128} ry={100} fill="none" stroke={GREEN} strokeDasharray="4 4" />
    <ellipse cx={160} cy={115} rx={92} ry={72} fill="none" stroke="#3c6a9e" strokeDasharray="4 4" />
    <path d="M140 100 Q160 86 182 98 Q190 118 174 130 Q152 138 138 124 Q132 110 140 100 Z" fill="#e6dfcf" stroke="#a89f8c" />
    {[[118, 90, 1], [204, 96, 2], [128, 146, 3], [196, 142, 4]].map(([x = 0, y = 0, seed = 0]) => <Tag key={seed} x={x} y={y} size={10} angle={seed * 31} seed={seed + 40} />)}
    {low.map((s, i) => <Camera key={`l${i}`} x={s.x} y={s.y} angle={s.toward} />)}
    {high.map((s, i) => <Camera key={`h${i}`} x={s.x} y={s.y} angle={s.toward} scale={0.8} />)}
    <text x={8} y={226} {...label} fill={GREEN}>low circle</text>
    <text x={312} y={226} textAnchor="end" {...label} fill="#3c6a9e">high circle, looking down</text>
  </svg>;
}

/** One good and five bad photos of a tag, each a small picture. */
export const PHOTO_EXAMPLES: { id: string; good: boolean; caption: string; detail: string; title: string }[] = [
  { id: 'good', good: true, caption: 'Good', detail: 'Sharp, large enough, seen from a moderate angle, every corner clear.', title: 'A good photo of a tag: sharp, large, seen at a moderate angle, all four corners visible' },
  { id: 'blur', good: false, caption: 'Blur', detail: 'Motion or missed focus smears the corners. Hold still, add light, retake.', title: 'A bad photo of a tag: blurred by motion, the corners smeared' },
  { id: 'tiny', good: false, caption: 'Tiny tag', detail: 'Too few pixels across the tag. Move closer or use a larger tag.', title: 'A bad photo of a tag: the tag is tiny in the frame' },
  { id: 'grazing', good: false, caption: 'Grazing angle', detail: 'Seen almost edge-on, the square is squashed. Look within about 60° of straight on.', title: 'A bad photo of a tag: seen at a grazing angle, the square squashed to a thin sliver' },
  { id: 'occlusion', good: false, caption: 'Occlusion', detail: 'Something covers a corner or the margin. Move the tag or the object.', title: 'A bad photo of a tag: a shape covers one of its corners' },
  { id: 'glare', good: false, caption: 'Glare', detail: 'A reflection washes out part of the tag. Matte paper, no flash, diffuse light.', title: 'A bad photo of a tag: a bright reflection washes out part of it' },
];

export function PhotoExample({ id, title }: { id: string; title: string }) {
  const tag = id === 'tiny' ? <Tag x={64} y={44} size={9} angle={8} seed={7} />
    : id === 'grazing' ? <g transform="translate(60 46) scale(1 0.16) translate(-60 -46)"><Tag x={60} y={46} size={44} angle={0} seed={7} /></g>
      : <Tag x={60} y={46} size={44} angle={8} seed={7} />;
  return <svg viewBox="0 0 120 90" role="img" aria-labelledby={`cal-photo-${id}-title`} className="calibration-photo">
    <title id={`cal-photo-${id}-title`}>{title}</title>
    {id === 'blur' && <defs><filter id="cal-blur" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="2.2 0.6" /></filter></defs>}
    {id === 'glare' && <defs><radialGradient id="cal-glare"><stop offset="0" stopColor="#fff" stopOpacity={0.97} /><stop offset="0.55" stopColor="#fff" stopOpacity={0.8} /><stop offset="1" stopColor="#fff" stopOpacity={0} /></radialGradient></defs>}
    <rect width={120} height={90} fill="#e9e6dc" />
    <g filter={id === 'blur' ? 'url(#cal-blur)' : undefined}>{tag}</g>
    {id === 'occlusion' && <path d="M58 90 Q60 50 84 36 Q100 30 104 44 Q102 60 92 90 Z" fill="#b48a6a" stroke="#8a6448" />}
    {id === 'glare' && <ellipse cx={70} cy={38} rx={26} ry={18} fill="url(#cal-glare)" />}
  </svg>;
}
