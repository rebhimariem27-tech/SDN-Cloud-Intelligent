// Page logic: receives the frames, live or recorded, and shows one of them.
import { FIRST_SEED, HOSTED, SCENARIOS, STRATEGIES, api, clock, day, describe, duration, escape, icon, mbps, percent, plural } from './format.js';
import { NetworkMap } from './map.js';
import { GUTTER, RIGHT, heatRow, history, movePlayhead, timeline } from './charts.js';
import { reorder, roll, say, still } from './motion.js';
import { listScenarios, showPicker } from './picker.js';

const HIGH = 0.8;        // congestion threshold of the controller
const KEEP = 900;        // live frames kept, one per second
const $ = id => document.getElementById(id);

const state = {
  source: 'live', links: [], settings: {}, frames: [], events: [], running: false,
  cursor: null,          // null: follow the last frame
  compared: null,        // run of the comparison being replayed
  link: null, route: null, connected: false, playing: null,
  position: 0,           // place in a recording, between two frames
};
let map = null, stream = null, jumped = true;

// ------------------------------------------------------------------ tooltip

const tip = {
  show(x, y, html) {
    const box = $('tip');
    box.innerHTML = html;
    box.hidden = false;
    const { width, height } = box.getBoundingClientRect();
    box.style.left = `${Math.max(8, Math.min(innerWidth - width - 8, x + 14))}px`;
    box.style.top = `${y + height + 24 > innerHeight ? y - height - 12 : y + 16}px`;
  },
  attach(node, text) {
    const show = (x, y) => tip.show(x, y, text());
    node.addEventListener('pointermove', e => show(e.clientX, e.clientY));
    node.addEventListener('focus', () => {
      const r = node.getBoundingClientRect();
      show(r.x + r.width / 2, r.y + r.height / 2);
    });
    for (const name of ['pointerleave', 'blur']) node.addEventListener(name, () => { $('tip').hidden = true; });
  },
};

// ------------------------------------------------------------------- values

const cursor = () => state.cursor ?? state.frames.length - 1;
const frame = () => state.frames[cursor()];
const nameOf = (list, id) => list.find(([key]) => key === id)?.[1] ?? id;
const busiest = f => Math.max(0, ...f.links.map(l => l ? Math.max(l[0], l[1]) : 0));
const capacity = () => state.settings.capacity_mbps || null;

// Without a capacity, links are compared with the busiest one on screen.
function scale() {
  return capacity() ?? Math.max(1, ...state.frames.map(busiest));
}

function directions(f) {
  return f.links.flatMap((rates, i) => rates ? [0, 1].map(way => ({
    link: i, way, rate: rates[way],
    from: state.links[i][way], to: state.links[i][1 - way],
  })) : []).sort((p, q) => q.rate - p.rate);
}

const includes = (list, d) => (list ?? []).some(([from, to]) => from === d.from && to === d.to);

// ------------------------------------------------------------------- header

function verdict(f) {
  const live = state.source === 'live';
  if (!f) {
    return live
      ? ['idle', 'En attente du réseau', 'Démarrez le contrôleur puis la topologie, ou choisissez un enregistrement.']
      : ['idle', 'Enregistrement vide', 'Aucune mesure dans cet enregistrement.'];
  }
  const { ecmp, rerouting, prediction, qos } = state.settings;
  const mode = ecmp === undefined || ecmp === null ? '' : !ecmp ? 'Chemin unique'
    : !capacity() || !rerouting ? 'ECMP seul' : prediction ? 'ECMP avec reroutage prédictif' : 'ECMP avec reroutage réactif';
  const facts = [
    state.compared && `${nameOf(SCENARIOS, state.compared.scenario)}, essai ${state.compared.seed - FIRST_SEED + 1}.`,
    mode && `${mode}${qos ? ', QoS MPLS active' : ''}.`,
    capacity() && `Liens limités à ${capacity()} Mb/s.`,
  ].filter(Boolean).join(' ');

  if (live && !state.running && state.cursor === null) return ['idle', `Contrôleur arrêté depuis ${clock(state.frames.at(-1).t)}`, facts];
  if (f.off.length) {
    return ['bad', `Réseau dégradé : ${f.off.length > 1 ? 'switches arrêtés' : 'switch arrêté'}, ${f.off.join(', ')}`, facts];
  }
  const down = state.links.filter((_, i) => !f.links[i]);
  if (down.length) {
    const names = down.slice(0, 3).map(l => l.join(' – ')).join(', ');
    return ['bad', `Réseau dégradé : ${down.length > 1 ? `${down.length} liens coupés` : 'lien coupé'}, ${names}${down.length > 3 ? '…' : ''}`, facts];
  }
  const pair = ([from, to]) => `${from} vers ${to}`;
  if (f.congested) {
    return ['bad', f.congested.length > 1 ? `Congestion sur ${f.congested.length} liens` : `Congestion de ${pair(f.congested[0])}`, facts];
  }
  const silent = (f.services ?? []).filter(s => !s.healthy).map(s => s.name);
  if (silent.length) {
    const rest = f.services.filter(s => s.healthy).map(s => s.name);
    return rest.length
      ? ['warn', `${silent.join(', ')} ne répond plus, ${rest.join(', ')} prend le relais`, facts]
      : ['bad', "L'application web ne répond plus", facts];
  }
  if (f.expected) return ['warn', `Surcharge prévue de ${pair(f.expected[0])}`, facts];
  return ['good', 'Réseau complet, aucune congestion', facts];
}

// ------------------------------------------------------------------- panels

// One path crosses several links: they become congested, or free, together.
function grouped(events) {
  const groups = [];
  for (const e of events) {
    const last = groups.at(-1);
    if (last?.type === e.type && e.t - last.t < 1500) last.items.push(e);
    else groups.push({ ...e, items: [e] });
  }
  return groups;
}

function showFigures(f) {
  const box = $('figures');
  if (!f) { box.replaceChildren(); return; }
  const on = 20 - f.off.length, up = f.links.filter(Boolean).length, top = busiest(f);
  const sent = Object.values(f.hosts).reduce((sum, [out]) => sum + out, 0);
  const whole = v => String(Math.round(v)), tenth = v => mbps(v).replace(' Mb/s', '');
  const figures = [
    ['on', on, whole, '/20', 'switches', on < 20 && 'bad'],
    ['up', up, whole, '/32', 'liens', up < 32 && 'bad'],
    ['hosts', Object.keys(f.hosts).length, whole, '', 'hôtes vus'],
    ['sent', sent, tenth, ' Mb/s', 'envoyés'],
    capacity() && ['load', top / capacity() * 100, whole, ' %', 'de charge maximale', f.congested ? 'bad' : f.expected && 'warn'],
    f.drops !== undefined && ['drops', f.drops, whole, '', 'paquets perdus/s', f.drops > 0 && 'bad'],
  ].filter(Boolean);
  const kinds = figures.map(([key]) => key).join();
  if (box.dataset.kinds !== kinds || !box.children.length) {
    box.dataset.kinds = kinds;
    box.innerHTML = figures.map(([, , , unit, name]) => `<div><dt>${name}</dt><dd><span></span><small>${unit}</small></dd></div>`).join('');
  }
  figures.forEach(([, value, format, , , tone], i) => {
    box.children[i].className = tone ? `is-${tone}` : '';
    roll(box.children[i].querySelector('span'), value, format);
  });
}

function showEvents(f) {
  const until = f ? f.t + 1000 : Infinity;
  // The start of the network brings 20 switches and 32 links: not news.
  const born = state.events.findIndex(e => !['SWITCH_UP', 'LINK_UP'].includes(e.type));
  const news = grouped(state.events.filter((e, i) => e.t <= until && !(born < 0 || i < born))).slice(-60).reverse();
  const key = `${news.length} ${news[0]?.t} ${news[0]?.items.length} ${news[0]?.detail}`;
  const list = $('events');
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  const moving = Boolean(state.playing) || (state.source === 'live' && state.cursor === null);
  reorder(list, () => { list.innerHTML = news.map(e => {
    const { title, mark, tone } = describe(e);
    const texts = e.items.map(item => describe(item).text);
    const count = texts.length > 1 ? ` (${texts.length})` : '';
    const lines = texts.slice(0, 3).map(escape).join('<br>') + (texts.length > 3 ? `<br>et ${texts.length - 3} de plus` : '');
    return `<li data-key="${e.t} ${e.type}"><button class="entry" type="button" data-t="${e.t}" data-event="${e.type}" data-detail="${escape(e.detail)}">${icon(mark, tone)}<strong>${title}${count}</strong>
      <time>${clock(e.t)}</time><span class="what">${lines}</span></button></li>`;
  }).join('') || '<li class="empty">Rien à signaler. Les pannes, congestions et reroutages apparaîtront ici.</li>'; }, moving);
}

function showBusy(f) {
  const rows = f ? directions(f).filter(d => d.rate > 0.05).slice(0, 6) : [];
  const unit = capacity() ?? Math.max(1, rows[0]?.rate ?? 1);
  const body = $('busy');
  reorder(body, () => {
    const known = new Map([...body.children].map(row => [row.dataset.key, row]));
    const shown = rows.map(d => {
      const key = `${d.link} ${d.way}`;
      let row = known.get(key);
      if (!row) {
        row = document.createElement('tr');
        row.dataset.key = key;
        row.innerHTML = `<td><button type="button" data-link="${d.link}">${d.from} vers ${d.to}</button></td>
          <td class="gauge"><div class="track"><div class="bar"></div></div></td><td class="num"></td>`;
      }
      const tone = includes(f.congested, d) ? ' is-bad' : includes(f.expected, d) ? ' is-warn' : '';
      row.querySelector('.track').className = `track${capacity() ? ' limited' : ''}`;
      row.querySelector('.bar').className = `bar${tone}`;
      row.querySelector('.bar').style.transform = `scaleX(${Math.min(1, d.rate / unit)})`;
      roll(row.querySelector('.num'), d.rate, mbps);
      return row;
    });
    body.replaceChildren(...shown);
    if (!shown.length) body.innerHTML = '<tr data-key="none"><td colspan="3" class="empty">Aucun trafic entre les switches.</td></tr>';
  });
}

function showDetail(f) {
  const box = $('detail');
  if (!f) { box.innerHTML = '<p class="empty">Le graphique apparaîtra avec les premières mesures.</p>'; return; }
  const index = state.link ?? directions(f)[0]?.link ?? 0;
  const [upper, lower] = state.links[index];
  $('detail-title').textContent = `Lien ${upper} – ${lower}`;
  if (!box.querySelector('.way')) {
    box.innerHTML = [0, 1].map(() => '<div class="way"><div class="way-head"><span></span><span></span></div><div class="plot"></div></div>').join('');
  }
  const top = capacity() ?? Math.max(1, ...state.frames.map(g => g.links[index] ? Math.max(...g.links[index]) : 0));
  const rates = f.links[index];
  box.querySelectorAll('.way').forEach((node, way) => {
    const [name, value] = node.querySelectorAll('.way-head span');
    name.textContent = `${way ? lower : upper} vers ${way ? upper : lower}`;
    value.textContent = !rates ? 'coupé' : mbps(rates[way]) + (capacity() ? ` (${percent(rates[way] / capacity())})` : '');
    history(node.querySelector('.plot'), {
      frames: state.frames, values: state.frames.map(g => g.links[index]?.[way] ?? 0),
      top, limit: capacity() && HIGH * capacity(), id: `${state.source} ${index} ${way}`,
    });
  });
}

function showServices(f) {
  const services = f?.services ?? [], balancer = f?.balancer;
  const served = s => balancer?.requests[`${s.ip}:${s.port}`] ?? 0;
  const entry = balancer ? `<p class="entry-point">Nginx sur h16, <strong>${escape(balancer.address)}</strong></p>` : '';
  $('services').innerHTML = entry + services.map(s => `<div class="replica">${s.healthy ? icon('up', 'good') : icon('down', 'bad')}
    <strong>${escape(s.name)} ${s.healthy ? 'répond' : 'ne répond pas'}</strong>
    <p>${escape(s.ip)}:${s.port}, ${escape(s.switch)}, ${escape(s.pod)}</p>
    <p>${s.healthy ? `Contrôlé à ${clock(s.checked)}` : 'Retiré du registre'}</p>
    ${balancer ? `<p>${plural(served(s), 'requête')} servie${served(s) > 1 ? 's' : ''}</p>` : ''}</div>`).join('')
  if (!services.length) $('services').innerHTML = (state.source === 'live'
      ? '<p class="empty">Aucun réplica déployé. La topologie cloud lance web1, web2 et Nginx.</p>'
      : '<p class="empty">Les enregistrements ne contiennent pas l’état des réplicas.</p>');
}

function showFlows(f) {
  const items = [
    ...(f?.lsp ?? []).map(p => ({ ...p, title: 'Prioritaire', note: `étiquette MPLS ${p.label}` })),
    ...(f?.moved ?? []).map(p => ({ ...p, title: 'Déplacé', note: 'pour éviter une congestion' })),
  ];
  const box = $('flows');
  const html = items.map(p => `<button class="flow" type="button" data-route="${p.path.join()}" aria-pressed="${state.route?.join() === p.path.join()}">
    ${escape(p.from)} vers ${escape(p.to)}<span>${p.title}, ${p.note}. Passe par ${p.path.join(', ')}</span></button>`).join('')
    || (state.source === 'live'
      ? '<p class="empty">Aucun : l’ECMP répartit tous les flux. Un flux marqué DSCP 46 ou déplacé apparaîtra ici.</p>'
      : '<p class="empty">Les chemins ne sont pas enregistrés. Le journal indique les flux déplacés.</p>');
  if (box.dataset.html !== html) { box.dataset.html = html; box.innerHTML = html; }
}

function showTime(f) {
  const { frames } = state;
  const input = $('cursor');
  // The thumb is 16 px wide: its centre follows the line of the chart
  input.style.left = `${GUTTER - 8}px`;
  input.style.width = `calc(100% - ${GUTTER + RIGHT - 16}px)`;
  input.max = Math.max(0, frames.length - 1);
  input.value = cursor();
  const past = state.source === 'live' && state.cursor !== null;
  $('follow').hidden = !past;
  $('play').hidden = $('speed-box').hidden = state.source === 'live';
  $('play').textContent = state.playing ? 'Pause' : frames.length && cursor() >= frames.length - 1 ? 'Revoir' : 'Lecture';
  if (!f) { $('clock').textContent = ''; $('timeline').innerHTML = ''; return; }
  const top = busiest(f);
  const load = capacity() ? percent(top / capacity()) : mbps(top);
  input.setAttribute('aria-valuetext', `${clock(f.t)}, ${load}`);
  $('clock').textContent = `${load} sur le lien le plus chargé à ${clock(f.t)}${past ? `, il y a ${duration((frames.at(-1).t - f.t) / 1000)}` : ''}`;
  const quiet = new Set(['SWITCH_UP', 'LSP']);
  timeline($('timeline'), {
    frames, links: state.links, values: frames.map(busiest), top: capacity() ?? scale(), limit: capacity() && HIGH * capacity(),
    events: state.events.filter(e => !quiet.has(e.type)),
    unit: v => capacity() ? percent(v / capacity()) : mbps(v),
  });
}

// The playheads glide between two measures instead of jumping every second.
function glide() {
  const { frames, position } = state;
  if (!frames.length) return;
  const i = state.playing ? Math.floor(position) : cursor(), next = frames[i + 1];
  const t = frames[i].t + (state.playing && next ? (position - i) * (next.t - frames[i].t) : 0);
  for (const box of [$('timeline'), ...document.querySelectorAll('#detail .plot')]) movePlayhead(box, t);
}

function render() {
  const f = frame();
  let [level, title, facts] = verdict(f);
  if (state.source === 'live' && !state.connected) {
    [level, title] = ['idle', 'Connexion au tableau de bord…'];
  }
  $('verdict').dataset.level = level;
  say($('headline'), title);
  $('subline').textContent = facts;
  document.body.dataset.source = state.source === 'live' ? 'live' : 'record';
  if (!map && state.links.length) {
    map = new NetworkMap($('map'), state.links, { tip, onLink: chooseLink });
  }
  map?.update(f ?? { links: state.links.map(() => [0, 0]), hosts: {}, off: [] },
    { unit: scale(), capacity: capacity(), chosen: state.link, route: state.route });
  const live = state.source === 'live' && state.running && state.cursor === null;
  map?.flow(live || Boolean(state.playing), { live, lost: f?.drops ?? 0, jump: jumped });
  jumped = false;
  showFigures(f);
  showEvents(f);
  showTime(f);
  showDetail(f);
  showBusy(f);
  showServices(f);
  showFlows(f);
  showPicker(state.compared, recorded, openRun);
  glide();
}

// ------------------------------------------------------------------ sources

function followLive() {
  stream = new EventSource('api/live');
  stream.addEventListener('start', e => {
    Object.assign(state, JSON.parse(e.data), { connected: true, cursor: null, route: null });
    render();
  });
  stream.addEventListener('update', e => {
    const { frames = [], events = [], ...rest } = JSON.parse(e.data);
    Object.assign(state, rest);
    state.frames.push(...frames);
    state.events.push(...events);
    if (state.cursor === null) map?.play(events);
    const extra = state.frames.length - KEEP;
    if (extra > 0) {
      state.frames.splice(0, extra);
      if (state.cursor !== null) state.cursor = Math.max(0, state.cursor - extra);
    }
    render();
  });
  stream.onerror = () => { state.connected = false; render(); };
}

let opening = 0;
async function openSource(source, { resume = null, play = !still() } = {}) {
  const turn = ++opening;
  stream?.close();
  stream = null;
  stop();
  const compared = recorded.find(r => r.id === source && r.comparison) ?? null;
  window.history.replaceState(null, '', source === 'live' ? location.pathname : `#${source}`);
  if (source === 'live') {
    Object.assign(state, { source, frames: [], events: [], settings: {}, cursor: null, link: null, route: null, running: false, compared });
    jumped = true;
    followLive();
    return;
  }
  const answer = await fetch(api(`runs/${source}`)).catch(() => null);
  if (turn !== opening) return;
  if (!answer?.ok) { say($('headline'), 'Enregistrement introuvable'); return; }
  const found = await answer.json();
  if (turn !== opening) return;
  Object.assign(state, found, { source, compared, link: null, route: null });
  const start = firstTraffic(), last = state.frames.length - 1;
  state.cursor = Math.max(0, Math.min(last, resume === null ? start - 2 : start + resume));
  state.position = state.cursor;
  jumped = true;
  if (play && state.cursor < last) startPlaying();
  render();
}

// Recordings begin with some quiet seconds: replays skip them.
function firstTraffic() {
  const level = 0.05 * (capacity() ?? scale());
  return Math.max(0, state.frames.findIndex(f => busiest(f) > level));
}

// Same traffic with another strategy: the replay goes on at the same moment.
function openRun(run, sameTraffic) {
  const resume = sameTraffic && state.frames.length ? cursor() - firstTraffic() : null;
  const ended = cursor() >= state.frames.length - 1;
  openSource(run.id, sameTraffic && !ended ? { resume, play: Boolean(state.playing) } : {}).then(() => { $('source').value = 'compare'; });
}

let recorded = [];

async function listRuns() {
  recorded = await (await fetch(api('runs'))).json();
  const select = $('source');
  select.querySelectorAll('optgroup, option:not([value=live])').forEach(node => node.remove());
  const runs = recorded.filter(run => !run.comparison);
  const group = document.createElement('optgroup');
  group.label = 'Enregistrements';
  for (const run of runs) {
    const facts = [
      run.failures && plural(run.failures, 'panne'),
      run.congestions && plural(run.congestions, 'congestion'),
      run.reroutes && plural(run.reroutes, 'reroutage'),
    ].filter(Boolean).join(', ');
    group.append(new Option(`${day(run.start)}, ${clock(run.start).slice(0, 5)} (${duration(run.seconds)})${facts ? ` : ${facts}` : ''}`, run.id));
  }
  if (runs.length) select.append(group);
  const compared = recorded.some(run => run.comparison);
  if (compared) select.insertBefore(new Option('Comparaison des stratégies', 'compare'), select.querySelector('optgroup'));
  select.value = state.compared ? 'compare' : state.source;
  listScenarios();
}

// The run shown first: the clearest difference between the three strategies
function showcase() {
  const runs = recorded.filter(run => run.comparison);
  return runs.find(run => run.scenario === 'ramp' && run.strategy === 'ecmp' && run.seed === FIRST_SEED + 7) ?? runs[0];
}

// ------------------------------------------------------------------ actions

function chooseLink(index) {
  state.link = state.link === index ? null : index;
  render();
}

function moveTo(index) {
  const last = state.frames.length - 1;
  state.cursor = state.source === 'live' && index >= last ? null : Math.max(0, Math.min(last, index));
  state.position = cursor();
  jumped = true;
  render();
}

function stop() {
  cancelAnimationFrame(state.playing);
  state.playing = null;
}

function startPlaying() {
  state.tick = performance.now();
  state.playing = requestAnimationFrame(advance);
}

function advance(now) {
  const { frames } = state, last = frames.length - 1;
  state.position = Math.min(last, state.position + Math.min(0.25, Math.max(0, now - state.tick) / 1000) * Number($('speed').value));
  state.tick = now;
  state.playing = requestAnimationFrame(advance);
  const index = Math.floor(state.position);
  if (index !== state.cursor) {
    const before = frames[state.cursor].t + 1000;
    state.cursor = index;
    if (index >= last) stop();
    render();
    const until = frames[index].t + 1000;
    map?.play(state.events.filter(e => e.t > before && e.t <= until));
  } else glide();
}

$('cursor').addEventListener('input', e => { stop(); moveTo(Number(e.target.value)); });
$('cursor').addEventListener('pointermove', e => {
  const { frames, links } = state;
  if (frames.length < 2) return;
  const area = $('timeline').getBoundingClientRect();
  const share = (e.clientX - area.left - GUTTER) / (area.width - GUTTER - RIGHT);
  const t = frames[0].t + Math.max(0, Math.min(1, share)) * (frames.at(-1).t - frames[0].t);
  const f = frames.reduce((best, g) => Math.abs(g.t - t) < Math.abs(best.t - t) ? g : best);
  const load = v => mbps(v) + (capacity() ? `, ${percent(v / capacity())}` : '');
  const i = heatRow(links, e.clientY - area.top);
  const rates = i === null ? null : f.links[i];
  tip.show(e.clientX, e.clientY, i === null
    ? `<b>${clock(f.t)}</b>Lien le plus chargé : ${load(busiest(f))}`
    : `<b>${links[i].join(' – ')} à ${clock(f.t)}</b>${rates ? load(Math.max(...rates)) : 'Lien coupé'}`);
});
$('cursor').addEventListener('pointerleave', () => { $('tip').hidden = true; });
$('follow').addEventListener('click', () => { state.cursor = null; jumped = true; render(); });
$('source').addEventListener('change', e => openSource(e.target.value === 'compare' ? showcase().id : e.target.value));
$('source').addEventListener('pointerdown', listRuns);
$('play').addEventListener('click', () => {
  if (state.playing) stop();
  else {
    if (cursor() >= state.frames.length - 1) { state.cursor = Math.max(0, firstTraffic() - 2); jumped = true; }
    state.position = cursor();
    state.route = null;
    startPlaying();
  }
  render();
});
// The space bar plays and pauses, except where it already does something
addEventListener('keydown', e => {
  if (e.key !== ' ' || $('play').hidden || e.target.closest('button, select, a, [role=button]')) return;
  e.preventDefault();
  $('play').click();
});
$('busy').addEventListener('click', e => {
  const button = e.target.closest('[data-link]');
  if (button) chooseLink(Number(button.dataset.link));
});
$('events').addEventListener('click', e => {
  const button = e.target.closest('[data-t]');
  if (!button) return;
  const index = state.frames.findIndex(f => f.t + 1000 > Number(button.dataset.t));
  stop();
  // A moved flow also shows its new path on the map
  state.route = ['REROUTE', 'LSP'].includes(button.dataset.event) ? NetworkMap.pathOf(button.dataset.detail)?.switches ?? null : null;
  if (index >= 0) moveTo(index);
  map?.play([{ type: button.dataset.event, detail: button.dataset.detail }]);
});
$('flows').addEventListener('click', e => {
  const button = e.target.closest('[data-route]');
  if (!button) return;
  const path = button.dataset.route.split(',');
  state.route = state.route?.join() === path.join() ? null : path;
  render();
});

function themeName() {
  return document.documentElement.dataset.theme
    ?? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}
const nameTheme = () => { $('theme').textContent = themeName() === 'dark' ? 'Thème clair' : 'Thème sombre'; };
$('theme').addEventListener('click', () => {
  const next = themeName() === 'dark' ? 'light' : 'dark';
  const change = () => {
    document.documentElement.dataset.theme = next;
    localStorage.setItem('theme', next);
    nameTheme();
  };
  if (document.startViewTransition && !still()) document.startViewTransition(change); else change();
});

let resizing;
addEventListener('resize', () => { cancelAnimationFrame(resizing); resizing = requestAnimationFrame(render); });

// A dot of the comparison page opens its recording: ./#20261224-162651
async function start() {
  await listRuns().catch(() => {});
  const wanted = location.hash.slice(1);
  if (HOSTED) document.querySelector('.source').hidden = true;
  await openSource(recorded.some(run => run.id === wanted) ? wanted : HOSTED ? showcase().id : 'live');
  $('source').value = state.compared ? 'compare' : state.source;
}
addEventListener('hashchange', start);

nameTheme();
start();
