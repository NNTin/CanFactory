import { existsSync, readFileSync } from 'node:fs';
import { Value } from 'typebox/value';
import { describe, expect, it } from 'vitest';
import { cigaretteCase, models, partUsage, plankConnector } from '../models.ts';
import { AWG_SOLID, componentTop, hookupWireChannelWidth, hookupWireRating, devBoardLayout, findPart, findPartSource, ISO_273_CLEARANCE_HOLES, METRIC_THREADS, PART_SOURCES, partAssetPath, partFamilies, parts, PartFamilySchema, PartSchema, PartSourceSchema, prototypeBoardConnections, prototypeBoardLayout, springRate, stepperDriverComponentTop, stepperDriverLayout, type Part } from './index.ts';

const root = (path: string) => new URL(`../../../../${path}`, import.meta.url);
const dimension = (part: Part, key: string) => part.dimensions[key]?.value ?? Number.NaN;

describe('parts library', () => {
  it('has well-formed families, parts and sources', () => {
    for (const family of partFamilies) expect(Value.Check(PartFamilySchema, family), family.id).toBe(true);
    for (const source of PART_SOURCES) expect(Value.Check(PartSourceSchema, source), source.id).toBe(true);
    for (const part of parts) expect([...Value.Errors(PartSchema, part)].map(error => `${error.instancePath} ${error.message}`), part.id).toEqual([]);
    expect(new Set(partFamilies.map(family => family.id)).size).toBe(partFamilies.length);
    expect(new Set(PART_SOURCES.map(source => source.id)).size).toBe(PART_SOURCES.length);
  });

  it('keeps every part id unique and stable: ids are only ever added (ids.lock)', () => {
    const ids = parts.map(part => part.id);
    expect(ids.length - new Set(ids).size).toBe(0);
    const locked = readFileSync(new URL('./ids.lock', import.meta.url), 'utf8').split('\n').filter(line => line && !line.startsWith('#'));
    // A part that models may link to is never removed or renamed: rename it through `aliases` instead.
    expect(locked.filter(id => !ids.includes(id)), 'ids removed from the library').toEqual([]);
    // A new part is added to ids.lock in the same change, so that removing it later fails here.
    expect(ids.filter(id => !locked.includes(id)), 'new ids missing from packages/contracts/src/parts/ids.lock').toEqual([]);
  });

  it('gives every part its family’s dimensions, a description, and a source for every value', () => {
    for (const part of parts) {
      const family = partFamilies.find(candidate => candidate.id === part.family);
      if (!family) throw new Error(`${part.id}: unknown family ${part.family}`);
      const keys = family.dimensions.map(spec => spec.key);
      expect(Object.keys(part.dimensions).filter(key => !keys.includes(key)), `${part.id}: dimensions the family does not define`).toEqual([]);
      expect(family.dimensions.filter(spec => spec.required && !(spec.key in part.dimensions)).map(spec => spec.key), `${part.id}: missing dimensions`).toEqual([]);
      expect(part.description.length, part.id).toBeGreaterThan(40);
      expect(part.standard !== null || part.product !== null, `${part.id}: neither a standard nor a product`).toBe(true);
      const cited = [...part.sources, ...(part.standard ? [part.standard] : [])];
      for (const [key, value] of Object.entries(part.dimensions)) {
        expect(findPartSource(value.source), `${part.id}.${key}: unknown source ${value.source}`).toBeDefined();
        expect(cited, `${part.id}.${key}: source not listed in the part's sources`).toContain(value.source);
        // The nominal value may lie outside its limits (an m6 pin is always oversize, a hex socket wider than its key), but not far.
        if (value.min !== null && value.max !== null) expect(value.min, `${part.id}.${key} limits`).toBeLessThanOrEqual(value.max);
        for (const limit of [value.min, value.max]) if (limit !== null) expect(Math.abs(limit - value.value), `${part.id}.${key} limit`).toBeLessThan(Math.max(1, value.value * 0.15));
        expect(value.value, `${part.id}.${key}`).toBeGreaterThan(0);
      }
      for (const id of cited) expect(findPartSource(id), `${part.id}: unknown source ${id}`).toBeDefined();
    }
  });

  it('describes different parts differently, so that each one can be told apart', () => {
    const descriptions = parts.map(part => part.description);
    expect(descriptions.length - new Set(descriptions).size).toBe(0);
    expect(parts.map(part => part.title).length - new Set(parts.map(part => part.title)).size).toBe(0);
  });

  it('keeps the dimensions of each family physically consistent', () => {
    for (const part of parts) {
      const [d, message] = [dimension(part, 'd'), part.id];
      if (part.family === 'screw') {
        expect(METRIC_THREADS[part.attributes['thread'] as keyof typeof METRIC_THREADS], message).toBe(dimension(part, 'pitch'));
        if ('dk' in part.dimensions) expect(dimension(part, 'dk'), message).toBeGreaterThan(d);
        if (part.attributes['head'] === 'hex') expect(dimension(part, 'e'), message).toBeGreaterThan(dimension(part, 's'));
        else if ('s' in part.dimensions) expect(dimension(part, 's'), message).toBeLessThan(d);
      }
      if (part.family === 'nut') {
        expect(METRIC_THREADS[part.attributes['thread'] as keyof typeof METRIC_THREADS], message).toBe(dimension(part, 'pitch'));
        expect(dimension(part, 's'), message).toBeGreaterThan(d);
        if ('e' in part.dimensions && part.attributes['shape']?.startsWith('hex')) expect(dimension(part, 'e'), message).toBeCloseTo(dimension(part, 's') * 1.13, 0);
        if ('h' in part.dimensions) expect(dimension(part, 'h'), message).toBeGreaterThan(dimension(part, 'm'));
      }
      if (part.family === 'washer') {
        expect(dimension(part, 'd1'), message).toBeGreaterThan(Number(part.attributes['thread']?.slice(1)));
        expect(dimension(part, 'd2'), message).toBeGreaterThan(dimension(part, 'd1'));
      }
      if (part.family === 'threaded-insert') {
        expect(dimension(part, 'hole'), message).toBeLessThan(dimension(part, 'd'));
        expect(dimension(part, 'holeDepth'), message).toBeGreaterThan(dimension(part, 'l'));
      }
      if (part.family === 'insert-nut') {
        expect(dimension(part, 'core'), message).toBeLessThan(dimension(part, 'hole'));
        expect(dimension(part, 'hole'), message).toBeLessThan(dimension(part, 'd'));
      }
      if (part.family === 'wood-screw') expect(dimension(part, 'dk'), message).toBeGreaterThan(d);
      if (part.family === 'nail') expect(dimension(part, 'l'), message).toBeGreaterThan(dimension(part, 'd') * 5);
      if (part.family === 'levelling-foot') {
        expect(dimension(part, 'd1'), message).toBeGreaterThan(dimension(part, 's'));
        expect(dimension(part, 'l3'), message).toBeGreaterThan(dimension(part, 'l2'));
        expect(dimension(part, 'l5'), message).toBeGreaterThan(dimension(part, 'l4'));
      }
      if (part.family === 'toggle-latch') {
        expect(dimension(part, 'b1'), message).toBeGreaterThan(2 * d);
        expect(dimension(part, 'l1'), message).toBeGreaterThan(dimension(part, 'b3') + dimension(part, 'b4'));
        expect(dimension(part, 'l1'), message).toBeGreaterThan(dimension(part, 'l2'));
      }
      if (part.family === 'corner-bracket') {
        // legs longer than they are wide, a hole narrower than the leg, a plate thinner than the hole
        expect(dimension(part, 'a'), message).toBeGreaterThan(dimension(part, 'c'));
        expect(dimension(part, 'b'), message).toBeGreaterThan(dimension(part, 'c'));
        expect(dimension(part, 'c'), message).toBeGreaterThan(d);
        expect(dimension(part, 't'), message).toBeLessThan(d);
      }
      if (part.family === 'screen-hook') {
        // a strip wider than its hole and thicker than nothing, bent for a range of lips, with its tip shorter than its leg
        expect(dimension(part, 'w'), message).toBeGreaterThan(d);
        expect(dimension(part, 't'), message).toBeGreaterThan(0);
        expect(dimension(part, 'x2'), message).toBeGreaterThan(dimension(part, 'x1'));
        expect(dimension(part, 'l'), message).toBeGreaterThan(dimension(part, 'h'));
      }
      if (part.family === 'set-screw') {
        // a flat point narrower than the thread, a socket narrower than the point, shallower than the screw is long
        expect(METRIC_THREADS[part.attributes['thread'] as keyof typeof METRIC_THREADS], message).toBe(dimension(part, 'pitch'));
        expect(dimension(part, 'dp'), message).toBeLessThan(d);
        expect(dimension(part, 's'), message).toBeLessThan(dimension(part, 'dp'));
        expect(dimension(part, 't'), message).toBeLessThan(dimension(part, 'l'));
      }
      if (part.family === 'ball') expect(part.attributes['diameter'], message).toBe(`${d} mm`);
      if (part.family === 'spring') {
        // a coil wider than its wire, a least length shorter than the free one and longer than its active coils' wire, and the
        // maker's largest force equal to its rate times its greatest deflection
        expect(dimension(part, 'De'), message).toBeGreaterThan(4 * d);
        expect(dimension(part, 'Ln'), message).toBeLessThan(dimension(part, 'L0'));
        expect(dimension(part, 'Lndyn'), message).toBeGreaterThanOrEqual(dimension(part, 'Ln'));
        const coils = Number(/with ([\d.]+) active coils/.exec(part.description)?.[1]);
        expect(dimension(part, 'Ln'), message).toBeGreaterThan(coils * d);
        const force = Number(/Fn = ([\d.]+) N/.exec(part.notes ?? '')?.[1]);
        expect(springRate(part) * (dimension(part, 'L0') - dimension(part, 'Ln')), message).toBeCloseTo(force, 0);
      }
      if (part.family === 'torsion-spring') {
        // closely wound: the coil body is one wire per coil and one more; the legs are the coils' fraction of a turn apart; the
        // mandrel fits inside the coil; the outer diameter is the inner one and two wires
        const coils = Number(part.attributes['coils']);
        expect(dimension(part, 'Lk'), message).toBeCloseTo((coils + 1) * d, 1);
        expect((coils % 1) * 360, message).toBe(Number.parseFloat(part.attributes['legPosition'] ?? ''));
        expect(part.dimensions['Dd']?.max ?? Number.NaN, message).toBeLessThan(part.dimensions['Di']?.min ?? Number.NaN);
        expect(dimension(part, 'De'), message).toBeCloseTo(dimension(part, 'Di') + 2 * d, 6);
        expect(dimension(part, 'Ls'), message).toBeGreaterThan(dimension(part, 'De'));
      }
      if (part.family === 'split-ring') {
        // the band is the ring's radial width (one maker's A is 0.25 mm off it), of wire no thicker than the band, two turns thick
        expect(dimension(part, 'D'), message).toBeGreaterThan(d);
        expect(Math.abs(dimension(part, 'a') - (dimension(part, 'D') - d) / 2), message).toBeLessThan(0.3);
        expect(dimension(part, 'w'), message).toBeLessThanOrEqual(dimension(part, 'a'));
        expect(dimension(part, 'b'), message).toBeGreaterThan(dimension(part, 'w'));
        expect(dimension(part, 'b'), message).toBeLessThan(2 * dimension(part, 'w') + 0.5);
      }
      if (part.family === 'nfc-tag') {
        // a flat disc, its antenna inside it
        expect(dimension(part, 'h'), message).toBeLessThan(dimension(part, 'D') / 10);
        if ('antenna' in part.dimensions) expect(dimension(part, 'antenna'), message).toBeLessThan(dimension(part, 'D'));
        expect(part.attributes['memory'], message).toBe({ NTAG213: '144 bytes', NTAG215: '504 bytes', NTAG216: '888 bytes' }[part.attributes['chip'] ?? '']);
      }
      if (part.family === 'cat-collar') {
        // a strap far thinner than it is wide, for a cat's neck (about 15 to 35 cm)
        expect(part.dimensions['thickness']?.max ?? dimension(part, 'thickness'), message).toBeLessThan(dimension(part, 'width') / 4);
        expect(dimension(part, 'neckMax'), message).toBeGreaterThan(150);
        expect(dimension(part, 'neckMax'), message).toBeLessThan(350);
        if ('neckMin' in part.dimensions) expect(dimension(part, 'neckMin'), message).toBeLessThan(dimension(part, 'neckMax'));
      }
      if (part.family === 'hookup-wire') {
        // the insulation round the conductor: its outer diameter about the conductor plus two walls, its limits round its value
        const D = part.dimensions['D'];
        expect(dimension(part, 'D'), message).toBeGreaterThan(d);
        if ('t' in part.dimensions) expect(dimension(part, 'D'), message).toBeCloseTo(d + 2 * dimension(part, 't'), 1);
        expect(D?.min ?? D?.value ?? 0, message).toBeLessThanOrEqual(D?.value ?? 0);
        expect(D?.max ?? D?.value ?? 0, message).toBeGreaterThanOrEqual(D?.value ?? 0);
        const rating = hookupWireRating(part);
        expect(AWG_SOLID[rating?.awg ?? 0]?.d, message).toBeCloseTo(d, 1);
        expect(rating?.crossSection, message).toBeCloseTo(Math.PI * d * d / 4, 1);
        expect(rating?.temperature, message).toBeGreaterThanOrEqual(60);
        expect(hookupWireChannelWidth(part, 0.2), message).toBeCloseTo((D?.max ?? D?.value ?? 0) + 0.2, 6);
      }
      if (part.family === 'bearing') expect(dimension(part, 'D'), message).toBeGreaterThan(d);
      if (part.family === 'magnet' && part.attributes['shape'] !== 'block') expect(dimension(part, 'diameter'), message).toBeGreaterThan(dimension(part, 'innerDiameter') || 0);
    }
  });

  it('lays out every development board inside its outline: pins on their grid, the receptacle at the USB end, components clear of the holes', () => {
    const boards = parts.filter(part => part.family === 'dev-board');
    expect(boards.map(part => part.id)).toEqual(['seeed-xiao-esp32s3-sense', 'nologo-esp32-c3-supermini', 'waveshare-esp32-c3-zero', 'waveshare-esp32-c6-zero', 'seeed-xiao-esp32c6']);
    // the chip filter groups boards by chip family, whatever the flash variant (the C3 boards carry an ESP32-C3FN4 and an ESP32-C3FH4)
    expect(boards.map(part => part.attributes['chip'])).toEqual(['ESP32-S3', 'ESP32-C3', 'ESP32-C3', 'ESP32-C6', 'ESP32-C6']);
    for (const part of boards) {
      const layout = devBoardLayout(part); const message = part.id;
      if (!layout) throw new Error(`${part.id} has no layout`);
      const [L, W, t, e, e1, a, d] = ['L', 'W', 't', 'e', 'e1', 'a', 'd'].map(key => dimension(part, key)) as [number, number, number, number, number, number, number];
      // two rows e1 apart, centred across the board, at the pitch from the first pin down, every name once
      expect(layout.pins.length, message).toBe(Number(part.attributes['pins']));
      expect(new Set(layout.pins.map(pin => pin.name)).size, message).toBe(layout.pins.length);
      const columns = [...new Set(layout.pins.map(pin => pin.x))].sort((p, q) => p - q);
      expect(columns.length, message).toBe(2);
      expect(columns[0], message).toBeCloseTo((W - e1) / 2, 2); expect(columns[1], message).toBeCloseTo((W + e1) / 2, 2);
      for (const x of new Set(layout.pins.map(pin => pin.x))) {
        const ys = layout.pins.filter(pin => pin.x === x).map(pin => pin.y);
        expect(ys[0], message).toBeCloseTo(L - a, 2);
        for (let i = 1; i < ys.length; i++) expect((ys[i - 1] ?? 0) - (ys[i] ?? 0), message).toBeCloseTo(e, 2);
        expect(Math.min(...ys), message).toBeGreaterThan(d);
      }
      for (const name of ['5V', 'GND', '3V3']) expect(layout.pins.map(pin => pin.name), message).toContain(name);
      // the receptacle across the middle of the USB end, overhanging it
      const { usb } = layout;
      expect(usb.x1 - usb.x0, message).toBeCloseTo(dimension(part, 'usbW'), 2);
      expect(usb.y1 - L, message).toBeCloseTo(dimension(part, 'usbOverhang'), 2);
      expect(usb.x0, message).toBeGreaterThan(0); expect(usb.x1, message).toBeLessThan(W); expect(usb.y0, message).toBeLessThan(L);
      expect(Math.abs((usb.x0 + usb.x1) / 2 - W / 2), message).toBeLessThan(0.5);
      // each component inside the outline (by its turned footprint's bounds) and clear of every pin hole
      for (const component of layout.components) {
        const turn = component.rotation * Math.PI / 180;
        const halfX = (Math.abs(Math.cos(turn)) * component.width + Math.abs(Math.sin(turn)) * component.length) / 2;
        const halfY = (Math.abs(Math.sin(turn)) * component.width + Math.abs(Math.cos(turn)) * component.length) / 2;
        const where = `${message}: ${component.name}`;
        expect(component.x - halfX, where).toBeGreaterThanOrEqual(0); expect(component.x + halfX, where).toBeLessThanOrEqual(W);
        expect(component.y - halfY, where).toBeGreaterThanOrEqual(0); expect(component.y + halfY, where).toBeLessThanOrEqual(L);
        for (const pin of layout.pins.filter(() => (component.base ?? 0) === 0)) expect(Math.max(Math.abs(pin.x - component.x) - halfX, Math.abs(pin.y - component.y) - halfY), `${where} × ${pin.name}`).toBeGreaterThan(d / 2);
        expect(componentTop(component), where).toBeLessThanOrEqual(dimension(part, 'H') - t + 1e-9);
        expect(part.sources, `${where}: its size's source`).toContain(component.source);
        // a plunger or lens stands on its body, inside its footprint
        if (component.top) {
          expect(component.top.height, where).toBeGreaterThan(component.height);
          expect(component.top.width, where).toBeLessThanOrEqual(component.width);
          expect(component.top.length, where).toBeLessThanOrEqual(component.length);
        }
      }
      // two buttons (BOOT and reset), each with a plunger to press and its travel, standing above everything round them
      const buttons = layout.components.filter(component => component.kind === 'button');
      expect(buttons.map(button => button.name.split(' ')[0]).sort(), message).toEqual([expect.stringMatching(/^BOOT$/), expect.stringMatching(/^RE?S(ET|T)$/)]);
      for (const button of buttons) {
        expect(button.top && button.travel && button.travel > 0, `${message}: ${button.name}`).toBeTruthy();
        const near = layout.components.filter(other => other !== button && (other.base ?? 0) === 0 && Math.hypot(other.x - button.x, other.y - button.y) < 4);
        for (const other of near) expect(componentTop(other), `${message}: ${other.name} beside ${button.name}`).toBeLessThan(componentTop(button));
      }
      // the antenna keep-out lies on the board, at the end away from the receptacle, round the antenna
      const antenna = layout.components.find(component => /antenna/i.test(component.name));
      const keepout = layout.antennaKeepout;
      expect(antenna && keepout.x0 <= antenna.x && antenna.x <= keepout.x1 && keepout.y0 <= antenna.y && antenna.y <= keepout.y1, message).toBe(true);
      expect(keepout.y1, message).toBeLessThan(L / 2);
      // the pads underneath lie on the board, clear of the pin holes and of each other
      for (const pad of layout.bottomPads) {
        expect(pad.x > 1 && pad.x < W - 1 && pad.y > 1 && pad.y < L - 1, `${message}: pad ${pad.name}`).toBe(true);
        for (const pin of layout.pins) expect(Math.hypot(pad.x - pin.x, pad.y - pin.y), `${message}: pad ${pad.name} × ${pin.name}`).toBeGreaterThan(d);
      }
      expect(new Set(layout.bottomPads.map(pad => pad.name)).size, message).toBe(layout.bottomPads.length);
      // an external antenna: a connector that is one of the components, a mated plug standing above it, and the attribute saying so;
      // or two solder points on the board, near the antenna
      const external = layout.externalAntenna;
      expect(part.attributes['externalAntenna'], message).toBe(external?.kind === 'connector' ? 'U.FL connector' : external ? 'coax solder points' : 'none');
      if (external?.kind === 'connector') {
        const connector = layout.components.find(component => component.kind === 'connector');
        expect(connector && [connector.x, connector.y], message).toEqual([external.x, external.y]);
        expect(external.matedHeight, message).toBeGreaterThan(connector ? componentTop(connector) : Infinity);
        expect(external.select, message).toMatch(/GPIO/);
        expect(part.sources, message).toContain(external.source);
      }
      if (external?.kind === 'solder points') {
        for (const point of [external.signal, external.ground]) {
          expect(point.x > 0 && point.x < W && point.y > 0 && point.y < L / 2, message).toBe(true);
          expect(Math.hypot(point.x - (antenna?.x ?? 0), point.y - (antenna?.y ?? 0)), message).toBeLessThan(5);
        }
      }
      // the Zero's RGB LED is its data sheet's: a 2.0 × 1.8 mm base under a 1.34 mm lens, 0.8 mm high
      if (part.id === 'waveshare-esp32-c3-zero') {
        const led = layout.components.find(component => component.kind === 'led');
        expect(led && [led.width, led.length, led.height, led.top?.width, led.top?.length, led.top?.height, led.sized, led.source])
          .toEqual([1.8, 2, 0.28, 1.8, 1.34, 0.8, 'manufacturer', 'xinglight-xl-0807rgbc-ws2812b']);
      }
      // the overall height is the PCB and the tallest thing on it
      expect(dimension(part, 'H'), message).toBeCloseTo(t + Math.max(usb.height, ...layout.components.map(componentTop)), 2);
    }
  });

  it('keeps every stepper motor consistent: the ears round their holes, the shaft and its boss on the body, its flats on the shaft', () => {
    const motors = parts.filter(part => part.family === 'stepper-motor');
    expect(motors.map(part => part.id)).toEqual(['kiatronics-28byj-48-5v']);
    for (const part of motors) {
      const [D, a, dh, r, W, e, d, l, s, lf, db, hb, bw, bh, bl, L] = (['D', 'a', 'dh', 'r', 'W', 'e', 'd', 'l', 's', 'lf', 'db', 'hb', 'bw', 'bh', 'bl', 'L'] as const).map(key => dimension(part, key)) as [number, number, number, number, number, number, number, number, number, number, number, number, number, number, number, number];
      const message = part.id;
      // the holes outside the body, in the ears' round ends, which make the width over the ears
      expect(a / 2 - dh / 2, message).toBeGreaterThan(D / 2);
      expect(r, message).toBeGreaterThan(dh / 2);
      expect(W, message).toBeCloseTo(a + 2 * r, 6);
      // the shaft's boss on the body's face, the flats across the shaft at its tip, the boss below the flats
      expect(e + db / 2, message).toBeLessThan(D / 2);
      expect(db, message).toBeGreaterThan(d);
      expect(s, message).toBeLessThan(d);
      expect(lf, message).toBeLessThan(l - hb);
      // the wire housing stands out of the body on the side away from the shaft, narrower than it and shorter than it
      expect(bh, message).toBeGreaterThan(D / 2);
      expect(bw, message).toBeLessThan(D);
      expect(bl, message).toBeLessThanOrEqual(L);
      // its side ledges wider than it and on the body, chamfered in above its outer face; the wire slot in that face, in front of
      // the ledges; the lip's gap narrower than the ledges
      const [ww, wh, wb, wf, sw, sl, sf, lg] = (['ww', 'wh', 'wb', 'wf', 'sw', 'sl', 'sf', 'lg'] as const).map(key => dimension(part, key)) as [number, number, number, number, number, number, number, number];
      expect(ww, message).toBeGreaterThan(bw); expect(ww / 2, message).toBeLessThan(D / 2);
      expect(Math.hypot(ww / 2, wh), message).toBeGreaterThan(D / 2);
      expect(wh, message).toBeLessThan(wb); expect(wb, message).toBeLessThan(bh);
      expect(sw, message).toBeLessThan(bw); expect(sf + sl, message).toBeLessThan(wf);
      expect(dimension(part, 'sd'), message).toBeLessThan(bh - D / 2);
      expect(lg, message).toBeLessThan(ww); expect(wf, message).toBeLessThan(bl);
      // the plug at the end of the lead: JST's XHP-5, which fits through a slot its own size
      expect([dimension(part, 'pw'), dimension(part, 'pt'), dimension(part, 'ph')], message).toEqual([14.8, 5.7, 7.5]);
    }
  });

  it('lays out every stepper driver board inside its outline: holes in the corners, pins on their pitch, the plug standing above its connector', () => {
    const boards = parts.filter(part => part.family === 'stepper-driver');
    expect(boards.map(part => part.id)).toEqual(['uln2003-stepper-driver-board']);
    for (const part of boards) {
      const layout = stepperDriverLayout(part); const message = part.id;
      if (!layout) throw new Error(`${part.id} has no layout`);
      const [L, W, t, d, hx, hy, c, e, em] = ['L', 'W', 't', 'd', 'hx', 'hy', 'c', 'e', 'em'].map(key => dimension(part, key)) as [number, number, number, number, number, number, number, number, number];
      // one hole in each corner, c from both edges, hx × hy apart
      expect(layout.holes.length, message).toBe(4);
      for (const hole of layout.holes) {
        expect(Math.min(hole.x, W - hole.x), message).toBeCloseTo(c, 6);
        expect(Math.min(hole.y, L - hole.y), message).toBeCloseTo(c, 6);
      }
      const xs = layout.holes.map(hole => hole.x); const ys = layout.holes.map(hole => hole.y);
      expect(Math.max(...xs) - Math.min(...xs), message).toBeCloseTo(hx, 6);
      expect(Math.max(...ys) - Math.min(...ys), message).toBeCloseTo(hy, 6);
      // the motor's five pins at the connector's pitch, the other headers at the pin header pitch, each name once
      expect(new Set(layout.pins.map(pin => pin.name)).size, message).toBe(layout.pins.length);
      for (const [header, pitch, count] of [['motor', em, 5], ['input', e, 4], ['power', e, 4]] as const) {
        const row = layout.pins.filter(pin => pin.header === header);
        expect(row.length, `${message}: ${header}`).toBe(count);
        for (let i = 1; i < row.length; i++) {
          const [p, q] = [row[i - 1], row[i]]; if (!p || !q) continue;
          expect(Math.hypot(q.x - p.x, q.y - p.y), `${message}: ${header}`).toBeCloseTo(pitch, 6);
        }
      }
      // every part on the board and clear of the mounting holes; every pin inside its header's or connector's body
      for (const component of [...layout.components, layout.plug]) {
        const where = `${message}: ${component.name}`;
        expect(component.x - component.width / 2, where).toBeGreaterThanOrEqual(0); expect(component.x + component.width / 2, where).toBeLessThanOrEqual(W);
        expect(component.y - component.length / 2, where).toBeGreaterThanOrEqual(0); expect(component.y + component.length / 2, where).toBeLessThanOrEqual(L);
        for (const hole of layout.holes) expect(Math.max(Math.abs(hole.x - component.x) - component.width / 2, Math.abs(hole.y - component.y) - component.length / 2), `${where} × hole`).toBeGreaterThan(d / 2);
      }
      for (const pin of layout.pins) {
        const body = layout.components.find(component => (component.kind === 'header' || component.kind === 'connector') && Math.abs(pin.x - component.x) < component.width / 2 && Math.abs(pin.y - component.y) < component.length / 2);
        expect(body?.kind, `${message}: ${pin.name}`).toBe(pin.header === 'motor' ? 'connector' : 'header');
      }
      // the chip in its socket; the plug in its connector, standing above it; the heights are the PCB and the tallest thing on it
      const connector = layout.components.find(component => component.kind === 'connector');
      expect(connector && stepperDriverComponentTop(layout.plug) > stepperDriverComponentTop(connector), message).toBe(true);
      expect(dimension(part, 'H'), message).toBeCloseTo(t + Math.max(layout.pinHeight, ...layout.components.map(stepperDriverComponentTop)), 6);
      expect(dimension(part, 'Hm'), message).toBeCloseTo(t + stepperDriverComponentTop(layout.plug), 6);
    }
  });

  it('lays out every prototype board on its grid: holes and pads inside the outline, nets the traces connect, mounting holes clear of the holes', () => {
    const boards = parts.filter(part => part.family === 'prototype-board');
    expect(boards.map(part => part.id)).toEqual([
      'adafruit-perma-proto-quarter', 'adafruit-perma-proto-half', 'adafruit-perma-proto-full', 'roth-re200-hp', 'roth-re200-lf', 'roth-re212-hp',
      'busboard-st1', 'busboard-st1-d', 'generic-proto-board-40x60', 'generic-proto-board-50x70', 'generic-proto-board-70x90', 'generic-proto-board-80x120',
    ]);
    for (const part of boards) {
      const layout = prototypeBoardLayout(part); const message = part.id;
      if (!layout) throw new Error(`${part.id} has no layout`);
      const [L, W, t, e, x0, y0, d] = ['L', 'W', 't', 'e', 'x0', 'y0', 'd'].map(key => dimension(part, key)) as [number, number, number, number, number, number, number];
      // the dimensions are the layout's, the grid at the 0.1" pitch, as many holes as the attributes say
      expect([layout.outline.L, layout.outline.W, layout.outline.t, layout.grid.pitch, layout.grid.x0, layout.grid.y0, layout.drill], message).toEqual([L, W, t, e, x0, y0, d]);
      expect(e, message).toBe(2.54);
      expect(part.attributes['grid'], message).toBe(`${layout.grid.columns} × ${layout.grid.rows}`);
      expect(Number(part.attributes['holes']), message).toBe(layout.holes.length);
      // every hole at its grid position, once, addressable by (column, row) and by its label; its pad inside the outline
      const pad = Math.max(layout.pads.top?.size ?? 0, layout.pads.bottom?.size ?? 0);
      expect(pad, message).toBeGreaterThan(d);
      const seen = new Set<string>();
      for (const hole of layout.holes) {
        const where = `${message}: (${hole.column}, ${hole.row})`;
        expect([hole.x, hole.y], where).toEqual([expect.closeTo(x0 + hole.column * e, 6), expect.closeTo(y0 + hole.row * e, 6)]);
        expect(layout.hole(hole.column, hole.row), where).toBe(hole);
        expect(layout.point(hole.column, hole.row), where).toEqual({ x: hole.x, y: hole.y });
        if (hole.label) expect(layout.holeByLabel(hole.label), where).toBe(hole);
        expect(hole.x - pad / 2, where).toBeGreaterThan(0); expect(hole.x + pad / 2, where).toBeLessThan(L);
        expect(hole.y - pad / 2, where).toBeGreaterThan(0); expect(hole.y + pad / 2, where).toBeLessThan(W);
        seen.add(`${hole.column},${hole.row}`);
      }
      expect(seen.size, message).toBe(layout.holes.length);
      expect(layout.hole(-1, 0), message).toBeUndefined(); expect(layout.hole(layout.grid.columns, 0), message).toBeUndefined();
      const labels = layout.holes.flatMap(hole => hole.label ? [hole.label] : []);
      expect(new Set(labels).size, message).toBe(labels.length);
      // each trace links two drilled neighbours, one pitch apart; the nets are what the traces connect, and every hole knows its net
      for (const trace of layout.traces) {
        const [a, b] = [layout.hole(...trace.from), layout.hole(...trace.to)];
        expect(a && b && Math.hypot(b.x - a.x, b.y - a.y), `${message}: trace`).toBeCloseTo(e, 6);
        expect(trace.width, `${message}: trace`).toBeGreaterThan(0);
      }
      const connected = prototypeBoardConnections(layout).map(group => group.map(([column, row]) => `${column},${row}`).join(' ')).sort();
      expect(layout.nets.map(net => net.holes.map(([column, row]) => `${column},${row}`).join(' ')).sort(), message).toEqual(connected);
      expect(new Set(layout.nets.map(net => net.id)).size, message).toBe(layout.nets.length);
      for (const net of layout.nets) for (const [column, row] of net.holes) expect(layout.hole(column, row)?.net, `${message}: ${net.id}`).toBe(net.id);
      expect(layout.holes.filter(hole => hole.net !== null).length, message).toBe(layout.nets.reduce((sum, net) => sum + net.holes.length, 0));
      // the mounting holes inside the outline and clear of every hole, at the diameter the dimensions give
      for (const mount of layout.mountingHoles) {
        expect(mount.d, message).toBe(dimension(part, 'dm'));
        expect(mount.x - mount.d / 2 > 0 && mount.x + mount.d / 2 < L && mount.y - mount.d / 2 > 0 && mount.y + mount.d / 2 < W, message).toBe(true);
        for (const hole of layout.holes) expect(Math.hypot(hole.x - mount.x, hole.y - mount.y), `${message}: mounting hole × (${hole.column}, ${hole.row})`).toBeGreaterThan(mount.d / 2 + d / 2);
      }
      // the attributes say what the layout has
      expect(part.attributes['plating'], message).toBe(layout.plated ? 'plated through' : 'unplated');
      expect(part.attributes['copper'], message).toBe(layout.pads.top ? 'both sides' : 'one side');
      if (!layout.pads.top) expect(layout.plated, `${message}: a single-sided board's holes are unplated`).toBe(false);
      const pattern = part.attributes['pattern'];
      if (pattern === 'isolated pads') expect(layout.nets, message).toEqual([]);
      if (pattern === 'linked pads') expect(layout.nets.map(net => [net.kind, net.holes.length]), message).toEqual([['linked', layout.holes.length]]);
      if (pattern === 'strips') for (const net of layout.nets) expect(new Set(net.holes.map(([, row]) => row)).size, `${message}: ${net.id} along X`).toBe(1);
    }

    // the Perma-Protos as Adafruit's EAGLE files and pages give them: two 5-hole strips per column, four rails the board's length,
    // printed A1 to J<n> and + / − rails, the mounting holes the published distance apart
    for (const [id, columns, spacing] of [['adafruit-perma-proto-quarter', 15, 35.56], ['adafruit-perma-proto-half', 30, 73.66], ['adafruit-perma-proto-full', 60, 74.93]] as const) {
      const layout = prototypeBoardLayout(findPart(id) as Part); if (!layout) throw new Error(id);
      expect(layout.holes.length, id).toBe(columns * 14);
      expect(layout.nets.filter(net => net.kind === 'strip').map(net => net.holes.length), id).toEqual(Array.from({ length: 2 * columns }, () => 5));
      expect(layout.nets.filter(net => net.kind === 'rail').map(net => [net.id, net.holes.length]).sort(), id)
        .toEqual([['rail bottom +', columns], ['rail bottom -', columns], ['rail top +', columns], ['rail top -', columns]]);
      expect([layout.holeByLabel('A1'), layout.holeByLabel('E1'), layout.holeByLabel('F1'), layout.holeByLabel(`J${columns}`)].map(hole => hole && [hole.column, hole.row]), id)
        .toEqual([[0, 3], [0, 7], [0, 10], [columns - 1, 14]]);
      expect(layout.hole(0, 3)?.net, id).toBe(layout.hole(0, 7)?.net);
      expect(layout.hole(0, 7)?.net, id).not.toBe(layout.hole(0, 10)?.net);
      expect(layout.hole(0, 8), `${id}: the middle channel is undrilled`).toBeUndefined();
      expect(layout.holeByLabel('bottom + 1')?.row, id).toBe(0);
      const xs = layout.mountingHoles.map(mount => mount.x);
      for (let i = 1; i < xs.length; i++) expect((xs[i] ?? 0) - (xs[i - 1] ?? 0), id).toBeCloseTo(spacing, 2);
    }
    // the Roth cards' 61 × 38 grid fills Roth's drawing: 152.40 × 93.98 mm between the outer holes, 3.86–3.89 and 3.07–3.15 mm margins
    for (const id of ['roth-re200-hp', 'roth-re200-lf', 'roth-re212-hp']) {
      const part = findPart(id) as Part; const layout = prototypeBoardLayout(part); if (!layout) throw new Error(id);
      const last = layout.point(60, 37);
      expect([last.x - layout.grid.x0, last.y - layout.grid.y0], id).toEqual([expect.closeTo(152.4, 6), expect.closeTo(93.98, 6)]);
      expect([dimension(part, 'L') - last.x, dimension(part, 'W') - last.y], id).toEqual([expect.closeTo(3.89, 6), expect.closeTo(3.07, 6)]);
    }
    // BusBoard's strips: 19 along X, the four mounting holes on the grid 2.800" × 1.600" apart breaking strips 2 and 18
    for (const id of ['busboard-st1', 'busboard-st1-d']) {
      const layout = prototypeBoardLayout(findPart(id) as Part); if (!layout) throw new Error(id);
      expect(layout.holes.length, id).toBe(31 * 19 - 4);
      expect(layout.nets.filter(net => net.holes.length === 31).length, id).toBe(17);
      expect(layout.nets.filter(net => net.holes.length === 27).map(net => net.holes[0]?.[1]), id).toEqual([1, 17]);
      const xs = layout.mountingHoles.map(mount => mount.x); const ys = layout.mountingHoles.map(mount => mount.y);
      expect([Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)], id).toEqual([expect.closeTo(71.12, 6), expect.closeTo(40.64, 6)]);
    }
  });

  it('keeps the rendered model of every part with an STL preview next to its SCAD source', () => {
    const withStl = parts.filter(part => part.preview.kind === 'stl');
    expect(withStl.map(part => part.id)).toContain('bic-j25-mini-lighter');
    for (const part of withStl) for (const extension of ['scad', 'stl'] as const) {
      const path = partAssetPath(part, extension);
      expect(path && existsSync(root(path)), `${part.id}.${extension}`).toBe(true);
    }
  });

  it('keeps the library’s lighter dimensions equal to its SCAD model', () => {
    const lighter = findPart('bic-j25-mini-lighter');
    const scad = readFileSync(root('parts/everyday-objects/bic-j25-mini-lighter.scad'), 'utf8');
    const value = (name: string) => Number(new RegExp(`^${name} = ([\\d.]+);`, 'm').exec(scad)?.[1]);
    if (!lighter) throw new Error('Expected the lighter');
    expect([dimension(lighter, 'height'), dimension(lighter, 'width'), dimension(lighter, 'thickness'), dimension(lighter, 'bodyHeight'), dimension(lighter, 'profileExponent')])
      .toEqual([value('HEIGHT'), value('WIDTH'), value('THICKNESS'), value('BODY_H'), value('PROFILE_N')]);
  });

  it('keeps the EMEET PIXY’s library dimensions equal to its SCAD models and their rendered STLs', () => {
    const scadValue = (file: string) => {
      const scad = readFileSync(root(file), 'utf8');
      return (name: string) => Number(new RegExp(`^${name} = ([\\d.]+);`, 'm').exec(scad)?.[1]);
    };
    // The bounding box of a binary STL, to check that the STL beside each SCAD file was rendered from it as it is now.
    const stlSize = (file: string) => {
      const stl = readFileSync(root(file)); const count = stl.readUInt32LE(80);
      const min = [Infinity, Infinity, Infinity]; const max = [-Infinity, -Infinity, -Infinity];
      for (let i = 0; i < count; i++) for (let k = 0; k < 9; k++) {
        const v = stl.readFloatLE(84 + i * 50 + 12 + k * 4); const axis = k % 3;
        min[axis] = Math.min(min[axis] ?? v, v); max[axis] = Math.max(max[axis] ?? v, v);
      }
      return max.map((v, axis) => v - (min[axis] ?? 0));
    };
    const camera = findPart('emeet-pixy-camera'); const clip = findPart('emeet-pixy-monitor-clip');
    if (!camera || !clip) throw new Error('Expected the EMEET PIXY and its clip');
    const cam = scadValue('parts/webcams/emeet-pixy-camera.scad');
    expect(['width', 'depth', 'height', 'thread', 'baseDiameter', 'socketDepth'].map(key => dimension(camera, key)))
      .toEqual(['WIDTH', 'DEPTH', 'HEIGHT', 'SOCKET_D', 'BASE_D', 'SOCKET_DEPTH'].map(cam));
    const base = scadValue('parts/webcams/emeet-pixy-monitor-clip.scad');
    expect(['width', 'depth', 'seatHeight', 'thread', 'studLength', 'studFromFront', 'topThickness', 'plateWidth', 'plateLength', 'flapThickness', 'knuckleWidth', 'legThickness'].map(key => dimension(clip, key)))
      .toEqual(['WIDTH', 'DEPTH', 'STACK_H', 'STUD_D', 'STUD_L', 'STUD_FROM_FRONT', 'TOP_T', 'PLATE_W', 'PLATE_L', 'FLAP_T', 'KNUCKLE_W', 'LEG_T'].map(base));
    expect(dimension(clip, 'height')).toBe(base('STACK_H') + base('STUD_L'));
    // the rendered models are the library's size (the camera's curves are faceted, so to a tenth of a millimetre)
    for (const [part, file] of [[camera, 'parts/webcams/emeet-pixy-camera.stl'], [clip, 'parts/webcams/emeet-pixy-monitor-clip.stl']] as const)
      stlSize(file).forEach((size, axis) => expect(size, `${part.id} ${'xyz'[axis] ?? ''}`).toBeCloseTo(dimension(part, ['width', 'depth', 'height'][axis] ?? ''), 1));
    // the camera screws onto the clip: the same thread, a socket deeper than the stud, and the stud inside the clip's outline
    expect(dimension(clip, 'thread')).toBe(dimension(camera, 'thread'));
    expect(dimension(clip, 'studLength')).toBeLessThan(dimension(camera, 'socketDepth'));
    expect(dimension(clip, 'studFromFront') + dimension(clip, 'plateLength') / 2).toBeLessThan(dimension(clip, 'depth') - dimension(clip, 'topThickness'));
    expect(dimension(clip, 'plateLength') / 2).toBeLessThan(dimension(clip, 'studFromFront') - dimension(clip, 'flapThickness'));
  });

  it('links models to the library: the plank connector’s screw sizes and the cigarette case’s lighter', () => {
    const screwHoles = plankConnector.controls.find(control => control.key === 'screwHoles');
    expect(screwHoles?.part).toEqual({ family: 'screw', attribute: 'thread', filter: null });
    // every screw size offered has screws in the library, and the clearance holes are the library's ISO 273 table
    for (const option of screwHoles?.options ?? []) if (option.value !== 'none') expect(parts.some(part => part.attributes['thread'] === option.value), option.value).toBe(true);
    expect(Object.keys(ISO_273_CLEARANCE_HOLES)).toEqual(Object.keys(METRIC_THREADS));
    const m3 = findPart('iso-4762-m3x10');
    if (!m3) throw new Error('Expected ISO 4762 M3 × 10');
    expect(partUsage(m3)).toEqual([{ modelId: 'plank-connector', modelTitle: plankConnector.title, via: 'Screw holes', kind: 'model' },
      // the toggle latch links it by its thread and as a machine screw it offers
      { modelId: 'toggle-latch', modelTitle: 'Toggle latch', via: 'Thread', kind: 'model' }, { modelId: 'toggle-latch', modelTitle: 'Toggle latch', via: 'Machine screw', kind: 'model' },
      // the treat dispenser shows its bearing cap's screws in its assembly
      { modelId: 'treat-dispenser', modelTitle: 'PET-bottle treat dispenser', via: 'Assembly preview', kind: 'model' }]);
    const lighter = findPart('bic-j25-mini-lighter');
    if (!lighter) throw new Error('Expected the lighter');
    expect(partUsage(lighter)).toEqual([{ modelId: 'cigarette-case', modelTitle: cigaretteCase.title, via: 'Assembly preview', kind: 'model' }, { modelId: 'magnetic-lighter-keychain', modelTitle: 'Magnetic lighter keychain', via: 'Assembly preview', kind: 'model' }]);
    const bearing = findPart('bearing-608');
    if (!bearing) throw new Error('Expected the 608 bearing');
    expect(partUsage(bearing)).toEqual([]);
    // a part-linked control of any model names a family of the library, and its options exist there
    for (const model of models) for (const control of model.controls) if (control.part) {
      const linked = control.part;
      expect(partFamilies.map(family => family.id), `${model.id}.${control.key}`).toContain(linked.family);
      for (const option of control.options ?? []) {
        const exists = parts.some(part => part.family === linked.family && (linked.attribute ? part.attributes[linked.attribute] === option.value : part.id === option.value));
        expect(exists || option.value === 'none', `${model.id}.${control.key} = ${option.value}`).toBe(true);
      }
    }
  });
});
