export const $ = id => document.getElementById(id);
const MESSAGES = await fetch('/api/locale').then(r => r.json()).catch(() => ({}));
/* The English text in the language of the browser, with the values put in. */
export const say = (text, values = {}) => (MESSAGES[text] ?? text).replace(/{(\w+)}/g, (all, key) => values[key] ?? all);
export const many = (n, one, more) => say(n === 1 ? one : more, { n });
export const GENRES = await fetch('/api/genres').then(r => r.json()).catch(() => ({}));

export async function api(path, body) {
  const res = await fetch(path, body && {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || say('Error {n}', { n: res.status })), { status: res.status });
  return data;
}

export async function run(action) {
  $('msg').textContent = '';
  try { await action(); } catch (e) {
    $('msg').textContent = e instanceof TypeError ? say('The server cannot be reached') : e.message;
  }
}

export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(c => c !== null && c !== undefined && c !== false));
  return node;
}

/* Replaces all, so the order stays from A to Z and removed genres are gone. */
export function setGenres(names) {
  for (const key of Object.keys(GENRES)) delete GENRES[key];
  Object.assign(GENRES, names);
}

/* Names of the genres depend on the country of the party. */
export async function getState(query = '') {
  const s = await api('/api/state' + query).catch(e => {
    // The address of the party is no longer valid, a new party has begun.
    if (e.status === 404) document.body.replaceChildren(el('main', {}, el('h1', { textContent: say('This party is over') }),
      el('p', { textContent: say('Scan the current QR code to join the next one.') })));
    throw e;
  });
  setGenres(s.genres);
  return s;
}

export const clock = at => new Date(at * 1000).toLocaleTimeString(navigator.language, { hour: 'numeric', minute: '2-digit' });
export const bpm = t => t.bpm ? say(t.bpm_guess ? 'approx. {n} BPM' : '{n} BPM', { n: Math.round(t.bpm) }) : '';

export function song(t, ...actions) {
  const img = el('img', { alt: '' });
  if (t.cover) img.src = t.cover;
  return el('li', { className: 'song' }, img, el('div', { className: 'text' },
    el('b', { textContent: t.name }), el('span', { className: 'dim', textContent: t.artists }),
    ...(t.why || []).map(w => el('p', { className: 'why', textContent: w }))), ...actions.filter(Boolean));
}

/* "Why?" to unfold, with one line per fact: { label, text }. It stays open when the list is drawn anew. */
const unfolded = new Set();
export const reasons = (key, facts) => el('details', { className: 'reasons', open: unfolded.has(key), ontoggle: e => unfolded[e.target.open ? 'add' : 'delete'](key) },
  el('summary', { textContent: say('Why?') }),
  el('dl', { className: 'facts' }, ...(facts || []).flatMap(f => [el('dt', { textContent: f.label }), el('dd', { textContent: f.text })])));

/* The planned songs under a heading per genre block, each made by show(track). note(track) adds to the heading. */
/* The decades of some songs, from the oldest to the latest: "90s" or "90s – 2010s". */
export function span(tracks) {
  const year = d => parseInt(d) + (parseInt(d) < 100 ? 1900 : 0);
  const all = [...new Set(tracks.map(t => t.decade).filter(Boolean))].sort((a, b) => year(a) - year(b));
  return all.length > 1 ? `${all[0]} – ${all.at(-1)}` : all[0] || '';
}
export function blocks(tracks, show, note = () => null) {
  const out = [];
  let genre = null;
  tracks.forEach((t, i) => {
    if (i === 0 || t.genre !== genre || t.pos === 1) {
      const end = tracks.findIndex((x, j) => j > i && (x.genre !== t.genre || x.pos === 1));
      const name = t.pos > 1 ? say('{genre} (goes on)', { genre: GENRES[t.genre] }) : GENRES[t.genre];
      out.push(el('li', { className: 'block', textContent: [name, span(tracks.slice(i, end < 0 ? undefined : end))].filter(Boolean).join(' · ') }));
      const more = note(t);
      if (more) out.at(-1).append(more);
    }
    genre = t.genre;
    out.push(show(t));
  });
  return out;
}

/* The next update() draws anew. The content stays until then, so the page does not jump. */
export const outdated = node => seen.delete(node);

/* Replaces the content only when it changed, so that buttons keep their focus. */
const seen = new Map();
export function update(node, data, make) {
  const key = JSON.stringify(data);
  if (seen.get(node) === key) return;
  seen.set(node, key);
  node.replaceChildren(...make());
}

export function poll(job, every = 2000) {
  const loop = async () => { try { await job(); } catch { /* next round */ } setTimeout(loop, every); };
  loop();
}
