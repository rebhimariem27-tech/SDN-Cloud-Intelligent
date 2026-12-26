// Small charts. They are redrawn at the real width of their box, so the text
// keeps its size.
import { clock, describe } from './format.js';

// Shared by the curve and the heat map under it, so that they line up
export const GUTTER = 72, RIGHT = 10;
const HEAT = { top: 112, row: 5, gap: 8 };
const HEAT_END = HEAT.top + 32 * HEAT.row + HEAT.gap;
const HEIGHT = HEAT_END + 26;

const scaleX = (frames, left, right) => {
  const start = frames[0].t, span = Math.max(1, frames.at(-1).t - start);
  return t => left + (t - start) / span * (right - left);
};

// Keeps the highest value of each pixel: short peaks stay visible.
function points(frames, values, x, y) {
  const best = new Map();
  frames.forEach((frame, i) => {
    const column = Math.round(x(frame.t));
    if (!best.has(column) || values[i] > best.get(column)) best.set(column, values[i]);
  });
  return [...best].map(([column, value]) => `${column} ${y(value).toFixed(1)}`);
}

function ticks(frames, width) {
  const span = (frames.at(-1).t - frames[0].t) / 1000;
  const step = [15, 30, 60, 120, 300, 600, 1800, 3600].find(s => span / s <= Math.min(7, width / 90)) ?? 7200;
  const found = [];
  for (let t = Math.ceil(frames[0].t / 1000 / step) * step; t * 1000 <= frames.at(-1).t; t += step) found.push(t * 1000);
  return found;
}

// The part of the curve above the threshold is drawn in red.
let clips = 0;
function curve(line, base, limitY) {
  const area = `M${line[0].split(' ')[0]} ${base}L${line.join('L')}L${line.at(-1).split(' ')[0]} ${base}Z`;
  const shape = `<path class="area" d="${area}"/><path class="curve" d="M${line.join('L')}"/>`;
  if (!limitY) return shape;
  const id = `over${clips++ % 100}`;
  return `${shape}<clipPath id="${id}"><rect x="0" y="0" width="100%" height="${limitY}"/></clipPath>
    <g class="over" clip-path="url(#${id})">${shape}</g>`;
}

// Links between core and aggregation first, then those of the access switches.
function heatOrder(links) {
  const rows = links.map((link, i) => ({ i, key: (link[0][0] === 'c' ? '0' : '1') + link[1] + link[0] }));
  return rows.sort((p, q) => p.key < q.key ? -1 : 1).map(row => row.i);
}

const rowTop = n => HEAT.top + n * HEAT.row + (n > 15 ? HEAT.gap : 0);

export function heatRow(links, y) {
  const order = heatOrder(links);
  for (let n = 0; n < order.length; n++) if (y >= rowTop(n) && y < rowTop(n) + HEAT.row) return order[n];
  return null;
}

function heat(canvas, { frames, links, top, width }) {
  const styles = getComputedStyle(canvas), color = name => styles.getPropertyValue(name).trim();
  const key = [frames.length, frames[0].t, frames.at(-1).t, width, top, color('--surface')].join();
  if (canvas.dataset.key === key) return;
  canvas.dataset.key = key;
  const density = devicePixelRatio || 1;
  canvas.width = width * density;
  canvas.height = (HEAT_END - HEAT.top) * density;
  canvas.style.cssText = `top:${HEAT.top}px;width:${width}px;height:${HEAT_END - HEAT.top}px`;
  const pen = canvas.getContext('2d');
  pen.scale(density, density);
  const low = color('--load-low'), high = color('--load-high'), bad = color('--bad'), idle = color('--inset');
  const shades = Array.from({ length: 21 }, (_, i) => `color-mix(in oklab, ${high} ${i * 5}%, ${low})`);
  const x = scaleX(frames, GUTTER, width - RIGHT);
  const number = new Map(links.map((link, i) => [link.join(), i]));
  const hot = frames.map(f => new Set((f.congested ?? []).map(([p, q]) => number.get(`${p},${q}`) ?? number.get(`${q},${p}`))));
  heatOrder(links).forEach((i, n) => {
    const y = rowTop(n) - HEAT.top;
    pen.fillStyle = idle;
    pen.fillRect(GUTTER, y, width - RIGHT - GUTTER, HEAT.row - 1);
    // Before its discovery, a link is unknown, not cut
    const born = frames.findIndex(f => f.links[i]);
    frames.forEach((f, k) => {
      if (born < 0 || k < born) return;
      const rates = f.links[i];
      const load = rates ? Math.min(1, Math.max(rates[0], rates[1]) / top) : 0;
      if (rates && load * top <= 0.05) return;
      const from = Math.round(x(f.t)), to = k + 1 < frames.length ? Math.round(x(frames[k + 1].t)) : from;
      pen.fillStyle = !rates || hot[k].has(i) ? bad : shades[Math.round(load * 20)];
      // A cut link is a thin red line, a congested one fills its row
      pen.fillRect(from, rates ? y : y + 1.5, to - from, rates ? HEAT.row - 1 : 1.2);
    });
  });
}

// The playhead is apart from the drawing: it can move at every image without
// drawing the whole chart again.
function playhead(box, plot) {
  let head = box.querySelector('.playhead');
  if (!head) {
    head = document.createElement('div');
    head.className = 'playhead';
    head.innerHTML = '<i></i>';
    box.append(head);
  }
  box.plot = plot;
}

export function movePlayhead(box, t) {
  const { plot } = box, head = box.querySelector('.playhead');
  if (!plot || !head) return;
  const { frames, values, x, y } = plot;
  let i = Math.min(plot.last ?? 0, frames.length - 1);
  if (frames[i].t > t) i = 0;
  while (i < frames.length - 1 && frames[i + 1].t <= t) i++;
  plot.last = i;
  const p = frames[i], q = frames[i + 1], share = q ? (t - p.t) / (q.t - p.t) : 0;
  const value = values[i] + ((q ? values[i + 1] : values[i]) - values[i]) * share;
  head.style.transform = `translateX(${x(t).toFixed(1)}px)`;
  head.firstElementChild.style.transform = `translateY(${y(value).toFixed(1)}px)`;
  const ahead = box.querySelector('.ahead');
  if (ahead) ahead.style.transform = `scaleX(${(1 - x(t) / plot.width).toFixed(4)})`;
}

export function timeline(box, { frames, links, values, top, limit, events, unit }) {
  const width = box.clientWidth;
  if (frames.length < 2 || !width) { box.innerHTML = ''; box.plot = null; return; }
  if (!box.querySelector('canvas')) box.innerHTML = '<canvas aria-hidden="true"></canvas><div class="drawing"></div><div class="ahead"></div>';
  const left = GUTTER, right = width - RIGHT, base = 82, ceiling = 14;
  const x = scaleX(frames, left, right), y = v => base - Math.min(1, v / top) * (base - ceiling);
  playhead(box, { frames, values, x, y, width });
  const key = [frames.length, frames[0].t, frames.at(-1).t, width, top, limit, events.length].join();
  if (box.dataset.key !== key || !box.querySelector('.drawing svg')) {
    box.dataset.key = key;
    const line = points(frames, values, x, y);
    const level = (v, name, kind) => `${kind ? `<line class="${kind}" x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}"/>` : ''}
      <text class="axis" x="${left - 10}" y="${y(v) + 4}" text-anchor="end">${name}</text>`;
    const pins = events.filter(e => e.t >= frames[0].t && e.t <= frames.at(-1).t + 1000).map(e => {
      const { tone } = describe(e), at = Math.min(right, x(e.t));
      const shape = { bad: 'M-5 0 0 -5 5 0 0 5Z', warn: 'M0 -5 5 4-5 4Z', path: 'M-4 -4h8v8h-8Z', good: 'M0 -4a4 4 0 1 0 .01 0Z' }[tone];
      return `<path class="pin is-${tone}" transform="translate(${at.toFixed(1)} 97)" d="${shape}"/>`;
    });
    const long = frames.at(-1).t - frames[0].t >= 420000;
    box.querySelector('.drawing').innerHTML = `<svg viewBox="0 0 ${width} ${HEIGHT}" height="${HEIGHT}" aria-hidden="true">
      <line class="grid" x1="${left}" x2="${right}" y1="${base}" y2="${base}"/>
      ${curve(line, base, limit && y(limit))}
      ${limit ? level(limit, unit(limit), 'limit') : level(top, unit(top), 'grid')}
      ${level(0, '0')}
      ${pins.join('')}
      <text class="axis" x="${left - 10}" y="${rowTop(8) + 4}" text-anchor="end">Cœur</text>
      <text class="axis" x="${left - 10}" y="${rowTop(24) + 4}" text-anchor="end">Accès</text>
      ${ticks(frames, right - left).map(t => `<text class="axis" x="${x(t)}" y="${HEIGHT - 6}" text-anchor="${x(t) > right - 30 ? 'end' : 'middle'}">${clock(t).slice(0, long ? 5 : 8)}</text>`).join('')}
    </svg>`;
  }
  heat(box.querySelector('canvas'), { frames, links, top, width });
}

export function history(box, { frames, values, top, limit, id }) {
  const width = box.clientWidth, height = 72, base = 66, ceiling = 8;
  if (frames.length < 2 || !width) { box.innerHTML = ''; box.plot = null; return; }
  const x = scaleX(frames, 6, width - 8), y = v => base - Math.min(1, v / top) * (base - ceiling);
  if (!box.querySelector('.drawing')) box.innerHTML = '<div class="drawing"></div>';
  playhead(box, { frames, values, x, y });
  const key = [id, frames.length, frames[0].t, frames.at(-1).t, width, top].join();
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  const line = points(frames, values, x, y);
  box.querySelector('.drawing').innerHTML = `<svg viewBox="0 0 ${width} ${height}" aria-hidden="true">
    <line class="grid" x1="0" x2="${width}" y1="${base}" y2="${base}"/>
    ${curve(line, base, limit && y(limit))}
    ${limit ? `<line class="limit" x1="0" x2="${width}" y1="${y(limit)}" y2="${y(limit)}"/>` : ''}
  </svg>`;
}
