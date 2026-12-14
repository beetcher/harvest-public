/* Order 035: find artifacts. The Artifacts button opens a sheet with every artifact in the library, newest first, a
   page at a time as it scrolls, and a search over them by name and by what the chat around them was about. Each row
   says what it is, downloads or opens it when the library holds it, says why not when it doesn't, and links to the
   chat and message it came from. Free: nothing here calls a model. */
(function () {
  const scrim = document.getElementById('artifacts');
  if (!scrim) return;
  const $ = (id) => document.getElementById(id);
  const sheet = scrim.querySelector('.sheet'), list = $('alist'), count = $('acount'), more = $('amore'), box = $('aq');
  const PLATFORM = { chatgpt: 'ChatGPT', anthropic: 'Claude', claude: 'Claude' };
  const DIRECTION = { uploaded: 'uploaded', produced: 'produced', library: 'library file' };
  const BY = { name: 'its name', chat: 'its chat' };
  let query = '', offset = 0, loading = false, done = false, seq = 0, loaded = false;

  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
    if (text != null) e.textContent = text; return e; };
  const when = (d) => { const t = d && new Date(d + (d.length <= 10 ? 'T12:00:00' : ''));
    return t && !isNaN(t) ? t.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : d; };

  function row(a) {
    const li = el('li');
    li.append(el('div', 'aname', a.name || '(no name)'));
    const meta = [a.kind, PLATFORM[a.platform] || a.platform, when(a.date), DIRECTION[a.direction] || a.direction]
      .filter(Boolean).join(' · ');
    li.append(el('div', 'ameta', meta));
    if (a.matched_by && a.matched_by.length) li.append(el('div', 'ameta', 'Found by ' + a.matched_by.map(b => BY[b] || b).join(' and ')));
    li.append(el('div', 'achat', a.session_id ? 'From: ' + a.session_title : (a.project_file ? 'A project file, not linked to a chat' : 'Not linked to a chat')));
    const does = el('div', 'adoes'), view = el('pre', 'atext'); view.hidden = true;
    if (a.href) { const d = el('a', '', a.held === 'text' ? 'Download (its text)' : 'Download'); d.href = a.href;
      d.setAttribute('download', ''); does.append(d); }
    if (a.open) { const o = el('button', '', 'Open'); o.type = 'button'; o.setAttribute('aria-expanded', 'false');
      o.addEventListener('click', () => openText(a, o, view)); does.append(o); }
    if (a.source) { const c = el('a', '', a.message_id ? 'Open the chat at its message' : 'Open the chat'); c.href = a.source;
      c.target = '_blank'; c.rel = 'noopener noreferrer'; does.append(c); }
    li.append(does);
    if (a.not_held) li.append(el('div', 'why', 'Not held: ' + a.not_held));
    li.append(view);
    return li;
  }

  async function openText(a, btn, view) {
    if (!view.hidden) { view.hidden = true; btn.textContent = 'Open'; btn.setAttribute('aria-expanded', 'false'); return; }
    view.hidden = false; view.textContent = 'Opening…';
    try {
      const r = await fetch('/api/artifact/' + encodeURIComponent(a.artifact_id) + '/text').then(x => x.json());
      view.textContent = r.error ? r.error : r.text;           // plain text only, never drawn as a page
    } catch (e) { view.textContent = 'Could not reach the server.'; }
    btn.textContent = 'Close'; btn.setAttribute('aria-expanded', 'true');
  }

  async function load() {
    if (loading || done) return;
    loading = true; const mine = seq; more.hidden = true;
    if (!offset) count.textContent = query ? 'Searching…' : 'Loading…';
    let r;
    try {
      r = await fetch('/api/artifacts?' + new URLSearchParams({ q: query, offset: String(offset) })).then(x => x.json());
    } catch (e) { r = { error: 'Could not reach the server.' }; }
    if (mine !== seq) return;                               // a newer search started while this one was loading
    loading = false;
    if (r.error) { count.textContent = ''; list.append(el('li', 'err', r.error)); done = true; return; }
    r.results.forEach(a => list.append(row(a)));
    offset += r.returned; done = !r.more;
    const n = r.total.toLocaleString();
    count.textContent = (query ? `${n} artifact${r.total === 1 ? '' : 's'} match "${query}"` :
                         `${n} artifact${r.total === 1 ? '' : 's'} in the library, newest first`) +
                        (r.total ? `. Showing ${offset.toLocaleString()}.` : '.') + (r.notes || []).map(t => ' ' + t).join('');
    more.hidden = done;
  }

  function start(q) {
    seq += 1; query = q; offset = 0; done = false; loading = false; list.replaceChildren(); load();
  }

  // Scrolling to the end of the list loads the next page; the button does the same for a keyboard.
  if ('IntersectionObserver' in window) {
    new IntersectionObserver((es) => { if (es.some(e => e.isIntersecting) && !scrim.hidden) load(); },
                             { root: sheet, rootMargin: '200px' }).observe(more);
  }
  more.addEventListener('click', load);
  $('aform').addEventListener('submit', (e) => { e.preventDefault(); start(box.value.trim()); });
  $('aall').addEventListener('click', () => { box.value = ''; start(''); });

  function open() {
    scrim.hidden = false; requestAnimationFrame(() => scrim.classList.add('open')); sheet.focus();
    if (!loaded) { loaded = true; start(''); }
  }
  function close() { scrim.classList.remove('open'); setTimeout(() => { scrim.hidden = true; }, 200); }
  $('artbtn').addEventListener('click', open);
  $('aclose').addEventListener('click', close);
  scrim.addEventListener('click', (e) => { if (e.target === scrim) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !scrim.hidden) close(); });
})();
