export const $ = id => document.getElementById(id);
export const GENRES = await fetch('/api/genres').then(r => r.json()).catch(() => ({}));

export async function api(path, body) {
  const res = await fetch(path, body && {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || `Fehler ${res.status}`), { status: res.status });
  return data;
}

export async function run(action) {
  $('msg').textContent = '';
  try { await action(); } catch (e) {
    $('msg').textContent = e instanceof TypeError ? 'Server nicht erreichbar' : e.message;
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
    if (e.status === 404) document.body.replaceChildren(el('main', {}, el('h1', { textContent: 'Diese Party ist vorbei' }),
      el('p', { textContent: 'Scann den aktuellen QR-Code, um bei der nächsten mitzumachen.' })));
    throw e;
  });
  setGenres(s.genres);
  return s;
}

export const clock = at => new Date(at * 1000).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
export const bpm = t => t.bpm ? `${t.bpm_guess ? 'ca. ' : ''}${Math.round(t.bpm)} BPM` : '';

export function song(t, ...actions) {
  const img = el('img', { alt: '' });
  if (t.cover) img.src = t.cover;
  return el('li', { className: 'song' }, img, el('div', { className: 'text' },
    el('b', { textContent: t.name }), el('span', { className: 'dim', textContent: t.artists }),
    ...(t.why || []).map(w => el('p', { className: 'why', textContent: w }))), ...actions.filter(Boolean));
}

/* The planned songs under a heading per genre block, each made by show(track). */
export function blocks(tracks, show) {
  const out = [];
  let genre = null;
  tracks.forEach((t, i) => {
    if (i === 0 || t.genre !== genre || t.pos === 1) {
      out.push(el('li', { className: 'block', textContent: `${GENRES[t.genre]}${t.pos > 1 ? ' (läuft weiter)' : ''}` }));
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
