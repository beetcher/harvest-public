// Harvest home screen: one box. Send -> it floats to the top, live progress, then cards.
(() => {
  const form = document.getElementById('ask'), input = document.getElementById('q');
  const modelPick = document.getElementById('model');   // order 019: the model dropdown
  const limitBox = document.getElementById('alimit');   // the answer length limit, Todd's to set
  if (limitBox) {
    const note = document.getElementById('alimitnote');
    const show = (j) => { if (j.error) { note.textContent = j.error; return; }
      limitBox.value = j.limit; limitBox.max = j.model_max; note.textContent = j.note; };
    fetch('/api/answer-limit').then((r) => r.json()).then(show).catch(() => {});
    limitBox.addEventListener('change', () => fetch('/api/answer-limit', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ limit: limitBox.value }) })
      .then((r) => r.json()).then(show).catch(() => { note.textContent = 'Could not save the limit.'; }));
  }
  const thread = document.getElementById('thread'), newBtn = document.getElementById('new');
  let busy = false, openHelpSheet = () => {};

  // ---- help: text comes from the server (frontend/help.md) ---------------------------------
  (() => {
    const scrim = document.getElementById('help'), btn = document.getElementById('helpbtn');
    const body = document.getElementById('helpbody'), sheet = scrim.querySelector('.sheet');
    let loaded = false;
    async function load() {
      if (loaded) return;
      try {
        const d = await (await fetch('/api/help')).json();
        body.replaceChildren();
        for (const s of d.sections) {
          const h = document.createElement('h3'); h.textContent = s.title; body.append(h);
          s.paragraphs.forEach(t => { const p = document.createElement('p'); p.textContent = t; body.append(p); });
          if (s.bullets.length) { const ul = document.createElement('ul');
            s.bullets.forEach(t => { const li = document.createElement('li'); li.textContent = t; ul.append(li); }); body.append(ul); }
        }
        loaded = true;
      } catch (e) { body.textContent = 'Could not load the help text.'; }
    }
    const isOpen = () => scrim.classList.contains('open');
    function open() { scrim.hidden = false; setTimeout(() => scrim.classList.add('open'), 20); load(); sheet.focus(); }
    function close() { scrim.classList.remove('open'); setTimeout(() => { if (!isOpen()) scrim.hidden = true; }, 280); btn.focus(); }
    openHelpSheet = open;
    btn.addEventListener('click', () => isOpen() ? close() : open());
    document.getElementById('helpclose').addEventListener('click', close);
    scrim.addEventListener('click', e => { if (e.target === scrim) close(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && isOpen()) { e.stopPropagation(); close(); } }, true);
  })();

  // ---- the trace drawer: events in, the server's own renderer out -------------------------
  const trace = (() => {
    const SWITCHES = ['flow', 'decisions', 'tokens', 'say', 'data', 'full'];
    const drawer = document.getElementById('trace'), egg = document.getElementById('egg');
    const out = document.getElementById('tout'), chips = document.getElementById('tchips');
    const source = document.getElementById('tsource');
    let live = [], shown = 'live', timer = null, token = 0;
    let on = new Set(['flow', 'decisions', 'tokens']);
    try { const s = JSON.parse(localStorage.getItem('harvest.trace') || 'null'); if (Array.isArray(s)) on = new Set(s.filter(x => SWITCHES.includes(x))); } catch (e) {}

    SWITCHES.forEach(name => {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'chip'; b.textContent = name;
      b.setAttribute('aria-pressed', String(on.has(name)));
      b.addEventListener('click', () => {
        on.has(name) ? on.delete(name) : on.add(name); b.setAttribute('aria-pressed', String(on.has(name)));
        try { localStorage.setItem('harvest.trace', JSON.stringify([...on])); } catch (e) {}
        render();
      });
      chips.append(b);
    });

    function paint(lines) {
      const atEnd = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
      out.replaceChildren();
      if (!lines.length) { const e = document.createElement('span'); e.className = 'empty';
        e.textContent = shown === 'live' ? 'Nothing yet. Ask something and the steps appear here.' : 'No lines for these switches.'; out.append(e); return; }
      for (const l of lines) {
        const m = /^(\s+)(DECISION|GUARD|TOKENS|SAYS|THINKS|DATA|FULL|SERVER)(\s.*)?$/.exec(l);
        if (m) { out.append(m[1]); const t = document.createElement('span'); t.className = 't-' + m[2]; t.textContent = m[2]; out.append(t, (m[3] || '') + '\n'); }
        else out.append(l + '\n');
      }
      if (atEnd) out.scrollTop = out.scrollHeight;
    }

    async function render() {
      clearTimeout(timer);
      const my = ++token;
      let events = live;
      if (shown !== 'live') {
        try { const r = await fetch('/api/trace/runs/' + encodeURI(shown)); const d = await r.json(); events = d.events || []; if (d.error) return paint([d.error]); }
        catch (e) { return paint(['Could not load that run.']); }
      }
      try {
        const r = await fetch('/api/trace/render', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ events, switches: [...on] }) });
        const d = await r.json();
        if (my === token) paint(d.lines || [d.error || '']);
      } catch (e) { if (my === token) paint(['Could not reach the server.']); }
    }

    async function loadRuns() {
      try {
        const d = await (await fetch('/api/trace/runs')).json();
        source.replaceChildren(new Option('Live (this conversation)', 'live'), ...d.runs.map(r => new Option(r.label, r.id)));
        source.value = shown;
      } catch (e) {}
    }
    source.addEventListener('change', () => { shown = source.value || 'live'; render(); });

    function open() { drawer.hidden = false; setTimeout(() => drawer.classList.add('open'), 20);
      drawer.setAttribute('aria-hidden', 'false'); loadRuns(); render(); document.getElementById('tclose').focus(); }
    function close() { drawer.classList.remove('open'); drawer.setAttribute('aria-hidden', 'true');
      setTimeout(() => { if (!drawer.classList.contains('open')) drawer.hidden = true; }, 360); egg.focus(); }
    const isOpen = () => drawer.classList.contains('open');
    egg.addEventListener('click', () => isOpen() ? close() : open());
    document.getElementById('tclose').addEventListener('click', close);
    document.addEventListener('keydown', e => {
      if ((e.code === 'Backquote' || e.key === '`') && e.ctrlKey) { e.preventDefault(); isOpen() ? close() : open(); }
      else if (e.key === 'Escape' && isOpen()) close();
    });
    if (new URLSearchParams(location.search).get('trace') === '1') open();

    return {
      add(ev) { live.push(ev); if (isOpen() && shown === 'live') { clearTimeout(timer); timer = setTimeout(render, 120); } },
      clear() { live = []; if (isOpen() && shown === 'live') render(); },
    };
  })();

  const PLATFORM = { chatgpt: 'ChatGPT', anthropic: 'Claude', claude: 'Claude' };
  function when(d) {
    const t = d && new Date(d + (d.length <= 10 ? 'T12:00:00' : ''));
    return t && !isNaN(t) ? t.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : d;
  }
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  // Order 037: the skill improvement hook (frontend/static/skills.js): its line in an estimate, and what it proposed.
  const SK = window.harvestSkills;
  function hookNote(box, est) { const t = SK && SK.estimateLine(est); if (t) box.append(el('p', 'note', t)); }
  function hookIdeas(box, hook, ctx) { if (SK && hook) box.append(SK.ideas(hook, ctx)); }

  function card(c, i, anchor, pick) {
    const a = el('article', 'card ' + c.strength.band); a.style.setProperty('--i', i);
    if (anchor) a.id = anchor(c.session_id);          // order 021: the answer's sources link here
    const top = el('div', 'top'); top.append(el('h2', '', c.title), el('span', 'badge', c.strength.label));
    const platform = PLATFORM[c.platform] || c.platform;
    const meta = el('div', 'meta', [platform, when(c.date), c.harness_text ? 'harness text' : ''].filter(Boolean).join(' · '));
    const facts = el('dl', 'facts'); facts.hidden = true;
    const row = (k, v, unknown) => { facts.append(el('dt', '', k), el('dd', unknown ? 'unk' : '', v)); };
    row('Found by', c.found_by.join(' and '));
    row('Best place', c.position == null ? 'unknown' : 'number ' + c.position + ' in a search\'s list');
    row('Summary matched', c.matched_summary ? 'yes' : 'no');
    if (c.harness_text) row('Matched text', 'harness text, not your words');   // order 033
    row('Turns', 'unknown yet', true); row('Artifacts', 'unknown yet', true);
    row('Session id', c.session_id);
    const btn = el('button', 'details', 'Details'); btn.type = 'button'; btn.setAttribute('aria-expanded', 'false');
    btn.addEventListener('click', () => {
      facts.hidden = !facts.hidden; btn.setAttribute('aria-expanded', String(!facts.hidden));
      btn.textContent = facts.hidden ? 'Details' : 'Hide details';
    });
    const more = el('div', 'more'), panel = el('div', 'actionview'); panel.hidden = true;
    ACTIONS.filter(x => x.built).forEach(x => {          // the buttons come from the registry (frontend/actions.py)
      const b = el('button', 'action', x.label); b.type = 'button'; b.dataset.action = x.id;
      // Order 023: a paid action shows its cost and asks first (paidAction); the free ones run at once.
      b.addEventListener('click', () => x.paid === true ? paidAction(x, c, panel) : runAction(x, c, panel, {}));
      more.append(b);
    });
    if (pick) {                                         // order 022: pick this result for Hard Search
      const hs = el('button', 'action pick', 'Hard Search'); hs.type = 'button'; hs.setAttribute('aria-pressed', 'false');
      hs.addEventListener('click', () => { const on = pick.toggle(c); hs.setAttribute('aria-pressed', String(on));
        hs.textContent = on ? 'Picked for Hard Search' : 'Hard Search'; });
      more.append(hs);
    }
    more.append(btn);
    a.append(top, meta, el('p', '', c.excerpt), facts, more, panel); return a;
  }

  // Order 019: the result actions. Every action answers with the same shape (a "view"), so this draws any of them.
  const ACTIONS = (() => { try { return JSON.parse(document.getElementById('actions').textContent) || []; } catch (e) { return []; } })();
  async function runAction(x, c, panel, extra) {
    panel.hidden = false; panel.replaceChildren(el('p', 'status', 'Working…'));
    const body = Object.assign({ session_id: c.session_id, message_ids: c.message_ids || [] }, extra);
    let v;
    try {
      const r = await fetch('/api/action/' + encodeURIComponent(x.id), { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      v = await r.json();
    } catch (e) { v = { error: 'Could not reach the server.' }; }
    drawView(x, c, panel, v, body);
  }
  function drawView(x, c, panel, v, body) {
    panel.replaceChildren();
    const head = el('div', 'viewhead'); head.append(el('h3', '', v.title || x.label));
    const close = el('button', 'linkbtn', 'Close'); close.type = 'button';
    close.addEventListener('click', () => { panel.hidden = true; panel.replaceChildren(); });
    head.append(close); panel.append(head);
    if (v.error) { panel.append(el('p', 'status err', v.error)); return; }
    (v.choices || []).forEach(ch => {
      const row = el('div', 'choices');
      ch.options.forEach(([val, label]) => {
        const b = el('button', 'linkbtn', label); b.type = 'button'; b.disabled = val === ch.value;
        b.addEventListener('click', () => runAction(x, c, panel, Object.assign({}, body, { [ch.param]: val, page: 1 })));
        row.append(b);
      });
      panel.append(row);
    });
    (v.notes || []).forEach(t => panel.append(el('p', 'note', t)));
    (v.blocks || []).forEach(b => {
      if (b.type === 'text') panel.append(el('pre', 'raw', b.text));
      else if (b.type === 'copy') { const pre = el('pre', 'raw', b.text), cp = el('button', 'go', 'Copy'); cp.type = 'button';
        cp.addEventListener('click', () => copyText(b.text, cp, pre)); panel.append(pre, cp); }
      else if (b.type === 'list') { const ul = el('ul'); b.items.forEach(t => ul.append(el('li', '', t))); panel.append(ul); }
      else if (b.type === 'link') { const l = el('a', 'linkout', b.label); l.href = b.href; l.target = '_blank'; l.rel = 'noopener noreferrer'; panel.append(l); }
      else if (b.type === 'messages') b.messages.forEach(m => {
        panel.append(el('div', 'msghead', [m.who || m.role, m.created_at, 'message ' + m.message_id].filter(Boolean).join(' · ')));
        panel.append(el('pre', 'raw', m.text == null ? '' : m.text));
      });
      else if (b.type === 'files') { const ul = el('ul', 'files'); b.files.forEach(f => {
        const li = el('li'), what = (f.name || '(no name)') + (f.kind ? ' · ' + f.kind : '') + (f.direction ? ' · ' + f.direction : '');
        if (f.href) { const l = el('a', '', what); l.href = f.href; l.setAttribute('download', ''); li.append(l); }
        else li.append(el('span', '', what), el('span', 'unk', ' · not held'));
        ul.append(li); }); panel.append(ul); }
    });
    if (v.pages > 1) {
      const nav = el('div', 'pager');
      const go = (n, label) => { const b = el('button', 'linkbtn', label); b.type = 'button';
        b.disabled = n < 1 || n > v.pages; b.addEventListener('click', () => runAction(x, c, panel, Object.assign({}, body, { page: n }))); return b; };
      nav.append(go(v.page - 1, 'Previous'), el('span', '', ' Page ' + v.page + ' of ' + v.pages + ' '), go(v.page + 1, 'Next'));
      panel.append(nav);
    }
    if (v.doc_id) panel.append(writeOut(v.doc_id));
  }

  // Order 023: copy text. The page is served over plain http on the home network, where the browser's clipboard API
  // may be missing, so a hidden text box and the copy command are the fallback.
  function copyText(text, btn, pre) {
    const done = ok => { btn.textContent = ok ? 'Copied' : 'Select the text and copy it by hand'; setTimeout(() => { btn.textContent = 'Copy'; }, 2500); };
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(() => done(true), () => done(false)); return; }
    const t = document.createElement('textarea'); t.value = text; t.setAttribute('readonly', ''); t.style.position = 'fixed'; t.style.opacity = '0';
    document.body.append(t); t.select();
    let ok = false; try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    t.remove(); done(ok);
    if (!ok && pre) { const r = document.createRange(); r.selectNodeContents(pre); const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r); }
  }

  // Order 023: write a card's result out with the format and destination choices (the registry's built entries).
  let registryCache = null;
  function writeOut(docId) {
    const box = el('div', 'writeout'), out = el('div');
    box.append(el('p', 'note', 'Write it out (free, no model call):'));
    const boxes = [];
    (async () => {
      try { registryCache = registryCache || (await (await fetch('/api/actions')).json()).actions || []; }
      catch (e) { box.append(el('p', 'status err', 'Could not load the formats.')); return; }
      ['format', 'destination'].forEach(g => registryCache.filter(x => x.group === g && x.built).forEach(x => {
        const lab = el('label', 'tick'), cb = el('input'); cb.type = 'checkbox'; cb.value = x.id; boxes.push(cb);
        lab.append(cb, el('span', '', ' ' + x.label)); box.append(lab);
      }));
      const w = el('button', 'linkbtn', 'Write it'); w.type = 'button'; box.append(w, out);
      w.addEventListener('click', async () => {
        out.replaceChildren(el('p', 'status', 'Writing…'));
        let r;
        try { r = await (await fetch('/api/card/write', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ doc_id: docId, ticked: boxes.filter(b => b.checked).map(b => b.value) }) })).json(); }
        catch (e) { r = { error: 'Could not reach the server.' }; }
        out.replaceChildren();
        if (r.error) return out.append(el('p', 'status err', r.error));
        filesWritten(out, r);
      });
    })();
    return box;
  }

  // Order 023: Summary from agent (the matched message or the whole bundle) and What was decided. Each is one model
  // call: a stored result for the same material comes back first with no call; otherwise the cost, and nothing is
  // called until you approve.
  function paidAction(x, c, panel) {
    panel.hidden = false; panel.replaceChildren();
    const head = el('div', 'viewhead'); head.append(el('h3', '', x.label));
    const close = el('button', 'linkbtn', 'Close'); close.type = 'button';
    close.addEventListener('click', () => { panel.hidden = true; panel.replaceChildren(); });
    head.append(close); panel.append(head);
    const body = el('div'); panel.append(body);
    if (x.id === 'agent_summary') {
      const row = el('div', 'choices');
      const msg = el('button', 'go', 'Summarize the matched message'), bun = el('button', 'go', 'Summarize the whole bundle');
      msg.type = bun.type = 'button';
      if (!(c.message_ids || []).length) { msg.disabled = true; row.append(el('span', 'unk', 'This result names no matched message.')); }
      msg.addEventListener('click', () => ask('message', false)); bun.addEventListener('click', () => ask('bundle', false));
      row.prepend(msg, bun); body.append(row);
    } else ask('bundle', false);
    async function send(payload) {
      try { return await (await fetch('/api/card/' + encodeURIComponent(x.id), { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })).json(); }
      catch (e) { return { error: 'Could not reach the server.' }; }
    }
    async function ask(scope, fresh) {
      body.replaceChildren(el('p', 'status', 'Working out the cost…'));
      const e = await send(Object.assign({ session_id: c.session_id, message_ids: c.message_ids || [], scope, fresh },
                                          modelPick && modelPick.value ? { model: modelPick.value } : {}));
      body.replaceChildren();
      if (e.error) return body.append(el('p', 'status err', e.error));
      if (e.stored) return result(e.result, e.doc_id, scope);
      const est = e.estimate, q = el('div', 'approve');
      q.append(el('p', '', 'This is one model call (' + e.model + '), over ' + (e.scope === 'message' ? 'the matched message' : 'the whole bundle') +
        ' (' + e.material.messages + ' messages). ' + (est.priced ? 'It could cost about ' + est.first_call_usd + ' (about ' +
        est.prompt_tokens + ' tokens in, a reply of up to ' + est.reply_tokens_max + '). ' + est.covers
        : 'There is no price for this model in the price book, so the cost cannot be estimated.')));
      (est.notes || []).concat(e.material.notes || []).forEach(t => q.append(el('p', 'note', t)));
      hookNote(q, est);
      const yes = el('button', 'go', 'Approve and run'), no = el('button', 'linkbtn', 'Cancel'); yes.type = no.type = 'button';
      q.append(yes, no); body.append(q);
      const decide = async approve => {
        yes.disabled = no.disabled = true;
        const r = await send({ token: e.token, approve });
        body.replaceChildren();
        if (r.error) return body.append(el('p', 'status err', r.error));
        if (r.cancelled) { body.append(el('p', 'note', 'Cancelled. ' + r.note)); const again = el('button', 'linkbtn', 'Start again');
          again.type = 'button'; again.addEventListener('click', () => paidAction(x, c, panel)); return body.append(again); }
        result(r.result, r.doc_id, scope, r.spend);
        hookIdeas(body, r.skill_hook);
      };
      yes.addEventListener('click', () => decide(true)); no.addEventListener('click', () => decide(false));
    }
    function result(v, docId, scope, sp) {
      const b = el('div', 'bubble answer');
      b.append(el('h3', '', v.title));
      if (v.stored) b.append(el('p', 'note', 'Stored result, made ' + v.at + ' with ' + v.model + '. Shown with no call and no cost.'));
      drawText(b, v);     // order 031: its [S:.. M:..] marks are "source" links, as in the answer (order 029)
      if (v.sources.length) {
        const ul = el('ul', 'sources');
        v.sources.forEach(src => { const li = sourceItem(src, null);
          if (!src.in_material) li.append(el('span', 'unk', ' · not in the material it read')); ul.append(li); });
        b.append(el('h3', '', 'Sources'), ul);
      }
      (v.notes || []).forEach(t => b.append(el('p', 'note', t)));
      if (!v.stored) b.append(el('p', 'note', 'Model ' + v.model + (v.cost_usd ? ', cost ' + v.cost_usd : '') +
        '. This search so far: ' + (sp ? sp.run_usd : 'spend not available') + '.'));
      body.append(b);
      if (v.stored) { const again = el('button', 'linkbtn', 'Make a new one (costs money, asks first)'); again.type = 'button';
        again.addEventListener('click', () => ask(scope, true)); body.append(again); }
      if (docId) body.append(writeOut(docId));
    }
  }

  // Order 020: the steering grid. Every registry entry, built or not, drawn from /api/grid, so an added entry or
  // group appears with no change here. Go is two steps: the server answers with what the model call could cost and
  // nothing runs until you approve.
  let gridSeq = 0;
  function spendStrip(sp) {
    const s = el('div', 'spendstrip');
    if (!sp) { s.textContent = 'Spend: not available.'; return s; }
    s.append(el('span', '', 'This run ' + sp.run_usd), el('span', '', 'Bundles in these results ' + sp.bundle_usd),
             el('span', '', 'Last ' + sp.days + ' days ' + sp.last_days_usd));
    return s;
  }
  async function steeringGrid(turn) {
    const mine = ++gridSeq;
    document.querySelectorAll('.grid .go').forEach(b => { b.disabled = true; b.title = 'Go steers the newest search.'; });
    const box = el('section', 'grid'); box.append(el('h3', '', 'Steer these results'));
    (turn.steer || turn.cardcol || turn.results).append(box);    // order 034: in the steering panel
    let d;
    try { d = await (await fetch('/api/grid')).json(); } catch (e) { box.append(el('p', 'status err', 'Could not load the grid.')); return; }
    if (d.error) { box.append(el('p', 'status err', d.error)); return; }
    let strip = spendStrip(d.spend); box.append(strip);
    const remembered = new Set(d.remembered || []);
    const boxes = [];
    d.groups.forEach(g => {
      const entries = d.entries.filter(x => x.group === g);
      const fs = el('fieldset', 'gridgroup'); fs.append(el('legend', '', g));
      if (!entries.length) fs.append(el('span', 'unk', 'none listed yet'));
      entries.forEach(x => {
        const lab = el('label', 'tick'), cb = el('input'); cb.type = 'checkbox'; cb.value = x.id;
        cb.checked = remembered.has(x.id); boxes.push(cb);
        const tags = [];
        if (!x.built) tags.push('not built');
        if (x.paid === true) tags.push('costs money'); else if (x.paid == null) tags.push('cost not decided');
        lab.append(cb, el('span', '', ' ' + x.label));
        if (tags.length) lab.append(el('span', 'unk', ' · ' + tags.join(' · ')));
        fs.append(lab);
      });
      box.append(fs);
    });
    const row = el('div', 'gridgo'), goBtn = el('button', 'go', 'Go'); goBtn.type = 'button';
    const out = el('div', 'gridout'); row.append(goBtn); box.append(row, out);
    goBtn.addEventListener('click', async () => {
      if (mine !== gridSeq) return;
      const ticked = boxes.filter(b => b.checked).map(b => b.value);
      out.replaceChildren(el('p', 'status', 'Working out the cost…'));
      let e;
      try {
        e = await (await fetch('/api/go', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(Object.assign({ ticked }, modelPick && modelPick.value ? { model: modelPick.value } : {})) })).json();
      } catch (err) { e = { error: 'Could not reach the server.' }; }
      out.replaceChildren();
      if (e.error) { out.append(el('p', 'status err', e.error)); return; }
      if (e.free) { out.append(el('p', 'note', 'Writing a file calls no model, so it ran without asking.')); filesWritten(out, e); return; }
      const est = e.estimate, ask = el('div', 'approve');
      ask.append(el('p', '', 'Go runs a model (' + e.model + '). ' + (est.priced
        ? 'The first call could cost about ' + est.first_call_usd + ' (a prompt of about ' + est.prompt_tokens +
          ' tokens and a reply of up to ' + est.reply_tokens_max + '); the loop may make up to ' + est.max_calls + ' calls.'
        : 'There is no price for this model in the price book, so the cost cannot be estimated.')));
      if (e.not_built.length) ask.append(el('p', 'note', 'Not built yet, the loop will say so: ' + e.not_built.join(', ')));
      if (e.paid_ticked.length) ask.append(el('p', 'note', 'Ticked boxes that cost money: ' + e.paid_ticked.join(', ')));
      if (e.cost_undecided.length) ask.append(el('p', 'note', 'Ticked boxes whose cost is not decided: ' + e.cost_undecided.join(', ')));
      hookNote(ask, est);
      const yes = el('button', 'go', 'Approve and run'), no = el('button', 'linkbtn', 'Cancel');
      yes.type = no.type = 'button'; ask.append(yes, no); out.append(ask);
      const answer = async approve => {
        yes.disabled = no.disabled = true;
        let r;
        try {
          r = await (await fetch('/api/go', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: e.token, approve }) })).json();
        } catch (err) { r = { error: 'Could not reach the server.' }; }
        out.replaceChildren();
        if (r.error) return out.append(el('p', 'status err', r.error));
        if (r.cancelled) return out.append(el('p', 'note', 'Cancelled. ' + r.note));
        out.append(el('p', 'bubble', r.answer));
        filesWritten(out, r);
        (r.cards || []).forEach((c, i) => out.append(card(c, i)));
        hookIdeas(out, r.skill_hook);
        const fresh = spendStrip(r.spend); strip.replaceWith(fresh); strip = fresh;
      };
      yes.addEventListener('click', () => answer(true));
      no.addEventListener('click', () => answer(false));
    });
  }

  // Order 021: the answer above a search's cards, naming its sources. Order 026: it is written on its own after the
  // cards come back, with no cost box or approve button (typing the question is the approval); its cost shows with it.
  let turnSeq = 0;
  function answerSlot() {
    const box = el('section', 'answerbox');
    box.append(el('p', 'status', 'Writing the answer…'));
    return box;
  }
  // Order 029: each [S:.. M:..] mark in the answer is a highlighted "source" link to the raw message (the whole session
  // where the mark names only a session), opened in its own tab so the answer and the cards stay put. It names its
  // platform, which the server reads from the library's records. A mark not in the material the answer read says so.
  function sourceLink(src) {
    const a = el('a', 'source' + (src.in_material ? '' : ' outside'));
    a.href = src.href; a.target = '_blank'; a.rel = 'noopener noreferrer';
    a.title = 'Session ' + src.session_id + (src.message_id ? ', message ' + src.message_id : ' (the whole session)') +
      (src.in_material ? '' : '. Not in the material the answer read.');
    a.append(el('span', 'word', 'source'), el('span', 'plat', src.platform_label || 'platform unknown'));
    if (!src.in_material) a.append(el('span', 'flag', 'not in the material'));
    return a;
  }
  // Order 036: a source in a Sources list reads as the chat's title, date and platform; the session and message ids are
  // out of the way (on hover, and under "ids"), and still in written-out files.
  function sourceItem(src, anchor) {
    const li = el('li'), ids = 'Session ' + src.session_id + (src.message_id ? ', message ' + src.message_id : ', the whole session');
    const name = [src.title || '(untitled)', src.date ? when(src.date) : '', src.platform_label || 'platform unknown'].filter(Boolean).join(' · ');
    const main = src.href ? el('a', '', name) : el('span', '', name);
    if (src.href) { main.href = src.href; main.target = '_blank'; main.rel = 'noopener noreferrer'; }
    main.title = ids; li.append(main);
    if (anchor && src.card) { li.append(' · '); const l = el('a', '', 'result ' + src.card); l.href = '#' + anchor(src.session_id); li.append(l); }
    const d = el('details', 'ids'); d.append(el('summary', '', 'ids'), el('span', 'idtext', ids)); li.append(' ', d);
    return li;
  }
  function drawText(b, r) {
    if (!r.paragraphs) { r.text.split(/\n\s*\n/).forEach(t => { if (t.trim()) b.append(el('p', '', t)); }); return; }
    r.paragraphs.forEach(parts => {
      const p = el('p');
      parts.forEach(x => {
        const src = x.source == null ? null : r.sources[x.source];
        if (src) p.append(sourceLink(src)); else p.append(x.text != null ? x.text : '');
      });
      b.append(p);
    });
  }
  function drawAnswer(box, r, anchor) {
    box.replaceChildren();
    if (r.error) return box.append(el('p', 'status err', 'No answer: ' + r.error));
    const b = el('div', 'bubble answer');
    if (r.settled === false) b.classList.add('unsettled');
    if (r.skill) b.append(el('p', 'note skill', 'Skill: ' + (r.skill_label || r.skill)));   // order 036
    drawText(b, r);
    if (r.cut_note) b.append(el('p', 'note cut', r.cut_note));                             // order 036
    if (r.settled == null) b.append(el('p', 'note', 'The answer did not say whether the matches settle the question.'));
    if (r.sources.length) {
      const ul = el('ul', 'sources');
      r.sources.forEach(src => {
        const li = sourceItem(src, anchor);
        if (!src.in_material) li.append(el('span', 'unk', ' · not in the material the answer read'));
        ul.append(li);
      });
      b.append(el('h3', '', 'Sources'), ul);
    }
    if ((r.left_out || []).length) b.append(el('p', 'note', 'Results whose conversations were not read (over the material limit): ' + r.left_out.join(', ')));
    (r.notes || []).forEach(t => b.append(el('p', 'note', t)));
    b.append(el('p', 'note', 'Model ' + r.model + '. This answer: ' + (r.cost_usd || 'cost not available') +
      '. This search so far: ' + (r.spend ? r.spend.run_usd : 'spend not available') + '.'));
    if (r.note) b.append(el('p', 'note', r.note));
    box.append(b);
  }
  // Order 022: Hard Search. Pick the results that are your topic, confirm, and the starting bundle comes back free
  // (7 days each way, both platforms). Then each next pursuit waits for you: free ones run when picked, the paid one
  // shows its cost and asks first, and one that could pass the chase's dollar limit does not run.
  let hsSeq = 0;
  function hardSearch() {
    const box = el('section', 'hardsearch'), picks = new Map();
    const head = el('p', 'note'), row = el('div', 'actions');
    const limit = el('input', 'limit'); limit.type = 'number'; limit.min = '0'; limit.step = '0.01'; limit.value = '1.00';
    limit.setAttribute('aria-label', 'Dollar limit for this chase');
    const confirmBtn = el('button', 'go', 'Confirm topic and start'), clear = el('button', 'linkbtn', 'Clear');
    confirmBtn.type = clear.type = 'button';
    const out = el('div', 'hsout');
    const paint = () => {
      head.textContent = picks.size
        ? 'Hard Search topic: ' + [...picks.values()].map(c => c.title).join('; ') + '. Confirm to start.'
        : 'Hard Search: press Hard Search on the results that are your topic, then confirm.';
      confirmBtn.disabled = !picks.size; clear.hidden = !picks.size;
    };
    const lim = el('label', 'tick'); lim.append(el('span', '', 'Limit for this chase $'), limit);
    row.append(confirmBtn, lim, clear); box.append(head, row, out); paint();
    clear.addEventListener('click', () => { picks.clear(); box.closest('.turn').querySelectorAll('.pick')
      .forEach(b => { b.setAttribute('aria-pressed', 'false'); b.textContent = 'Hard Search'; }); paint(); });
    const post = async (url, body) => {
      try { const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        return await r.json(); } catch (e) { return { error: 'Could not reach the server.' }; }
    };
    let mine = 0;
    confirmBtn.addEventListener('click', async () => {
      mine = ++hsSeq; confirmBtn.disabled = true; out.replaceChildren(el('p', 'status', 'Fetching the starting bundle…'));
      const s = await post('/api/hardsearch/start', { confirm: true, limit_usd: limit.value,
        picks: [...picks.values()].map(c => ({ session_id: c.session_id, message_ids: c.message_ids || [] })) });
      confirmBtn.disabled = false;
      if (s.error) return out.replaceChildren(el('p', 'status err', s.error));
      chase(s);
    });
    function line(l) {
      const li = el('li');
      li.append(el('div', 'msghead', [when(l.at), PLATFORM[l.platform] || l.platform, l.title].filter(Boolean).join(' · ')),
        el('div', 'unk', 'Session ' + l.session_id + ' · messages ' + (l.message_ids.join(', ') || 'none named')),
        el('p', '', l.snippet));
      return li;
    }
    function lines(ls) { const ul = el('ul', 'hslines'); ls.forEach(l => ul.append(line(l))); return ul; }
    function chase(s) {
      out.replaceChildren();
      if (mine !== hsSeq) { out.append(el('p', 'note', 'A newer Hard Search has started; this one is no longer live.')); return; }
      out.append(el('h3', '', 'Hard Search: ' + s.question));
      out.append(el('p', 'note', 'Started ' + s.window.days_each_way + ' days each way: ' + when(s.window.from) + ' to ' +
        when(s.window.to) + '. Found so far: ' + s.found.lines + ' hits in ' + s.found.sessions + ' sessions (' +
        (s.found.platforms.map(p => PLATFORM[p] || p).join(' and ') || 'none') + ').'));
      const money = el('div', 'actions'), box2 = el('input', 'limit'); box2.type = 'number'; box2.min = '0'; box2.step = '0.01';
      box2.value = (s.limit_microusd / 1e6).toFixed(2); box2.setAttribute('aria-label', 'Dollar limit for this chase');
      const set = el('button', 'linkbtn', 'Set limit'); set.type = 'button';
      money.append(el('span', '', 'Spent ' + s.spent_usd + ' of a $'), box2, el('span', '', ' limit'), set);
      set.addEventListener('click', async () => { const r = await post('/api/hardsearch/limit', { limit_usd: box2.value });
        if (r.error) money.append(el('p', 'status err', r.error)); else chase(r); });
      out.append(money);
      s.steps.forEach(st => {
        const sec = el('div', 'hsstep');
        sec.append(el('h4', '', 'Step ' + st.n + ': ' + st.label + (st.free ? ' (free)' : ' (cost ' + st.cost_usd + ')')));
        if (st.phrasings) sec.append(el('p', 'note', 'Phrasings searched: ' + st.phrasings.join('; ')));
        sec.append(el('p', 'note', st.new.length + ' new hits in ' + st.sessions_new + ' sessions' +
          (st.seen_again ? '; ' + st.seen_again + ' already found' : '') + '.'));
        if (st.new.length) sec.append(lines(st.new));
        out.append(sec);
      });
      const next = el('div', 'hsnext'); next.append(el('h4', '', 'Next pursuit'));
      const ask = el('div', 'hsask');
      s.offers.forEach(o => {
        const b = el('button', o.paid ? 'linkbtn paid' : 'linkbtn', o.label + (o.paid ? ' (costs money, asks first)' : ''));
        b.type = 'button';
        b.addEventListener('click', async () => {
          next.querySelectorAll('button').forEach(x => { x.disabled = true; });
          ask.replaceChildren(el('p', 'status', o.paid ? 'Working out the cost…' : 'Searching…'));
          const r = await post('/api/hardsearch/step', Object.assign({ offer_id: o.id },
            modelPick && modelPick.value ? { model: modelPick.value } : {}));
          if (r.needs_approval) return approve(r);
          if (r.error) { next.querySelectorAll('button').forEach(x => { x.disabled = false; });
            return ask.replaceChildren(el('p', 'status err', r.error)); }
          chase(r);
        });
        next.append(b);
      });
      next.append(ask);
      function approve(e) {
        const est = e.estimate, a = el('div', 'approve');
        a.append(el('p', '', 'This step is one model call (' + e.model + '). It could cost up to ' + est.first_call_usd +
          '. This chase has spent ' + est.spent_usd + ' of its ' + est.limit_usd + ' limit. ' + est.covers));
        hookNote(a, est);
        const yes = el('button', 'go', 'Approve and run'), no = el('button', 'linkbtn', 'Cancel');
        yes.type = no.type = 'button'; a.append(yes, no); ask.replaceChildren(a);
        const decide = async ok => {
          yes.disabled = no.disabled = true;
          const r = await post('/api/hardsearch/step', { token: e.token, approve: ok });
          if (r.cancelled || r.error) { next.querySelectorAll('button').forEach(x => { x.disabled = false; });
            return ask.replaceChildren(el('p', r.error ? 'status err' : 'note', r.error || 'Cancelled. ' + r.note)); }
          chase(r); if (r.note) out.append(el('p', 'note', r.note));
          hookIdeas(out, r.skill_hook);
        };
        yes.addEventListener('click', () => decide(true)); no.addEventListener('click', () => decide(false));
      }
      out.append(next);
      const views = el('div', 'actions'), view = el('div', 'hsview');
      const tl = el('button', 'linkbtn', 'Timeline'), rel = el('button', 'linkbtn', 'Related chats');
      tl.type = rel.type = 'button'; views.append(tl, rel); out.append(views, view);
      tl.addEventListener('click', () => view.replaceChildren(el('h4', '', 'Timeline: every hit in date order'), lines(s.timeline)));
      rel.addEventListener('click', async () => {
        view.replaceChildren(el('p', 'status', 'Looking for chats near in meaning…'));
        let r; try { r = await (await fetch('/api/hardsearch/related')).json(); } catch (e) { r = { error: 'Could not reach the server.' }; }
        if (r.error) return view.replaceChildren(el('p', 'status err', r.error));
        view.replaceChildren(el('h4', '', 'Related chats: sessions near in meaning, not found yet'),
          r.related.length ? lines(r.related) : el('p', 'note', 'None.'));
      });
    }
    return {
      box,
      toggle(c) { if (picks.has(c.session_id)) picks.delete(c.session_id); else picks.set(c.session_id, c); paint();
        return picks.has(c.session_id); },
    };
  }

  function filesWritten(out, r) {
    if (r.write_error) out.append(el('p', 'status err', r.write_error));
    if (r.written && r.written.length) { const ul = el('ul', 'files'); r.written.forEach(f => ul.append(el('li', '', f)));
      out.append(el('p', 'note', 'Written:'), ul); }
  }

  // One turn = your message, then a status line, then cards (or a plain note).
  function addTurn(question) {
    const t = el('section', 'turn'), status = el('p', 'status'), results = el('div', 'results');
    t.append(el('div', 'you', question), status, results); thread.append(t);
    const say = (text, cls) => {
      status.className = 'status' + (cls ? ' ' + cls : ''); status.replaceChildren();
      if (!text) return;
      if (!cls) status.append(el('span', 'dot'));
      status.append(el('span', 'line', text));
    };
    return { t, say, results };
  }

  // A typed help question or a refusal: a plain answer, no cards. The user can always search anyway.
  function helpBubble(turn, msg, question) {
    const b = el('div', 'bubble ' + msg.kind);
    if (msg.kind === 'help' && msg.help) {
      b.append(el('h3', '', msg.help.title));
      msg.help.paragraphs.forEach(t => b.append(el('p', '', t)));
      if (msg.help.bullets.length) { const ul = el('ul'); msg.help.bullets.forEach(t => ul.append(el('li', '', t))); b.append(ul); }
    } else b.append(el('p', '', msg.answer));
    const row = el('div', 'actions');
    if (msg.kind === 'help') { const h = el('button', 'linkbtn', 'Open the full help'); h.type = 'button';
      h.addEventListener('click', () => openHelpSheet()); row.append(h); }
    if (msg.can_search) { const s = el('button', 'linkbtn', 'Search my chats instead'); s.type = 'button';
      s.addEventListener('click', () => { if (!busy) { s.disabled = true; ask(question, true); } }); row.append(s); }
    b.append(row); turn.results.append(b);
  }

  function show(turn, msg, question) {
    if (msg.type === 'trace') return trace.add(msg.event);
    if (msg.type === 'progress') return turn.say(msg.text);
    if (msg.type === 'error') return turn.say(msg.message, 'err');
    if (msg.type === 'answer') { turn.say(''); if (turn.answer) drawAnswer(turn.answer.box, msg, turn.answer.anchor); return; }
    if (msg.type === 'skill_hook') {                 // order 037: under the answer, or under the search's note
      const where = turn.answer ? turn.answer.box.parentNode : turn.results;
      if (where) hookIdeas(where, msg); return;
    }
    if (msg.type === 'result') {
      turn.say('');
      if (msg.kind === 'help' || msg.kind === 'refuse') helpBubble(turn, msg, question);
      else if (msg.cards.length) {
        const n = ++turnSeq, anchor = sid => 't' + n + '-card-' + sid;
        // Order 034: three panels side by side, all on one screen: steering (the grid), summary (the answer) and
        // cards (the Hard Search box, then the cards). Each scrolls on its own and has an Expand button. On a window
        // too narrow for three columns they are a series of panels, one under the other, in the same order.
        const steer = panel('steering', 'Steering'), sum = panel('summary', 'Summary'),
              cards = panel('cards', 'Cards', msg.cards.length);
        sum.body.classList.add('answercol'); cards.body.classList.add('cardcol');
        turn.results.classList.add('panels'); turn.results.append(steer.sec, sum.sec, cards.sec);
        turn.steer = steer.body; turn.cardcol = cards.body; document.body.classList.add('wide');
        if (msg.answering) { turn.answer = { box: answerSlot(), anchor }; sum.body.append(turn.answer.box); }
        else sum.body.append(el('p', 'note', 'This search has no written answer.'));
        const hs = hardSearch();
        turn.cardcol.append(hs.box);
        msg.cards.forEach((c, i) => turn.cardcol.append(card(c, i, anchor, hs))); steeringGrid(turn);
        fitPanels();
      }
      else turn.results.append(el('p', 'note', msg.answer));
      if (window.top === window) turn.t.scrollIntoView({ behavior: 'smooth', block: 'start' });   // your question at the top, results below
    }
  }

  // Order 034: the three panels. On a wide window the panels' row is sized to the screen between your question and
  // the search box at the bottom, so all three are visible with no page scroll; each panel's body scrolls on its own.
  // Expand makes one panel take over the window; "Back to all three" (or Escape) puts it back. The panel is the same
  // element throughout, so ticks, open card results and each panel's scroll position stay as they were.
  const dockBox = document.getElementById('dock');
  const WIDE = window.matchMedia('(min-width: 1100px)');
  let expanded = null, pageY = 0;
  function panel(name, title, count) {
    const sec = el('section', 'panel'); sec.dataset.panel = name;
    const head = el('header', 'panelhead'), h = el('h2', '', title);
    if (count != null) h.append(el('span', 'count', ' ' + count));
    const btn = el('button', 'expand', 'Expand'); btn.type = 'button'; btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-label', 'Expand the ' + title.toLowerCase() + ' panel');
    btn.addEventListener('click', () => expanded === sec ? collapse() : expand(sec));
    head.append(h, btn);
    const body = el('div', 'panelbody'); body.tabIndex = 0;
    body.setAttribute('role', 'region'); body.setAttribute('aria-label', title);
    sec.append(head, body);
    return { sec, body };
  }
  function expand(sec) {
    if (expanded) collapse();
    pageY = window.scrollY; expanded = sec;
    sec.classList.add('expanded'); document.body.classList.add('expanded');
    const b = sec.querySelector('.expand'); b.textContent = 'Back to all three'; b.setAttribute('aria-expanded', 'true');
    b.setAttribute('aria-label', 'Back to all three panels'); b.focus();
  }
  function collapse() {
    if (!expanded) return;
    const sec = expanded; expanded = null;
    sec.classList.remove('expanded'); document.body.classList.remove('expanded');
    const b = sec.querySelector('.expand'), title = sec.querySelector('h2').firstChild.textContent;
    b.textContent = 'Expand'; b.setAttribute('aria-expanded', 'false');
    b.setAttribute('aria-label', 'Expand the ' + title.toLowerCase() + ' panel');
    window.scrollTo(0, pageY); b.focus({ preventScroll: true });
  }
  function fitPanels() {
    const dockH = dockBox.getBoundingClientRect().height, wideRows = WIDE.matches && document.querySelector('.results.panels');
    // Room under the newest turn for the search box, so the page can scroll that turn to the top of the screen.
    document.querySelector('main').style.paddingBottom = wideRows ? Math.ceil(dockH + 8) + 'px' : '';
    document.querySelectorAll('.results.panels').forEach(r => {
      if (!WIDE.matches) { r.style.height = ''; return; }
      const turnEl = r.closest('.turn'), above = r.getBoundingClientRect().top - turnEl.getBoundingClientRect().top;
      // 16px: where the turn sits when scrolled to the top (its scroll-margin); 8px of air above the search box.
      r.style.height = Math.max(320, Math.floor(window.innerHeight - dockH - 16 - above - 8)) + 'px';
    });
  }
  window.addEventListener('resize', fitPanels);
  // Escape puts an expanded panel back, unless help, research or the trace is open: Escape closes that first. Listened
  // for on the window before anything else, so those are still seen as open here.
  window.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !expanded) return;
    if ([...document.querySelectorAll('.scrim')].some(x => !x.hidden) || document.querySelector('#trace.open')) return;
    collapse();
  }, true);
  // The answer's "result N" links jump to a card. Inside a panel, scroll that panel only, so the page and the other
  // two panels stay where they are; if another panel is expanded, go back to all three first.
  thread.addEventListener('click', e => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || !a.closest('.panels')) return;
    const target = document.getElementById(decodeURIComponent(a.getAttribute('href').slice(1)));
    const body = target && target.closest('.panelbody');
    if (!body) return;
    e.preventDefault();
    if (expanded && !expanded.contains(target)) collapse();
    if (getComputedStyle(body).overflowY === 'visible') target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    else body.scrollTo({ top: body.scrollTop + target.getBoundingClientRect().top - body.getBoundingClientRect().top - 8,
                         behavior: 'smooth' });
    target.classList.add('flash'); setTimeout(() => target.classList.remove('flash'), 1200);
  });

  // Slide the box from the middle of the screen down to its docked place.
  function dock() {
    if (document.body.classList.contains('active')) return;
    const first = form.getBoundingClientRect();
    document.body.classList.add('active'); newBtn.hidden = false;
    const last = form.getBoundingClientRect();
    form.animate([{ transform: `translateY(${first.top - last.top}px)` }, { transform: 'none' }],
                 { duration: 600, easing: 'cubic-bezier(.2,.7,.2,1)' });
  }

  async function ask(question, forceSearch) {
    busy = true; collapse(); dock(); input.value = '';
    const turn = addTurn(question); turn.say('Starting…');
    document.body.classList.add('busy');
    if (window.top === window) turn.t.scrollIntoView({ behavior: 'smooth', block: 'start' });
    try {
      const r = await fetch('/api/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                          body: JSON.stringify(Object.assign({ question }, forceSearch ? { route: 'search' } : {},
                                                    modelPick && modelPick.value ? { model: modelPick.value } : {})) });
      if (!r.ok || !r.body) { const e = await r.json().catch(() => ({})); return turn.say(e.error || 'The server said no.', 'err'); }
      const reader = r.body.getReader(), dec = new TextDecoder(); let buf = '';
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let nl; while ((nl = buf.indexOf('\n')) >= 0) { const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1); if (line) show(turn, JSON.parse(line), question); }
      }
    } catch (e) { turn.say('Could not reach the server.', 'err'); }
    finally { busy = false; document.body.classList.remove('busy'); input.focus(); }
  }

  form.addEventListener('submit', e => {
    e.preventDefault();
    const q = input.value.trim();
    if (q && !busy) ask(q);
  });

  // In demo mode only, ?q=... asks on load (for screenshots and the palette page). Never on a real archive.
  const auto = new URLSearchParams(location.search).get('q');
  if (auto && document.body.dataset.demo) { input.value = auto; setTimeout(() => ask(auto), 50); }

  newBtn.addEventListener('click', async () => {
    if (busy) return;
    collapse();
    try { await fetch('/api/new', { method: 'POST' }); } catch (e) {}
    trace.clear(); thread.replaceChildren(); document.body.classList.remove('active', 'wide'); newBtn.hidden = true;
    fitPanels();
    window.scrollTo(0, 0); input.focus();
  });
})();
