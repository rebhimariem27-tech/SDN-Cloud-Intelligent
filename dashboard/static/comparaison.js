// Results of the comparison: every run is a dot, so the spread is visible.
import { FIRST_SEED, HOSTED, SCENARIOS, STRATEGIES, api, escape, plural } from './format.js';
import { EASE, still } from './motion.js';

const $ = id => document.getElementById(id);
const digits = n => new Intl.NumberFormat('fr-FR', { minimumFractionDigits: n, maximumFractionDigits: n });
const MEASURES = {
  loss: { name: 'Pertes', unit: '%', digits: 2, floor: 1, better: 'low', guide: 'Part des paquets UDP envoyés qui ne sont jamais arrivés.' },
  goodput_mbps: { name: 'Débit utile', unit: 'Mb/s', digits: 1, better: 'high', guide: 'Données UDP reçues, somme de tous les hôtes.' },
  http_ms: { name: 'Latence web', unit: 'ms', digits: 0, better: 'low', guide: 'Durée médiane d’une requête vers l’application web, à travers Nginx.' },
  http_p95_ms: { name: 'Latence web, 95 %', unit: 'ms', digits: 0, better: 'low', guide: '95 % des requêtes web sont plus rapides que cette durée. Une requête perdue compte pour 10 s.' },
  transfer_ms: { name: 'Transfert de fichier', unit: 'ms', digits: 0, better: 'low', guide: 'Durée médiane d’envoi d’un fichier de 250 ko en TCP.' },
  max_load: { name: 'Lien le plus chargé', unit: '%', digits: 0, better: 'low', scale: 100, guide: 'Charge du lien le plus occupé entre deux switches, en moyenne sur les 30 s.' },
  reroutes: { name: 'Reroutages', unit: '', digits: 0, guide: 'Nombre de flux déplacés par le contrôleur pendant les 30 s.' },
  recovery_ms: { name: 'Reprise après coupure', unit: 'ms', digits: 0, better: 'low', guide: 'Silence d’un flux témoin après la coupure de son lien. Mesuré seulement dans le scénario de pannes.' },
  controller_cpu: { name: 'Processeur du contrôleur', unit: '%', digits: 0, better: 'low', guide: 'Part d’un cœur utilisée par le contrôleur.' },
};

let campaign = null, measure = 'loss';

const show = (value, m, unit = true) => `${digits(m.digits).format(value)}${unit && m.unit ? ` ${m.unit}` : ''}`;

function quantile(sorted, share) {
  const at = share * (sorted.length - 1), low = Math.floor(at);
  return sorted[low] + (at - low) * ((sorted[low + 1] ?? sorted[low]) - sorted[low]);
}

function runsOf(scenario, strategy) {
  const m = MEASURES[measure];
  return campaign.runs.filter(r => r.scenario === scenario && r.strategy === strategy && Number.isFinite(r[measure]))
    .map(r => ({ seed: r.seed, run: r.run, value: r[measure] * (m.scale ?? 1) }));
}

function stats(runs) {
  const values = runs.map(r => r.value).sort((p, q) => p - q);
  return values.length ? { low: quantile(values, 0.25), middle: quantile(values, 0.5), high: quantile(values, 0.75), max: values.at(-1) } : null;
}

// Two strategies are compared run by run, on the same traffic.
function duel(scenario, first, second) {
  const m = MEASURES[measure], other = new Map(runsOf(scenario, second).map(r => [r.seed, r.value]));
  const rounds = 10 ** m.digits, round = v => Math.round(v * rounds);
  let wins = 0, losses = 0, total = 0;
  for (const { seed, value } of runsOf(scenario, first)) {
    if (!other.has(seed)) continue;
    total++;
    const gap = (round(value) - round(other.get(seed))) * (m.better === 'high' ? -1 : 1);
    if (gap < 0) wins++; else if (gap > 0) losses++;
  }
  // Sign test: chance of such a one-sided result if both were equal
  const n = wins + losses, k = Math.max(wins, losses);
  let tail = 0, ways = 1;
  for (let i = 0; i <= n; i++) { if (i >= k) tail += ways; ways = ways * (n - i) / (i + 1); }
  return { wins, losses, total, sure: n > 0 && Math.min(1, 2 * tail / 2 ** n) < 0.05 };
}

function reading(scenario) {
  const m = MEASURES[measure];
  if (!m.better) return '';
  const { wins, losses, total, sure } = duel(scenario, 'predictive', 'reactive');
  if (!total) return '';
  if (!wins && !losses) return `Prédictif et réactif à égalité sur ${plural(total, 'essai')}.`;
  if (wins === losses) return `Prédictif et réactif gagnent chacun ${plural(wins, 'essai')} sur ${total}.`;
  const [who, against, count] = wins >= losses ? ['Prédictif', 'réactif', wins] : ['Réactif', 'prédictif', losses];
  const conclusion = sure ? 'L’écart est net.' : total < 6 ? 'Trop peu d’essais pour conclure.' : 'L’écart peut venir du hasard.';
  return `${who} meilleur que ${against} dans ${count} essai${count > 1 ? 's' : ''} sur ${total}. ${conclusion}`;
}

function niceTop(value) {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  return [1, 2, 2.5, 5, 10].map(s => s * power).find(s => s >= value);
}

function panel([key, title, traffic]) {
  const m = MEASURES[measure];
  const rows = STRATEGIES.map(([id, name]) => ({ id, name, runs: runsOf(key, id) })).map(r => ({ ...r, stats: stats(r.runs) }));
  const box = document.createElement('section');
  box.className = 'panel';
  box.innerHTML = `<h2>${title}</h2><p class="traffic">${traffic}</p>`;
  $('panels').append(box);
  box.dataset.scenario = key;
  if (rows.every(r => !r.stats)) {
    box.insertAdjacentHTML('beforeend', `<p class="empty">${measure === 'recovery_ms' ? 'Aucun lien n’est coupé dans ce scénario.' : 'Pas encore de résultat.'}</p>`);
    return;
  }
  const width = box.clientWidth - 40, left = 74, right = width - 92, height = 146;
  const top = niceTop(Math.max(m.floor ?? 0, ...rows.map(r => r.stats?.max ?? 0)));
  const x = v => left + v / top * (right - left);
  const ticks = [0, 0.5, 1].map(share => share * top);
  const label = v => digits(Number.isInteger(v) ? 0 : v < 0.1 ? 2 : 1).format(v);
  box.insertAdjacentHTML('beforeend', `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img" aria-label="${title}, ${m.name}">
    ${rows.map((r, i) => {
      const y = 20 + i * 36;
      const s = r.stats;
      return `<line class="lane-line" x1="${left}" x2="${right}" y1="${y}" y2="${y}"/>
        <text class="who" x="0" y="${y + 5}">${r.name}</text>
        ${s ? `<rect class="spread" data-key="${key} ${r.id}" x="${x(s.low)}" y="${y - 13}" width="${Math.max(1, x(s.high) - x(s.low))}" height="26"/>
        ${r.runs.map((run, k) => `<a href="./#${encodeURIComponent(run.run)}" tabindex="-1"><circle class="dot" data-key="${key} ${r.id} ${run.seed}" cx="${x(run.value)}" cy="${y + ((k * 7) % 5 - 2) * 3.4}" r="4.5"
          data-tip="${escape(`<b>${r.name}, essai ${run.seed - FIRST_SEED + 1}</b>${show(run.value, m)}<br>Cliquer pour revoir l’essai`)}"/></a>`).join('')}
        <line class="middle" data-key="${key} ${r.id}" x1="${x(s.middle)}" x2="${x(s.middle)}" y1="${y - 13}" y2="${y + 13}"/>
        <text class="value" data-key="${key} ${r.id}" data-value="${s.middle}" x="${width}" y="${y + 5}">${show(s.middle, m)}</text>` : `<text class="axis" x="${width}" y="${y + 5}" text-anchor="end">à venir</text>`}`;
    }).join('')}
    ${ticks.map((v, i) => `<line class="tick-line" x1="${x(v)}" x2="${x(v)}" y1="112" y2="118"/>
      <text class="axis" x="${x(v)}" y="134" text-anchor="${['start', 'middle', 'end'][i]}">${label(v)}</text>`).join('')}
  </svg><p class="reading">${reading(key)}</p>`);
}

function table() {
  const m = MEASURES[measure];
  $('table-title').textContent = `${m.name} : médiane et moitié centrale des essais`;
  const cell = s => s ? `${show(s.middle, m)} <small>${show(s.low, m, false)} à ${show(s.high, m, false)}</small>` : '–';
  $('table').innerHTML = `<thead><tr><th scope="col">Scénario</th>${STRATEGIES.map(([, name]) => `<th scope="col">${name}</th>`).join('')}<th scope="col">Essais</th></tr></thead>
    <tbody>${SCENARIOS.map(([key, title]) => `<tr><th scope="row">${title}</th>${STRATEGIES.map(([id]) => `<td>${cell(stats(runsOf(key, id)))}</td>`).join('')}
      <td>${STRATEGIES.map(([id]) => campaign.runs.filter(r => r.scenario === key && r.strategy === id).length).join(' / ')}</td></tr>`).join('')}</tbody>`;
}

// Where each mark stands, as a share of its axis: scales change with the measure.
const marks = () => new Map([...$('panels').querySelectorAll('.dot, .middle, .spread')].map(node =>
  [`${node.classList[0]} ${node.dataset.key}`, Number(node.getAttribute('cx') ?? node.getAttribute('x1') ?? node.getAttribute('x'))]));

// Each run travels from its place on the last measure to its place on this one.
function travel(before) {
  if (still()) return;
  for (const node of $('panels').querySelectorAll('.dot, .middle, .spread')) {
    const now = Number(node.getAttribute('cx') ?? node.getAttribute('x1') ?? node.getAttribute('x'));
    const from = before.get(`${node.classList[0]} ${node.dataset.key}`) ?? 74;
    const order = node.classList.contains('dot') ? Number(node.dataset.key.split(' ')[2]) - FIRST_SEED : 0;
    node.animate([{ transform: `translateX(${from - now}px)` }, { transform: 'none' }],
      { duration: 700, delay: order * 28, easing: EASE, fill: 'backwards' });
  }
}

function render(animated = false) {
  const before = marks(), { status, runs } = campaign;
  const done = runs.length, total = status.total ?? done;
  const going = status.current && status.age < 600;
  const left = going && status.seconds_per_run ? ` Encore ${digits(1).format((total - done) * status.seconds_per_run / 3600)} h environ.` : '';
  $('state').textContent = `${plural(done, 'essai')} sur ${total}${going ? ', comparaison en cours.' : done < total ? ', comparaison interrompue.' : ', comparaison terminée.'}${left}${runs[0]?.machine ? ` Mesuré sur ${runs[0].machine}.` : ''}`;
  $('results').hidden = false;
  $('guide').textContent = `${MEASURES[measure].guide} Un point est un essai, le trait vertical est la médiane, et la zone colorée contient la moitié des essais. L’échelle change d’un scénario à l’autre.`;
  $('panels').replaceChildren();
  SCENARIOS.forEach(panel);
  if (animated) travel(before);
  table();
}

async function load() {
  const names = await (await fetch(api('campaigns'))).json();
  if (!names.length) {
    $('state').textContent = 'Aucun résultat. Lancez ./run_comparison.sh, ou importez les résultats d’un autre PC avec ./run_comparison.sh --import FICHIER.';
    return;
  }
  const select = $('name'), current = names.includes(select.value) ? select.value : names[0];
  select.replaceChildren(...names.map(n => new Option(n, n, false, n === current)));
  $('name-box').hidden = names.length < 2;
  const first = campaign?.name !== current;
  campaign = await (await fetch(api(`campaigns/${current}`))).json();
  render(first);
}

$('measures').insertAdjacentHTML('beforeend', Object.entries(MEASURES).map(([key, m]) =>
  `<label><input type="radio" name="measure" value="${key}"${key === measure ? ' checked' : ''}><span>${m.name}</span></label>`).join(''));
$('measures').addEventListener('change', e => { measure = e.target.value; render(true); });
$('name').addEventListener('change', load);
$('panels').addEventListener('pointermove', e => {
  const box = $('tip'), text = e.target.dataset?.tip;
  box.hidden = !text;
  if (!text) return;
  box.innerHTML = text;
  box.style.left = `${Math.min(innerWidth - box.offsetWidth - 8, e.clientX + 14)}px`;
  box.style.top = `${e.clientY + 16}px`;
});
$('panels').addEventListener('pointerleave', () => { $('tip').hidden = true; });

const themeName = () => document.documentElement.dataset.theme ?? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
const nameTheme = () => { $('theme').textContent = themeName() === 'dark' ? 'Thème clair' : 'Thème sombre'; };
$('theme').addEventListener('click', () => {
  const change = () => {
    document.documentElement.dataset.theme = themeName() === 'dark' ? 'light' : 'dark';
    localStorage.setItem('theme', document.documentElement.dataset.theme);
    nameTheme();
  };
  if (document.startViewTransition && !still()) document.startViewTransition(change); else change();
});
let resizing;
addEventListener('resize', () => { cancelAnimationFrame(resizing); resizing = requestAnimationFrame(() => campaign && render()); });

nameTheme();
load();
// The results only change while a comparison is running on this PC
if (!HOSTED) setInterval(load, 30000);
