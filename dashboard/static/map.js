// The Fat-Tree: 20 switches, their links and the hosts, drawn once and then
// updated every second.
import { escape, mbps, percent } from './format.js';

const NS = 'http://www.w3.org/2000/svg';
const WIDTH = 1200, HEIGHT = 560;
const ROWS = { c: 36, a: 206, e: 364, host: 478 };
const PLATE = { width: 84, height: 34 };     // front of a switch
const STEPS = 24;                            // points of a curved cable
const POD = 268, GAP = 24, LEFT = 40;

function make(tag, attributes, parent, text) {
  const node = document.createElementNS(NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  parent?.append(node);
  return node;
}

const podX = pod => LEFT + (pod - 1) * (POD + GAP);

function place(name) {
  if (name[0] === 'c') return { x: 210 + (Number(name[1]) - 1) * 260, y: ROWS.c };
  const [pod, index] = name.slice(1).split('_').map(Number);
  return { x: podX(pod) + (index === 1 ? 70 : POD - 70), y: ROWS[name[0]] };
}

// A cable leaves its port straight, then bends towards the other switch.
function curve(a, b) {
  const pull = (b.y - a.y) * 0.42;
  const at = t => {
    const u = 1 - t, k = [u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t];
    return {
      x: (k[0] + k[1]) * a.x + (k[2] + k[3]) * b.x,
      y: k[0] * a.y + k[1] * (a.y + pull) + k[2] * (b.y - pull) + k[3] * b.y,
    };
  };
  const list = Array.from({ length: STEPS + 1 }, (_, i) => at(i / STEPS));
  return list.map((p, i) => {
    const q = list[Math.max(0, i - 1)], r = list[Math.min(STEPS, i + 1)];
    const length = Math.hypot(r.x - q.x, r.y - q.y);
    return { ...p, nx: -(r.y - q.y) / length, ny: (r.x - q.x) / length };
  });
}

// The two directions of a link run side by side, each on its own offset.
function trace(cable, shift = 0, back = false) {
  const list = cable.map(p => `${(p.x + p.nx * shift).toFixed(1)} ${(p.y + p.ny * shift).toFixed(1)}`);
  return `M${(back ? list.reverse() : list).join('L')}`;
}

export class NetworkMap {
  constructor(box, links, { onLink, tip }) {
    this.links = links;
    this.tip = tip;
    box.replaceChildren();
    this.svg = make('svg', { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: 'group', 'aria-label': 'Topologie fat-tree' });
    box.append(this.svg);
    for (let pod = 1; pod <= 4; pod++) {
      make('rect', { class: 'pod', x: podX(pod), y: 168, width: POD, height: 380, rx: 10 }, this.svg);
      make('text', { class: 'pod-name', x: podX(pod) + POD / 2, y: 532 }, this.svg, `Pod ${pod}`);
    }
    this.lines = links.map((link, i) => this.drawLink(link, i, onLink));
    this.hostLayer = make('g', {}, this.svg);
    this.ports = links.map(() => []);
    this.switches = {};
    for (const name of new Set(links.flat())) this.drawSwitch(name);
    this.hosts = {};
    this.tags = make('g', {}, this.svg);
    this.hostKey = null;
  }

  // Links leave a switch side by side, not from the same point.
  anchor(name, other, side) {
    const { x, y } = place(name);
    const mates = this.links.filter(l => l[side] === name).map(l => l[1 - side])
      .sort((p, q) => place(p).x - place(q).x);
    const step = mates.length > 2 ? 18 : 34;
    return { x: x + (mates.indexOf(other) - (mates.length - 1) / 2) * step, y: y + (side ? -1 : 1) * PLATE.height / 2 };
  }

  drawLink([upper, lower], index, onLink) {
    const a = this.anchor(upper, lower, 0), b = this.anchor(lower, upper, 1);
    const group = make('g', { class: 'link', tabindex: 0, role: 'button', 'aria-label': `Lien ${upper} – ${lower}` }, this.svg);
    const cable = curve(a, b);
    make('path', { class: 'halo', d: trace(cable) }, group);
    make('path', { class: 'cable', d: trace(cable) }, group);
    const lanes = [0, 1].map(way => {
      const lane = make('path', { class: 'lane' }, group);
      const moving = make('path', { class: 'moving' }, group);
      return { way, lane, moving };
    });
    const middle = cable[STEPS / 2];
    make('path', { class: 'cross', d: `M${middle.x - 6} ${middle.y - 6}l12 12m0 -12l-12 12` }, group);
    const pick = () => onLink(index);
    group.addEventListener('click', pick);
    group.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); }
    });
    this.tip.attach(group, () => this.linkTip(index));
    return { group, lanes, cable };
  }

  drawSwitch(name) {
    const { x, y } = place(name);
    const group = make('g', { class: 'switch' }, this.svg);
    make('rect', { class: 'plate', x: x - PLATE.width / 2, y: y - PLATE.height / 2, width: PLATE.width, height: PLATE.height, rx: 4 }, group);
    make('text', { x, y: y + 5 }, group, name);
    // One port per cable, lit by the traffic of its link
    this.links.forEach((link, i) => {
      const side = link.indexOf(name);
      if (side < 0) return;
      const at = this.anchor(name, link[1 - side], side);
      this.ports[i].push(make('rect', { class: 'port', x: at.x - 6, y: at.y - 4, width: 12, height: 8, rx: 1.5 }, group));
    });
    this.tip.attach(group, () => this.switchTip(name));
    this.switches[name] = group;
  }

  // Hosts h1 to h16 are always drawn; web replicas only once deployed.
  drawHosts(services) {
    const key = services.map(s => s.name).join();
    if (key === this.hostKey) return;
    this.hostKey = key;
    this.hostLayer.replaceChildren();
    this.hosts = {};
    for (let pod = 1; pod <= 4; pod++) {
      for (const index of [1, 2]) {
        const edge = `e${pod}_${index}`;
        const first = (pod - 1) * 4 + (index - 1) * 2 + 1;
        const items = [first, first + 1].map(n => ({ ip: `10.0.0.${n}`, label: `h${n}` }));
        for (const s of services) if (s.switch === edge) items.push({ ip: s.ip, label: s.name, web: true });
        const { x, y } = place(edge);
        const sizes = items.map(i => i.web ? 46 : 36);
        let left = x - (sizes.reduce((p, q) => p + q, 0) + 6 * (items.length - 1)) / 2;
        items.forEach((item, i) => {
          const center = left + sizes[i] / 2;
          left += sizes[i] + 6;
          const group = make('g', { class: 'host' + (item.web ? ' web' : '') }, this.hostLayer);
          make('line', { class: 'wire', x1: x + (i - (items.length - 1) / 2) * 24, y1: y + PLATE.height / 2, x2: center, y2: ROWS.host - 13 }, group);
          make('rect', { x: center - sizes[i] / 2, y: ROWS.host - 13, width: sizes[i], height: 26, rx: item.web ? 4 : 13 }, group);
          make('text', { x: center, y: ROWS.host + 4.5 }, group, item.label);
          this.tip.attach(group, () => this.hostTip(item));
          this.hosts[item.ip] = { group, item };
        });
      }
    }
  }

  // unit: rate drawn as a full link. With a known capacity, loads are shares.
  update(frame, { unit, capacity, chosen, route }) {
    this.frame = frame;
    this.capacity = capacity;
    const has = (list, from, to) => (list ?? []).some(([p, q]) => p === from && q === to);
    const onRoute = new Set((route ?? []).slice(1).map((name, i) => [route[i], name].sort().join()));
    this.tags.replaceChildren();

    this.links.forEach(([upper, lower], i) => {
      const { group, lanes, cable } = this.lines[i];
      const rates = frame.links[i];
      let full = false, soon = false, peak = 0;
      for (const { way, lane, moving } of lanes) {
        const load = rates ? Math.min(1, rates[way] / unit) : 0;
        const [from, to] = way ? [lower, upper] : [upper, lower];
        const hot = has(frame.congested, from, to), next = has(frame.expected, from, to);
        full ||= hot;
        soon ||= next;
        // Below this, a link only carries LLDP.
        const shown = rates && rates[way] > 0.05;
        if (shown) peak = Math.max(peak, load);
        const width = 2 + 5 * load;
        const shift = (way ? -1 : 1) * (width / 2 + 0.75);
        const d = trace(cable, shift, Boolean(way));
        lane.setAttribute('d', shown ? d : '');
        moving.setAttribute('d', shown && load > 0.12 ? d : '');
        moving.setAttribute('class', `moving${load > 0.6 ? ' fast' : ''}`);
        lane.setAttribute('class', `lane${hot ? ' hot' : ''}${next ? ' next' : ''}`);
        lane.style.strokeWidth = width;
        lane.style.stroke = `color-mix(in oklab, var(--load-high) ${Math.round(load * 100)}%, var(--load-low))`;
      }
      const down = !rates;
      for (const port of this.ports[i]) {
        port.setAttribute('class', `port${down ? ' down' : full ? ' full' : soon ? ' soon' : ''}`);
        port.style.fill = !down && !full && !soon && peak
          ? `color-mix(in oklab, var(--load-high) ${Math.round(peak * 100)}%, var(--load-low))` : '';
      }
      group.setAttribute('class', ['link', down && 'down', full && 'full', !full && soon && 'soon',
        i === chosen && 'chosen', onRoute.has([upper, lower].sort().join()) && 'route'].filter(Boolean).join(' '));
      if (capacity && !down && (full || soon)) {
        this.drawTag(cable[STEPS / 2], Math.max(...rates) / capacity, soon && !full);
      }
    });

    const off = new Set(frame.off);
    for (const [name, group] of Object.entries(this.switches)) {
      group.classList.toggle('off', off.has(name));
      group.classList.toggle('route', (route ?? []).includes(name));
    }
    const services = frame.services ?? [];
    this.drawHosts(services);
    for (const [ip, { group, item }] of Object.entries(this.hosts)) {
      const rates = frame.hosts[ip];
      group.classList.toggle('unknown', !rates && !item.web);
      group.classList.toggle('active', Boolean(rates) && rates[0] + rates[1] > 0.05);
      if (item.web) group.classList.toggle('sick', !services.find(s => s.ip === ip)?.healthy);
    }
  }

  drawTag({ x, y }, load, soon) {
    const group = make('g', { class: soon ? 'soon' : '', 'pointer-events': 'none' }, this.tags);
    make('rect', { class: 'tag-box', x: x - 23, y: y - 11, width: 46, height: 22, rx: 4 }, group);
    make('text', { class: 'tag', x, y: y + 5 }, group, percent(load));
  }

  rate(value) {
    return mbps(value) + (this.capacity ? `, ${percent(value / this.capacity)}` : '');
  }

  linkTip(i) {
    const [upper, lower] = this.links[i], rates = this.frame?.links[i];
    if (!rates) return `<b>${upper} – ${lower}</b>Lien coupé`;
    return `<b>${upper} – ${lower}</b>vers ${lower} : ${this.rate(rates[0])}<br>vers ${upper} : ${this.rate(rates[1])}`;
  }

  switchTip(name) {
    if (this.frame?.off.includes(name)) return `<b>${name}</b>Switch arrêté`;
    let total = 0, up = 0, count = 0;
    this.links.forEach((link, i) => {
      const side = link.indexOf(name);
      if (side < 0) return;
      count++;
      const rates = this.frame?.links[i];
      if (rates) { up++; total += rates[side ? 0 : 1]; }
    });
    const layer = { c: 'cœur', a: 'agrégation', e: 'accès' }[name[0]];
    return `<b>${name}, ${layer}</b>${up} liens actifs sur ${count}<br>Reçoit ${mbps(total)} des autres switches`;
  }

  hostTip({ ip, label, web }) {
    const rates = this.frame?.hosts[ip];
    const title = `<b>${escape(label)}, ${escape(ip)}</b>`;
    if (!rates) return title + (web ? 'Pas encore vu par le contrôleur' : "Pas encore découvert : il n'a rien envoyé");
    return `${title}Envoie ${mbps(rates[0])}<br>Reçoit ${mbps(rates[1])}`;
  }
}
