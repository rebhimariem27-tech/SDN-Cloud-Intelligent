// The packets on the map. One canvas over the drawing: hundreds of moving SVG
// nodes would cost far more. The busier a link, the closer its packets.
import { still } from './motion.js';

const SPEED = 190, JAM = 70;     // map units per second, on a free and on a full link
const RATE = 9;                  // packets drawn per second on a full link
const STEP = 4;                  // map units between two points of a path

// Points at a regular distance, so that a packet moves at a constant speed.
function regular(points) {
  const found = [];
  let rest = 0;
  for (let i = 1; i < points.length; i++) {
    const p = points[i - 1], q = points[i], length = Math.hypot(q.x - p.x, q.y - p.y);
    if (!length) continue;
    const nx = -(q.y - p.y) / length, ny = (q.x - p.x) / length;
    let d = rest;
    for (; d < length; d += STEP) found.push({ x: p.x + (q.x - p.x) * d / length, y: p.y + (q.y - p.y) * d / length, nx, ny });
    rest = d - length;
  }
  return found;
}

export class Traffic {
  constructor(canvas, width) {
    this.canvas = canvas;
    this.pen = canvas.getContext('2d');
    this.width = width;
    this.lanes = new Map();
    this.sparks = [];
    this.rings = [];
    this.comets = [];
    this.lost = 0;               // packets lost per second, all links together
    this.flowing = false;
    this.slow = false;           // live network: half the images, to spare the PC
    this.visible = true;
    this.recolor();
    // The packets are pixels: they are made again when the theme changes
    new MutationObserver(() => this.recolor()).observe(document.documentElement, { attributeFilter: ['data-theme'] });
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => this.recolor());
    this.tick = this.tick.bind(this);
    new ResizeObserver(() => this.resize()).observe(canvas);
    new IntersectionObserver(([entry]) => { this.visible = entry.isIntersecting; this.wake(); }).observe(canvas);
    document.addEventListener('visibilitychange', () => this.wake());
  }

  recolor() {
    const styles = getComputedStyle(this.canvas), read = name => styles.getPropertyValue(name).trim();
    this.color = Object.fromEntries(['load-high', 'bad', 'warn', 'path', 'good'].map(n => [n, read(`--${n}`)]));
    // On a dark ground a packet shines, on a light one it is a full dot
    this.shine = read('--dot-core') === 'white';
    this.sprites = Object.fromEntries(Object.entries(this.color).map(([name, color]) => [name, this.sprite(color)]));
    this.draw();
  }

  sprite(color) {
    const node = document.createElement('canvas');
    node.width = node.height = 48;
    const pen = node.getContext('2d'), glow = pen.createRadialGradient(24, 24, 0, 24, 24, 24);
    glow.addColorStop(0, `color-mix(in srgb, ${color} ${this.shine ? 75 : 30}%, transparent)`);
    glow.addColorStop(0.45, `color-mix(in srgb, ${color} ${this.shine ? 22 : 8}%, transparent)`);
    glow.addColorStop(1, `color-mix(in srgb, ${color} 0%, transparent)`);
    pen.fillStyle = glow;
    pen.fillRect(0, 0, 48, 48);
    pen.fillStyle = this.shine ? `color-mix(in srgb, ${color} 45%, white)` : `color-mix(in srgb, ${color} 55%, black)`;
    pen.beginPath();
    pen.arc(24, 24, 8, 0, 7);
    pen.fill();
    return node;
  }

  resize() {
    const density = Math.min(2, devicePixelRatio || 1), { clientWidth, clientHeight } = this.canvas;
    this.canvas.width = clientWidth * density;
    this.canvas.height = clientHeight * density;
    this.scale = clientWidth * density / this.width;
    this.draw();
  }

  path(key, points) {
    this.lanes.set(key, { points: regular(points), dots: [], due: Math.random(), load: 0, speed: SPEED, tone: 'load-high', shift: 0 });
  }

  forget(prefix) {
    for (const key of this.lanes.keys()) if (key.startsWith(prefix)) this.lanes.delete(key);
  }

  set(key, { load, tone = 'load-high', shift = 0, cut = false }) {
    const lane = this.lanes.get(key);
    if (!lane) return;
    // The packets of a cable that is cut fall
    if (cut && !lane.cut && this.flowing) for (const d of lane.dots) this.spark(lane, d);
    if (cut) lane.dots = [];
    Object.assign(lane, { load, tone, shift, cut });
  }

  // Packets already in place, for an image that does not move or after a jump.
  settle() {
    for (const lane of this.lanes.values()) {
      lane.dots = [];
      if (!lane.load) continue;
      lane.speed = lane.tone === 'bad' ? JAM : SPEED;
      const gap = lane.speed / (RATE * lane.load), total = lane.points.length * STEP;
      for (let d = total - gap * 0.4; d > 0; d -= gap) lane.dots.push(d);
    }
    this.draw();
  }

  spark(lane, d, tone = 'bad') {
    const p = lane.points[Math.min(lane.points.length - 1, Math.max(0, Math.floor(d / STEP)))];
    if (!p || this.sparks.length > 220) return;
    this.sparks.push({ x: p.x, y: p.y, vx: (Math.random() - 0.5) * 90, vy: -30 - Math.random() * 60, age: 0, tone });
  }

  ring(x, y, tone, size = 46) {
    if (still()) return;
    this.rings.push({ x, y, tone, size, age: 0 });
    this.wake();
  }

  // A bright head that follows the new path of a flow, and leaves it lit.
  comet(points) {
    if (still()) return;
    this.comets.push({ points: regular(points), age: 0 });
    if (this.comets.length > 6) this.comets.shift();
    this.wake();
  }

  wake() {
    if (this.raf || document.hidden || !this.visible) return;
    this.last = performance.now();
    this.raf = requestAnimationFrame(this.tick);
  }

  tick(now) {
    this.raf = null;
    if (document.hidden || !this.visible) return;
    const passed = now - this.last;
    const effects = this.sparks.length + this.rings.length + this.comets.length;
    if (!(this.flowing && !still()) && !effects) { this.draw(); return; }
    if (!this.slow || passed > 30) {
      this.last = now;
      this.move(Math.min(0.05, Math.max(0, passed) / 1000));
      this.draw();
    }
    this.raf = requestAnimationFrame(this.tick);
  }

  move(dt) {
    if (this.flowing && !still()) {
      const full = [];
      for (const lane of this.lanes.values()) {
        const total = lane.points.length * STEP;
        lane.speed += ((lane.tone === 'bad' ? JAM : SPEED) - lane.speed) * Math.min(1, dt * 3);
        for (let i = 0; i < lane.dots.length; i++) lane.dots[i] += lane.speed * dt;
        while (lane.dots[0] >= total) lane.dots.shift();
        lane.due += RATE * lane.load * dt;
        if (lane.due >= 1) { lane.dots.push(0); lane.due = Math.random() * 0.3; }
        if (lane.load > 0.9) full.push(lane);
      }
      // Lost packets leave the queue at the entrance of a full link
      if (this.lost && full.length && Math.random() < dt * Math.min(40, 4 + this.lost / 8)) {
        this.spark(full[Math.floor(Math.random() * full.length)], 4);
      }
    }
    for (const s of this.sparks) { s.age += dt; s.vy += 260 * dt; s.x += s.vx * dt; s.y += s.vy * dt; }
    this.sparks = this.sparks.filter(s => s.age < 0.9);
    for (const list of [this.rings, this.comets]) for (const item of list) item.age += dt;
    this.rings = this.rings.filter(r => r.age < 0.9);
    this.comets = this.comets.filter(c => c.age < 3.4);
  }

  draw() {
    const { pen, canvas, scale } = this;
    if (!scale) return;
    pen.setTransform(1, 0, 0, 1, 0, 0);
    pen.clearRect(0, 0, canvas.width, canvas.height);
    pen.setTransform(scale, 0, 0, scale, 0, 0);
    for (const c of this.comets) this.drawComet(c);
    for (const { points, dots, tone, shift } of this.lanes.values()) {
      const sprite = this.sprites[tone];
      for (const d of dots) {
        const p = points[Math.floor(d / STEP)];
        if (p) pen.drawImage(sprite, p.x + p.nx * shift - 7, p.y + p.ny * shift - 7, 14, 14);
      }
    }
    for (const s of this.sparks) {
      pen.globalAlpha = 1 - s.age / 0.9;
      pen.drawImage(this.sprites[s.tone], s.x - 7, s.y - 7, 14, 14);
    }
    for (const { x, y, tone, size, age } of this.rings) {
      const share = age / 0.9;
      pen.globalAlpha = (1 - share) ** 1.5;
      pen.strokeStyle = this.color[tone];
      pen.lineWidth = 1 + 5 * (1 - share);
      pen.beginPath();
      pen.arc(x, y, 8 + size * (1 - (1 - share) ** 3), 0, 7);
      pen.stroke();
    }
    pen.globalAlpha = 1;
  }

  drawComet({ points, age }) {
    const { pen } = this;
    const head = Math.floor(points.length * Math.min(1, 1 - (1 - Math.min(1, age / 1.5)) ** 2));
    const line = (from, to) => {
      pen.beginPath();
      for (let i = Math.max(0, from); i < to; i++) pen.lineTo(points[i].x, points[i].y);
      pen.stroke();
    };
    pen.lineCap = pen.lineJoin = 'round';
    pen.strokeStyle = this.color.path;
    const fade = Math.min(1, (3.4 - age) / 1.4);
    pen.globalAlpha = 0.5 * fade;
    pen.lineWidth = 9;
    line(0, head);
    if (age < 1.6) {
      pen.globalAlpha = 0.9;
      pen.lineWidth = 5;
      line(head - 22, head);
      const p = points[head - 1];
      pen.globalAlpha = 1;
      if (p) pen.drawImage(this.sprites.path, p.x - 20, p.y - 20, 40, 40);
    }
    pen.globalAlpha = 1;
  }
}
