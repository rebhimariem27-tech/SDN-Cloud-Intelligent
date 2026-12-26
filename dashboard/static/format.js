// Texts and numbers shown on the page.

// The public site is a copy without server: recordings only, read from files.
// dashboard/build_static.py sets both attributes.
export const HOSTED = 'replay' in document.documentElement.dataset;
const timeZone = document.documentElement.dataset.zone;
export const api = path => `api/${path}${HOSTED ? '.json' : ''}`;

const NUMBER = new Intl.NumberFormat('fr-FR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });

export const mbps = value => `${NUMBER.format(value)} Mb/s`;
export const percent = value => `${Math.round(value * 100)} %`;
export const clock = t => new Date(t).toLocaleTimeString('fr-FR', { timeZone });
export const day = t => new Date(t).toLocaleDateString('fr-FR', { day: 'numeric', month: 'long', timeZone });

export function duration(seconds) {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export const plural = (count, word) => `${count} ${word}${count > 1 ? 's' : ''}`;

export function escape(text) {
  return String(text).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
}

const ICONS = {
  up: 'M2 7.5 5.5 11 12 3.5', down: 'M3 3l8 8M11 3l-8 8',
  warn: 'M7 2v6M7 11.6v.2', path: 'M2 11h3l4-8h3', soon: 'M7 3.5V7l2.6 2M7 1.5a5.5 5.5 0 1 0 .01 0',
};

export const icon = (name, tone) =>
  `<svg class="mark is-${tone}" viewBox="0 0 14 14" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;

// Each kind of event: title, icon, tone, and sentence built from its detail.
const same = text => text;
// Names used by the comparison
export const STRATEGIES = [['ecmp', 'ECMP'], ['reactive', 'Réactif'], ['predictive', 'Prédictif']];
export const SCENARIOS = [
  ['low', 'Faible charge', '2 Mb/s par hôte. Rien à corriger : on mesure le coût de la solution.'],
  ['elephants', 'Gros flux concurrents', 'Deux flux de 5,5 Mb/s par hôte, parfois placés par l’ECMP sur le même lien.'],
  ['ramp', 'Montée progressive', 'De 4 à 12 Mb/s par hôte en 12 s : le cas le plus favorable à la prédiction.'],
  ['step', 'Montée brutale', 'De 4 à 12 Mb/s par hôte d’un coup : rien ne l’annonce.'],
  ['incast', 'Incast', 'Huit hôtes vers un seul. Son lien sature, et aucun autre chemin n’y mène.'],
  ['failure', 'Pannes', 'Un lien est coupé à 8 s, puis web1 est figé à 15 s.'],
];
export const FIRST_SEED = 2026;

export const EVENTS = {
  LINK_DOWN: ['Lien coupé', 'down', 'bad', text => text
    .replace('(port down)', ': port coupé').replace('(no LLDP received)', ': plus aucun LLDP reçu')
    .replace('(switch disconnected)', ': switch déconnecté').replace(' :', ' :')],
  LINK_UP: ['Lien rétabli', 'up', 'good', same],
  SWITCH_DOWN: ['Switch arrêté', 'down', 'bad', same],
  SWITCH_UP: ['Switch connecté', 'up', 'good', same],
  RECOVERY: ['Trafic rétabli', 'up', 'good', text => text.replace(' -> ', ' vers ').replace(' in ', ' en ')],
  CONGESTION: ['Congestion', 'warn', 'bad', text => text.replace(' -> ', ' vers ').replace(' at ', ' à ')],
  CONGESTION_END: ['Lien libéré', 'up', 'good', text => text.replace(' -> ', ' vers ')],
  PREDICTION: ['Surcharge prévue', 'soon', 'warn', text => text.replace(' -> ', ' vers ').replace(' at ', ' à ')
    .replace('overload expected within', 'surcharge attendue sous').replace('risk', 'risque')],
  REROUTE: ['Flux déplacé', 'path', 'path', text => text.replace(' -> ', ' vers ').replace(' via ', ' par ')],
  PREDICTION_OFF: ['Prédiction suspendue', 'warn', 'warn', () => 'Trop de fausses alertes, retour au mode réactif'],
  PREDICTION_ON: ['Prédiction reprise', 'up', 'good', () => 'Les prévisions sont de nouveau fiables'],
  VERIFIED: ['Effet vérifié', 'up', 'good', text => text.replace(' -> ', ' vers ').replace(' from ', ' : de ').replace(' to ', ' à ')],
  NO_EFFECT: ['Déplacement sans effet', 'warn', 'warn', text => text.replace(' -> ', ' vers ').replace(' from ', ' : de ').replace(' to ', ' à ')],
  LSP: ['Chemin MPLS', 'path', 'path', text => text.replace(' -> ', ' vers ').replace(' label ', ', étiquette ').replace(' via ', ', par ')],
  SATURATION: ['Réseau saturé', 'warn', 'bad', text => text.replace(' -> ', ' vers ').replace('no path has room', 'aucun chemin libre')],
};

export function describe(event) {
  const [title, mark, tone, sentence] = EVENTS[event.type] ?? [event.type, 'up', 'good', same];
  return { title, mark, tone, text: sentence(event.detail) };
}
