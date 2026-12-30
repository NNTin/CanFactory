import { describe, expect, it } from 'vitest';
import { formatHash, parseHash, partLink, type Route } from './route.ts';

describe('hash routes', () => {
  it('round-trips every page through the hash', () => {
    const routes: Route[] = [
      { view: 'concepts', concept: 'catio', subassembly: null }, { view: 'concepts', concept: 'catio', subassembly: 'window-insert' },
      { view: 'concepts', concept: 'catio', subassembly: 'tunnel', instance: 'tunnel 2' }, { view: 'catio-planner' },
      { view: 'models', model: null }, { view: 'models', model: 'plank-connector' },
      { view: 'parts', family: null, part: null, filters: {} }, { view: 'parts', family: 'screw', part: null, filters: { thread: 'M3', q: 'din 912' } },
      { view: 'parts', family: 'magnet', part: 'supermagnete-s-06-02-n', filters: {} },
      { view: 'buy-list' }, { view: 'disclosure' }, { view: 'privacy' }, { view: 'calibration' },
    ];
    for (const route of routes) expect(parseHash(formatHash(route))).toEqual(route);
    expect(formatHash({ view: 'parts', family: 'screw', part: null, filters: { thread: 'M2.5', head: '' } })).toBe('#/parts/screw?thread=M2.5');
  });

  it('names no page for an empty or unknown hash (the app then opens the model library)', () => {
    expect(parseHash('')).toBeNull();
    expect(parseHash('#/somewhere')).toBeNull();
    expect(parseHash('#/concepts/catio/unknown')).toBeNull();
    expect(parseHash('#/buy-list/extra')).toBeNull();
    expect(parseHash('#/calibration/extra')).toBeNull();
    expect(formatHash({ view: 'buy-list' })).toBe('#/buy-list');
    expect(formatHash({ view: 'calibration' })).toBe('#/calibration');
    expect(parseHash('#/calibration')).toEqual({ view: 'calibration' });
    // A calibration section link keeps naming the calibration page; the page reads the section itself.
    expect(parseHash('#/calibration?section=for-ai-agents')).toEqual({ view: 'calibration' });
    expect(formatHash({ view: 'catio-planner' })).toBe('#/concepts/catio/planner');
    expect(formatHash({ view: 'concepts', concept: 'catio', subassembly: 'window-insert' })).toBe('#/concepts/catio/window-insert');
    expect(formatHash({ view: 'concepts', concept: 'catio', subassembly: 'tunnel', instance: 'tunnel-2' })).toBe('#/concepts/catio/tunnel/tunnel-2');
  });

  it('links a part-linked option to its part, or to every part with that attribute value', () => {
    expect(partLink({ family: 'screw', attribute: 'thread' }, 'M3')).toBe('#/parts/screw?thread=M3');
    expect(partLink({ family: 'magnet', attribute: null }, 'supermagnete-s-06-02-n')).toBe('#/parts/magnet/supermagnete-s-06-02-n');
  });
});
