/* Order 037: the skill improvement hook on the page.
   At the end of a run that called a model, the server asks whether improvements to skills are identified and sends
   what it proposes with the run. Each proposal shows which skill (or a new one), what would change (now and proposed)
   and why; nothing changes until you press Approve on that one proposal. Approved changes can be undone. You can add a
   remark of your own to any run. The Skills button opens everything: the switch, every proposal, the changes made with
   Undo, your remarks and the skills as they are now. Nothing here calls a model. */
(function () {
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
    if (text != null) e.textContent = text; return e; };
  const post = async (url, body) => {
    try { const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}) }); return await r.json(); }
    catch (e) { return { error: 'Could not reach the server.' }; }
  };
  const PART = { label: 'its name on the page', match: 'its match words', search: 'what the search is told',
                 answer: 'what the answer is told' };
  const STATUS = { waiting: 'Waiting for your yes', approved: 'Approved: the skill file was changed',
                   declined: 'Declined: nothing changed', undone: 'Undone: the skill file is back as it was' };

  // One proposal: which skill, what would change, why, where it came from, and its buttons.
  function proposal(p, opts) {
    const box = el('div', 'skillprop');
    const draw = (q) => {
      box.replaceChildren();
      box.append(el('h4', '', q.is_new ? 'New skill: ' + q.skill : 'Change to the ' + q.skill + ' skill: ' + (PART[q.section] || q.section)));
      if (q.why) box.append(el('p', '', q.why));
      if (opts && opts.from) box.append(el('p', 'note', 'From: ' + q.from.what + (q.from.question ? ', "' + q.from.question + '"' : '') +
        ' (' + (q.from.at || '') + ', ' + (q.from.model || '') + ')'));
      if (!q.is_new) { box.append(el('div', 'msghead', 'Now'), el('pre', 'raw', q.now || '(empty)')); }
      box.append(el('div', 'msghead', q.is_new ? 'The new skill file' : 'Proposed'), el('pre', 'raw', q.text));
      box.append(el('p', 'note skillstatus', STATUS[q.status] || q.status));
      const row = el('div', 'actions'), out = el('div');
      const act = async (url) => {
        row.querySelectorAll('button').forEach(b => { b.disabled = true; });
        const r = await post(url);
        if (r.error) { out.replaceChildren(el('p', 'status err', r.error)); row.querySelectorAll('button').forEach(b => { b.disabled = false; }); return; }
        draw(r);
      };
      if (q.status === 'waiting') {
        const yes = el('button', 'go', 'Approve this change'), no = el('button', 'linkbtn', 'Decline');
        yes.type = no.type = 'button';
        yes.addEventListener('click', () => act('/api/skills/proposal/' + q.proposal_id + '/approve'));
        no.addEventListener('click', () => act('/api/skills/proposal/' + q.proposal_id + '/decline'));
        row.append(yes, no);
      } else if (q.status === 'approved' && q.change_id) {
        const undo = el('button', 'linkbtn', 'Undo this change'); undo.type = 'button';
        undo.addEventListener('click', () => act('/api/skills/change/' + q.change_id + '/undo'));
        row.append(undo);
      }
      box.append(row, out);
    };
    draw(p);
    return box;
  }

  // Your own remark, on a run (run and kind given) or on the skills in general.
  function remarkBox(ctx, onSaved) {
    const box = el('div', 'skillremark'), t = el('textarea'); t.rows = 2;
    t.placeholder = 'A remark of your own on how this could give better results';
    t.setAttribute('aria-label', 'Your remark');
    const b = el('button', 'linkbtn', 'Add my remark'), out = el('div'); b.type = 'button';
    b.addEventListener('click', async () => {
      b.disabled = true;
      const r = await post('/api/skills/remark', Object.assign({ text: t.value }, ctx || {}));
      b.disabled = false;
      if (r.error) return out.replaceChildren(el('p', 'status err', r.error));
      t.value = ''; out.replaceChildren(el('p', 'note', 'Written down. Nothing was changed and no model was called.'));
      if (onSaved) onSaved(r);
    });
    box.append(t, b, out);
    return box;
  }

  // What a run's hook gave: drawn under the run's result.
  function ideas(hook, ctx) {
    const box = el('section', 'skillideas');
    box.append(el('h3', '', 'Skill improvements'));
    if (!hook) return box;
    if (hook.status === 'skipped' || hook.status === 'error') box.append(el('p', 'note', hook.note || 'Not asked.'));
    else if (!hook.proposals.length) box.append(el('p', 'note', 'None identified from this run.'));
    hook.proposals.forEach(p => box.append(proposal(p)));
    if (hook.asked) box.append(el('p', 'note', 'Asking cost ' + hook.cost_usd + ' (' + hook.model + ').' +
      (hook.note && hook.status === 'asked' ? ' ' + hook.note : '')));
    box.append(remarkBox(Object.assign({ run: hook.run, kind: hook.kind }, ctx || {})));
    return box;
  }

  // The line an estimate gets for the hook (or null when the estimate says nothing about it).
  function estimateLine(est) {
    const h = est && est.skill_hook;
    return h && h.note ? h.note : null;
  }

  window.harvestSkills = { ideas, estimateLine, proposal, remarkBox };

  // ---- the Skills sheet --------------------------------------------------------------------------------------------
  const scrim = document.getElementById('skills');
  if (!scrim) return;
  const sheet = scrim.querySelector('.sheet'), body = document.getElementById('skillsbody');
  async function load() {
    body.replaceChildren(el('p', 'status', 'Loading…'));
    let d;
    try { d = await (await fetch('/api/skills')).json(); } catch (e) { d = { error: 'Could not reach the server.' }; }
    body.replaceChildren();
    if (d.error) return body.append(el('p', 'status err', d.error));
    const sw = el('label', 'tick'), cb = el('input'); cb.type = 'checkbox'; cb.checked = !!d.on;
    sw.append(cb, el('span', '', ' At the end of each run that calls a model, ask whether improvements to skills are identified (one more paid call per run)'));
    const swOut = el('span', 'note');
    cb.addEventListener('change', async () => {
      const r = await post('/api/skills/switch', { on: cb.checked });
      swOut.textContent = r.error ? ' ' + r.error : (r.on ? ' On.' : ' Off: nothing is asked and nothing is added to estimates.');
    });
    body.append(sw, swOut, el('p', 'note', 'Asked ' + d.asked + ' times so far, ' + d.spent_usd + ' in all.'));
    const waiting = d.proposals.filter(p => p.status === 'waiting'), rest = d.proposals.filter(p => p.status !== 'waiting');
    body.append(el('h3', '', 'Waiting for your yes (' + waiting.length + ')'));
    if (!waiting.length) body.append(el('p', 'note', 'None.'));
    waiting.forEach(p => body.append(proposal(p, { from: true })));
    body.append(el('h3', '', 'Changes made'));
    if (!d.changes.length) body.append(el('p', 'note', 'None yet.'));
    d.changes.forEach(c => {
      const row = el('div', 'skillprop');
      row.append(el('h4', '', c.skill + ' (' + c.file + '), ' + c.at + (c.undone_at ? ', undone ' + c.undone_at : '')));
      const det = el('details'); det.append(el('summary', '', 'Before and after'),
        el('div', 'msghead', 'Before'), el('pre', 'raw', c.before == null ? '(no file: a new skill)' : c.before),
        el('div', 'msghead', 'After'), el('pre', 'raw', c.after));
      row.append(det);
      if (!c.undone_at) { const u = el('button', 'linkbtn', 'Undo this change'), out = el('div'); u.type = 'button';
        u.addEventListener('click', async () => { u.disabled = true;
          const r = await post('/api/skills/change/' + c.change_id + '/undo');
          if (r.error) { u.disabled = false; return out.replaceChildren(el('p', 'status err', r.error)); }
          load(); });
        row.append(u, out); }
      body.append(row);
    });
    body.append(el('h3', '', 'Your remarks'), remarkBox({}, load));
    if (!d.remarks.length) body.append(el('p', 'note', 'None yet.'));
    const ul = el('ul'); d.remarks.forEach(r => ul.append(el('li', '', r.at + (r.kind ? ' · ' + r.kind : '') +
      (r.skill ? ' · ' + r.skill : '') + ': ' + r.text))); body.append(ul);
    if (rest.length) { const det = el('details'); det.append(el('summary', '', 'Earlier proposals (' + rest.length + ')'));
      rest.forEach(p => det.append(proposal(p, { from: true }))); body.append(det); }
    body.append(el('h3', '', 'Skills now'));
    d.skills.forEach(s => { const det = el('details'); det.append(el('summary', '', s.label + ' (' + s.name + ')'),
      el('div', 'msghead', 'Match words'), el('pre', 'raw', s.match.join(', ')),
      el('div', 'msghead', 'Search'), el('pre', 'raw', s.search), el('div', 'msghead', 'Answer'), el('pre', 'raw', s.answer));
      body.append(det); });
  }
  const isOpen = () => !scrim.hidden;
  function open() { scrim.hidden = false; requestAnimationFrame(() => scrim.classList.add('open')); sheet.focus(); load(); }
  function close() { scrim.classList.remove('open'); setTimeout(() => { scrim.hidden = true; }, 200); }
  document.getElementById('skillsbtn').addEventListener('click', () => isOpen() ? close() : open());
  document.getElementById('skillsclose').addEventListener('click', close);
  scrim.addEventListener('click', (e) => { if (e.target === scrim) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && isOpen()) close(); });
})();
