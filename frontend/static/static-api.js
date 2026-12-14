// Static demo: stands in for the server. It answers the page's /api calls from demo-data.json,
// which scripts/build_static_demo.py recorded from the made-up sample archive. No server, no model.
(() => {
  const real = window.fetch.bind(window);
  const SW = ['flow', 'decisions', 'tokens', 'say', 'data', 'full'];
  const STOP = new Set('a an and any are as at be but by can did do does for from have how i in is it me my of on or the to was what when where which who with you your'.split(' '));
  let loading = null;
  const load = () => loading || (loading = real('/demo-data.json').then(r => r.json()));
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { 'Content-Type': 'application/json' } });
  const words = t => new Set((t.toLowerCase().match(/[a-z]{3,}/g) || []).filter(w => !STOP.has(w)));

  function pick(data, question) {
    const q = question.trim().toLowerCase();
    if (data.recorded[q]) return q;
    const mine = words(q); let best = null, score = 0;
    for (const ex of data.examples) { let n = 0; words(ex).forEach(w => { if (mine.has(w)) n++; }); if (n > score) { score = n; best = ex; } }
    return best;
  }

  function ndjson(messages) {
    const enc = new TextEncoder(); let i = 0;
    return new Response(new ReadableStream({ async pull(c) {
      if (i >= messages.length) return c.close();
      const m = messages[i++];
      if (m.type === 'progress') await sleep(420);
      c.enqueue(enc.encode(JSON.stringify(m) + '\n'));
    } }), { headers: { 'Content-Type': 'application/x-ndjson' } });
  }

  function renderLines(data, events, switches) {
    const key = SW.filter(s => switches.includes(s)).join(',');
    const groups = []; let last = null;
    for (const ev of events) {
      if (ev._q == null) continue;
      if (!last || last.q !== ev._q || ev.kind === 'turn_start') groups.push(last = { q: ev._q });
    }
    const out = [];
    groups.forEach((g, k) => {
      const src = g.q === '\u0000demo' ? data.demo : (data.recorded[g.q] || {});
      const lines = (src.lines || {})[key] || [];
      out.push(...lines.map(l => l.replace(/^-- turn \d+ /, `-- turn ${k + 1} `)));
    });
    return out;
  }

  window.fetch = async (url, opts = {}) => {
    const path = new URL(url, location.href).pathname, method = (opts.method || 'GET').toUpperCase();
    if (!path.startsWith('/api/')) return real(url, opts);
    const data = await load();
    const body = opts.body ? JSON.parse(opts.body) : {};
    if (path === '/api/help') return json({ sections: data.help });
    if (path === '/api/new') return json({ ok: true });
    if (path === '/api/trace/runs') return json({ runs: [{ id: 'demo', label: 'Demo run (made up)' }] });
    if (path === '/api/trace/runs/demo') return json({ events: data.demo.events.map(e => ({ ...e, _q: '\u0000demo' })) });
    if (path === '/api/trace/render' && method === 'POST') return json({ lines: renderLines(data, body.events || [], body.switches || []) });
    if (path === '/api/ask' && method === 'POST') {
      const q = pick(data, body.question || '');
      if (!q) return ndjson([{ type: 'result', cards: [], stop: 'end_turn',
        answer: 'This is a demo with recorded examples. Try one of the suggestions on the home screen, or press New search.' }]);
      return ndjson(data.recorded[q].messages.map(m => m.type === 'trace' ? { ...m, event: { ...m.event, _q: q } } : m));
    }
    return json({ error: 'Not part of the demo.' }, 404);
  };

  // Example questions under the box.
  document.addEventListener('DOMContentLoaded', async () => {
    const data = await load(), box = document.createElement('div'); box.className = 'examples';
    for (const ex of data.examples) {
      const b = document.createElement('button'); b.type = 'button'; b.textContent = ex;
      b.addEventListener('click', () => { document.getElementById('q').value = ex; document.getElementById('ask').requestSubmit(); });
      box.append(b);
    }
    document.getElementById('ask').after(box);
  });
})();
