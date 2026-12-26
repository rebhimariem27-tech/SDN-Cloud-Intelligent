// Small animation helpers. Every one of them respects "reduced motion".
const calm = matchMedia('(prefers-reduced-motion: reduce)');
export const still = () => calm.matches;
export const EASE = 'cubic-bezier(.2,.8,.2,1)';

// A number runs to its new value instead of jumping.
export function roll(node, value, format) {
  const from = node.shown ?? value;
  cancelAnimationFrame(node.rolling);
  const show = v => { node.shown = v; node.textContent = format(v); };
  if (still() || from === value || document.hidden) { show(value); return; }
  const begin = performance.now();
  const step = now => {
    const share = Math.min(1, Math.max(0, now - begin) / 420);
    show(share === 1 ? value : from + (value - from) * (1 - (1 - share) ** 3));
    if (share < 1) node.rolling = requestAnimationFrame(step);
  };
  node.rolling = requestAnimationFrame(step);
}

// Changes a list: kept rows slide to their new place, new ones come in.
export function reorder(list, change, animate = true) {
  const tops = new Map([...list.children].map(node => [node.dataset.key, node.offsetTop]));
  change();
  if (!animate || still()) return;
  for (const node of list.children) {
    const top = tops.get(node.dataset.key), options = { duration: 380, easing: EASE };
    if (top === undefined) node.animate([{ opacity: 0, transform: 'translateY(-14px)' }, { opacity: 1, transform: 'none' }], options);
    else if (top !== node.offsetTop) node.animate([{ transform: `translateY(${top - node.offsetTop}px)` }, { transform: 'none' }], options);
  }
}

// A sentence that changes is noticed, without moving the page.
export function say(node, text) {
  if (node.textContent === text) return;
  // "15 links" after "14 links" is the same news
  const news = node.textContent.replace(/[\d_]+/g, '') !== text.replace(/[\d_]+/g, '');
  node.textContent = text;
  if (news && !still()) node.animate([{ opacity: 0.3, transform: 'translateY(6px)' }, { opacity: 1, transform: 'none' }], { duration: 260, easing: EASE });
}
