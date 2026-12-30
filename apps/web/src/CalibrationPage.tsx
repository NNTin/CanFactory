import { useEffect, type MouseEvent, type ReactNode } from 'react';
import { Bot, Camera, CircleCheck, CircleX, ExternalLink, Info, ListChecks, Printer, Table2 } from 'lucide-react';
import { BundleDiagram, CameraPathDiagram, HeightsAnglesDiagram, IntrinsicsDiagram, MetricDiagram, PHOTO_EXAMPLES, PhotoExample, PlacementRingsDiagram, PoseDiagram } from './CalibrationDiagrams.tsx';

/**
 * `#/calibration`: how to measure a real object with printed AprilTag markers and photos, for people without a computer-vision
 * background (epic #181). The page explains the method, guides placement and photography and says what to hand to an AI agent;
 * CanFactory itself never sees the photos. The marker generator (#184) and inventory (#185) fill the placeholder sections.
 *
 * Every section has a stable id. A section is linked as `#/calibration?section=<id>`: the router ignores the query (it still names
 * the calibration page), and the page scrolls to the section it names, so section links survive reloads and new tabs.
 */
export const CALIBRATION_SECTIONS = [
  { id: 'what-this-is', title: 'What this is' },
  { id: 'print-markers', title: 'Print markers' },
  { id: 'marker-inventory', title: 'Marker inventory' },
  { id: 'prepare-place-photograph', title: 'Prepare, place, photograph' },
  { id: 'for-ai-agents', title: 'For AI agents' },
] as const;
type SectionId = typeof CALIBRATION_SECTIONS[number]['id'];

const sectionHash = (id: SectionId) => `#/calibration?section=${id}`;
const sectionOf = (hash: string) => new URLSearchParams(hash.split('?')[1] ?? '').get('section');

/** The repository's documents on `develop`. Some are written alongside this page (#182, #194) and answer “not found” until they land. */
const REPO = 'https://github.com/NNTin/CanFactory/blob/develop';
const AGENT_DOCS = [
  { href: `${REPO}/docs/calibration.md`, title: 'Calibration format and conventions', path: 'docs/calibration.md', detail: 'Units, coordinate frames, corner order and what every field means.' },
  { href: `${REPO}/docs/schemas/calibration-session.schema.json`, title: 'JSON Schema', path: 'docs/schemas/calibration-session.schema.json', detail: 'The calibration session and marker inventory format, to validate against.' },
  { href: `${REPO}/docs/calibration-workflow.md`, title: 'Agent workflow', path: 'docs/calibration-workflow.md', detail: 'The steps from a photo folder to a measured STL, with the tool for each.' },
  { href: 'https://github.com/NNTin/CanFactory/tree/develop/.claude/skills', title: 'Agent skills', path: '.claude/skills/', detail: 'Instructions an agent follows for each calibration tool.' },
];

function scrollToSection(id: string, smooth: boolean) {
  const section = document.getElementById(id);
  if (!section) return;
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  section.scrollIntoView({ behavior: smooth && !reduce ? 'smooth' : 'auto', block: 'start' });
  // Move keyboard focus to the section's heading, so the next Tab continues from there.
  section.querySelector<HTMLElement>('h2')?.focus({ preventScroll: true });
}

function Section({ id, title, icon, children }: { id: SectionId; title: string; icon: ReactNode; children: ReactNode }) {
  return <section id={id} className="calibration-section" aria-labelledby={`${id}-title`}>
    <h2 id={`${id}-title`} tabIndex={-1}><span className="calibration-section-icon" aria-hidden="true">{icon}</span>{title}</h2>
    {children}
  </section>;
}

/** A checklist to tick while preparing; nothing is stored, it starts empty on every visit. */
function Checklist({ title, items }: { title: string; items: string[] }) {
  return <fieldset className="calibration-checklist">
    <legend><ListChecks size={15} aria-hidden="true" /> {title} checklist</legend>
    <ul>{items.map(item => <li key={item}><label><input type="checkbox" /> <span>{item}</span></label></li>)}</ul>
  </fieldset>;
}

function Figure({ children, caption }: { children: ReactNode; caption: string }) {
  return <figure className="calibration-figure">{children}<figcaption>{caption}</figcaption></figure>;
}

const CONCEPTS = [
  { title: 'Camera intrinsics', also: 'intrinsic calibration', diagram: <IntrinsicsDiagram />,
    text: 'The camera’s own geometry: its focal length, where the optical centre falls on the sensor, and how the lens bends straight lines. It belongs to the camera and lens at one zoom and focus, not to the scene, so it can be measured once and reused.' },
  { title: 'Camera pose', also: 'pose estimation', diagram: <PoseDiagram />,
    text: 'Where one photo was taken from: the camera’s position and the direction it pointed, relative to a tag. The four corners of a square of known size are enough for that. From a single tag it can be ambiguous, which is why many views are used.' },
  { title: 'Marker-based metric reconstruction', also: 'markers give the scale', diagram: <MetricDiagram />,
    text: 'All photos and all tags solved together: every camera’s pose and every tag’s pose, in millimetres. It needs only the tags’ sizes. Tags that several photos share tie those photos together. Nobody measures where the tags are.' },
  { title: 'Photogrammetry and bundle adjustment', also: 'the object’s shape', diagram: <BundleDiagram />,
    text: 'The object itself: thousands of surface features are matched between photos and triangulated into 3D. Bundle adjustment then refines every camera and point together until each point lands where it was seen in every photo. The tags fix the scale and check it.' },
];

const PREPARATION = [
  'Print at 100 % (“Actual size”), with no fit-to-page or scaling.',
  'Measure each tag’s black square with a ruler or caliper, and note the size if it differs from the nominal one.',
  'Mount every tag flat on rigid, matte board (foam board, cardboard, plywood): no bends, bubbles or curled corners.',
  'Use matte paper, and no laminate or shiny tape over a tag.',
  'Use each ID only once in a scene. A reprint of an ID keeps the same size.',
  'Use the phone’s main camera at 1×: not the ultra-wide or a fisheye lens, which the tools don’t support yet, and not digital zoom.',
  'Keep that same camera and zoom for every photo and, if the camera allows it, lock focus and exposure.',
  'Give the object something to match: a shiny or plain surface gets a removable matte spray or a few pieces of masking tape.',
];
const PLACEMENT = [
  'Surround the object on every side: an inner ring of tags close to it and an outer ring further out.',
  'Turn the tags to different angles; don’t line them up in a grid.',
  'Mix heights and tilts: some flat, some on blocks, some propped on wedges, so not every tag lies in one plane.',
  'Keep each tag’s black square and white margin uncovered.',
  'Nothing moves: tags, object and support stay put from the first photo to the last.',
  'Optional: lay one tag flat on the support and name it as the anchor, so the solution knows which way is up.',
];
const PHOTOGRAPHY = [
  'Walk all the way round the object, at two or three heights, about 15–20° between photos.',
  'Let every photo share most of its view (about 60–80 %) with the one before it.',
  'See at least two tags in every photo, better four or more.',
  'Get close enough that each tag is clearly readable in the photo, at least about 50 pixels across.',
  'Keep photos sharp: good light, hold still, and delete the blurry ones.',
  'Look at the tags from within about 60° of straight on, never edge-on.',
  'Avoid glare: diffuse light, no flash; if a tag shines, change your angle.',
  'Keep the original files at full resolution: no filters, crops or edits.',
];

const AUTOMATION: { step: string; who: string; status: string }[] = [
  { step: 'Explain the method, guide placement and photography', who: 'This page', status: 'Available' },
  { step: 'Print exact-size markers with a check ruler', who: 'This page', status: 'Coming soon' },
  { step: 'Keep the list of your markers and export it as JSON', who: 'This page, in your browser', status: 'Coming soon' },
  { step: 'Print, measure, place the markers and take the photos', who: 'You', status: 'Always by hand' },
  { step: 'Detect the tags and estimate the camera’s intrinsics', who: 'An AI agent with the calibration tools, on your computer', status: 'In development' },
  { step: 'Solve camera and marker poses together, with uncertainty', who: 'An AI agent with the calibration tools', status: 'In development' },
  { step: 'Reconstruct the surface (COLMAP and OpenMVS, installed separately; slow without a GPU)', who: 'An AI agent with the calibration tools', status: 'In development' },
  { step: 'Clean the mesh, validate its dimensions, export an STL', who: 'An AI agent with the calibration tools', status: 'In development' },
  { step: 'Decide whether the validation report is good enough', who: 'You', status: 'Always by hand' },
];

export function CalibrationPage() {
  useEffect(() => {
    const section = sectionOf(window.location.hash);
    if (section) scrollToSection(section, false);
    // A section link followed while the page is open (typed, from another link, or back and forward) changes only the query: the
    // route stays the same and the page stays mounted, so follow it here. The nav's own links replace the hash and fire no event.
    const follow = (event: HashChangeEvent) => {
      const next = sectionOf(new URL(event.newURL).hash);
      if (next) scrollToSection(next, true);
    };
    window.addEventListener('hashchange', follow);
    return () => { window.removeEventListener('hashchange', follow); };
  }, []);
  const follow = (id: SectionId) => (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    // Replace rather than push: moving within the page adds no history entry, and the address still names the section.
    window.history.replaceState(null, '', sectionHash(id));
    scrollToSection(id, true);
  };

  return <article className="calibration-page">
    <div className="page-heading"><div><div className="eyebrow">MEASURE WITH MARKERS</div><h1>Calibration</h1>
      <p>Measure a real object in millimetres from ordinary photos: print a few square markers, place them around it, take pictures, and hand them to an AI agent.</p></div></div>
    <div className="calibration-layout">
      <nav className="calibration-nav" aria-label="On this page">
        <span className="eyebrow">ON THIS PAGE</span>
        <ol>{CALIBRATION_SECTIONS.map(({ id, title }) => <li key={id}><a href={sectionHash(id)} onClick={follow(id)}>{title}</a></li>)}</ol>
      </nav>
      <div className="calibration-content">
        <Section id="what-this-is" title="What this is" icon={<Info size={18} />}>
          <p className="calibration-lede">An <strong>AprilTag</strong> is a printed black-and-white square, a bit like a simple QR code, that software can find in a photo and recognise by its number. CanFactory uses the <strong>tag36h11</strong> family: 587 different tags, numbered 0 to 586, designed so that one is almost never mistaken for another.</p>
          <dl className="calibration-points">
            <div><dt>Found precisely</dt><dd>Software finds each tag’s four corners to a fraction of a pixel, even in a busy photo. Those corners are the fixed points the rest is built on.</dd></div>
            <div><dt>A known size gives real millimetres</dt><dd>Photos alone have no scale: a mug and a model of the mug look the same. Once the software knows a tag’s black square is exactly 100 mm, every distance in the scene comes out in millimetres. The size of a tag is always its <em>black square’s</em> edge, not its white margin.</dd></div>
            <div><dt>Each tag shows where the camera was</dt><dd>The four corners of a square of known size tell the software the camera’s position and orientation relative to that tag.</dd></div>
            <div><dt>Shared tags link the photos</dt><dd>Two photos that see the same tag are tied together through it. Photos that see overlapping sets of tags form one connected network, so every photo can be placed in the same frame.</dd></div>
          </dl>
          <h3 className="calibration-subheading">Four ideas, from the camera to the object</h3>
          <ul className="calibration-concepts">{CONCEPTS.map(concept => <li key={concept.title} className="calibration-concept">
            {concept.diagram}
            <h4>{concept.title}</h4><span className="calibration-also">{concept.also}</span>
            <p>{concept.text}</p>
          </li>)}</ul>
          <aside className="calibration-callout" aria-label="What CanFactory does and does not do">
            <p><strong>CanFactory does not process your photos.</strong> Nothing is uploaded: this page explains the method, prints the markers and keeps their list. The reconstruction runs on your own computer, done by an AI agent with the calibration tools.</p>
            <p><strong>Markers give metric scale, not a position in the world.</strong> Everything is solved relative to one chosen marker, the anchor. The result says how big the object is and how its parts relate, not where in the room it stood, and “up” is only known if you say the anchor lies flat.</p>
          </aside>
        </Section>

        <Section id="print-markers" title="Print markers" icon={<Printer size={18} />}>
          <div className="calibration-placeholder" role="note">
            <p><strong>Coming soon:</strong> a generator for exact-size tag36h11 sheets, as a vector PDF with a ruler to check the print.</p>
            <p>Until then, any tag36h11 marker printed at a known size works: print at 100 %, then measure its black square.</p>
          </div>
        </Section>

        <Section id="marker-inventory" title="Marker inventory" icon={<Table2 size={18} />}>
          <div className="calibration-placeholder" role="note">
            <p><strong>Coming soon:</strong> a list of the markers you own (ID, size, serial and notes), kept in this browser and exported as JSON for the agent.</p>
            <p>Until then, write it down: for every marker its family, ID and black-square size in millimetres, and every ID only once.</p>
          </div>
        </Section>

        <Section id="prepare-place-photograph" title="Prepare, place, photograph" icon={<Camera size={18} />}>
          <p className="calibration-lede"><strong>Marker positions are solved from the photos, never measured.</strong> Put the markers wherever they help, at any angle and height, and leave them there until the last photo is taken. Only their sizes need to be known.</p>
          <h3 className="calibration-subheading">1. Prepare</h3>
          <p>Accurate markers start with an accurate print. A printer that scales the page by 3 % makes every measurement 3 % wrong, so check each sheet before you use it, and mount the tags flat: a bent tag has bent corners.</p>
          <Checklist title="Preparation" items={PREPARATION} />
          <h3 className="calibration-subheading">2. Place</h3>
          <p>Spread the markers all around the object, so every photo sees some of them. Two rings work well: small tags close to the object and larger ones further out, each turned differently. Raise and tilt some of them, so that not all of them lie in one plane.</p>
          <div className="calibration-figures">
            <Figure caption="From above: an inner and an outer ring, every tag turned differently."><PlacementRingsDiagram /></Figure>
            <Figure caption="From the side: flat, raised, tilted and steep tags at mixed heights."><HeightsAnglesDiagram /></Figure>
          </div>
          <Checklist title="Placement" items={PLACEMENT} />
          <h3 className="calibration-subheading">3. Photograph</h3>
          <p>Walk around the object in small steps, taking a photo at each, once low and once from higher up looking down. Each photo should overlap the previous one a lot: overlap is what lets the software connect them.</p>
          <div className="calibration-figures">
            <Figure caption="A camera path from above: two circles at two heights, neighbouring views overlapping."><CameraPathDiagram /></Figure>
          </div>
          <ul className="calibration-examples" aria-label="Good and bad photos of a tag">{PHOTO_EXAMPLES.map(example => <li key={example.id} className={example.good ? 'good' : 'bad'}>
            <PhotoExample id={example.id} title={example.title} />
            <strong>{example.good ? <CircleCheck size={14} aria-hidden="true" /> : <CircleX size={14} aria-hidden="true" />}<span>{example.good ? 'Do: ' : 'Avoid: '}{example.caption}</span></strong>
            <p>{example.detail}</p>
          </li>)}</ul>
          <Checklist title="Photography" items={PHOTOGRAPHY} />
        </Section>

        <Section id="for-ai-agents" title="For AI agents" icon={<Bot size={18} />}>
          <p>The reconstruction is done by an AI agent working with small, tested command-line tools on your computer. Give it:</p>
          <ol className="calibration-handover">
            <li><strong>The photo folder:</strong> the original files, unedited, at full resolution.</li>
            <li><strong>The marker inventory as JSON</strong> (<code>canfactory.marker-inventory</code>): the family, ID and black-square size in millimetres of every marker in the photos. Until the inventory is on this page, a written list does.</li>
            <li><strong>Optionally,</strong> what you want measured and how accurately, and the camera’s intrinsics if you have calibrated it.</li>
          </ol>
          <h3 className="calibration-subheading">Documents for the agent</h3>
          <ul className="calibration-docs">{AGENT_DOCS.map(doc => <li key={doc.path}>
            <a href={doc.href} target="_blank" rel="noreferrer">{doc.title} <ExternalLink size={12} aria-hidden="true" /><span className="sr-only"> (opens in a new tab)</span></a>
            <code>{doc.path}</code><p>{doc.detail}</p>
          </li>)}</ul>
          <p className="calibration-note">These documents are being written alongside this page; a link can show “not found” until it is published.</p>
          <h3 className="calibration-subheading">What is automated, and what is not</h3>
          <div className="calibration-table-wrap" tabIndex={0} role="region" aria-label="What is automated">
            <table className="calibration-table">
              <thead><tr><th scope="col">Step</th><th scope="col">Who does it</th><th scope="col">Status</th></tr></thead>
              <tbody>{AUTOMATION.map(row => <tr key={row.step}><td>{row.step}</td><td>{row.who}</td><td>{row.status}</td></tr>)}</tbody>
            </table>
          </div>
          <p>The validation reports every check as <strong>passed</strong>, <strong>failed</strong> or <strong>not checked</strong>, with the uncertainty of every pose. It never claims an accuracy it has not tested.</p>
        </Section>
      </div>
    </div>
  </article>;
}
