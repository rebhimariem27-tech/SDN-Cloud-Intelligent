// Choice of a run of the comparison: a scenario, a strategy, a trial. The
// losses of the three strategies on the same traffic are always in view.
import { FIRST_SEED, SCENARIOS, STRATEGIES } from './format.js';
import { roll } from './motion.js';

const $ = id => document.getElementById(id);
const loss = value => `${value.toLocaleString('fr-FR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;
let current = null, runs = [], open = () => {};

const find = (scenario, strategy, seed) => runs.find(r =>
  r.scenario === scenario && r.strategy === strategy && r.seed === seed && r.comparison === current.comparison);

function choose(change) {
  const wanted = { ...current, ...change };
  const run = find(wanted.scenario, wanted.strategy, wanted.seed) ?? runs.find(r => r.scenario === wanted.scenario && r.strategy === wanted.strategy && r.comparison === current.comparison);
  if (run && run.id !== current.id) open(run, run.scenario === current.scenario && run.seed === current.seed);
}

export function listScenarios() {
  if ($('scenarios').children.length) return;
  $('scenarios').innerHTML = SCENARIOS.map(([id, name]) => `<button type="button" data-id="${id}">${name}</button>`).join('');
  $('strategies').innerHTML = STRATEGIES.map(([id, name]) => `<button type="button" data-id="${id}">
    <strong>${name}</strong><span class="loss"><b></b> perdus</span><i><i></i></i></button>`).join('');
  $('scenarios').addEventListener('click', e => { const b = e.target.closest('button'); if (b) choose({ scenario: b.dataset.id }); });
  $('strategies').addEventListener('click', e => { const b = e.target.closest('button'); if (b) choose({ strategy: b.dataset.id }); });
  $('trial').addEventListener('change', e => choose({ seed: Number(e.target.value) }));
}

export function showPicker(run, list, onOpen) {
  $('picker').hidden = !run;
  if (!run || run === current) return;
  current = run;
  runs = list.filter(r => r.comparison);
  open = onOpen;
  for (const button of $('scenarios').children) button.setAttribute('aria-pressed', button.dataset.id === run.scenario);
  // On a narrow screen the scenarios scroll sideways: the chosen one stays in view
  const chosen = $('scenarios').querySelector('[aria-pressed=true]');
  if (chosen) $('scenarios').scrollLeft = chosen.offsetLeft - $('scenarios').offsetLeft - 40;
  $('traffic').textContent = SCENARIOS.find(([id]) => id === run.scenario)?.[2] ?? '';
  const seeds = [...new Set(runs.filter(r => r.scenario === run.scenario && r.comparison === run.comparison).map(r => r.seed))].sort();
  $('trial').replaceChildren(...seeds.map(seed => new Option(`${seed - FIRST_SEED + 1} sur ${seeds.length}`, seed, false, seed === run.seed)));
  const same = STRATEGIES.map(([id]) => find(run.scenario, id, run.seed));
  const worst = Math.max(1, ...same.map(r => r?.loss ?? 0));
  same.forEach((r, i) => {
    const button = $('strategies').children[i];
    button.disabled = !r;
    button.setAttribute('aria-pressed', r === run);
    if (!r) return;
    roll(button.querySelector('b'), r.loss, loss);
    button.querySelector('i i').style.transform = `scaleX(${r.loss / worst})`;
  });
}
