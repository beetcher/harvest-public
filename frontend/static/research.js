/* Order 028: Research the whole library. Two steps like every paid thing on the page: the estimates first (free,
   nothing called), then the depth, a cap you type (no default) and Approve. Progress shows while it reads; Stop keeps
   what it found; Go on asks again with what is left and its estimate. */
(function () {
  const scrim = document.getElementById('research');
  if (!scrim) return;
  const $ = (id) => document.getElementById(id);
  const sheet = scrim.querySelector('.sheet');
  const choice = $('rchoice'), runBox = $('rrun'), list = $('rlist');
  let current = null, timer = null;

  const el = (tag, attrs, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === 'text') n.textContent = v; else if (k === 'on') Object.entries(v).forEach(([e, f]) => n.addEventListener(e, f));
      else if (v !== null && v !== undefined && v !== false) n.setAttribute(k, v === true ? '' : v);
    }
    kids.flat().forEach((c) => c !== null && c !== undefined && n.append(c));
    return n;
  };
  const post = (url, body) => fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                          body: JSON.stringify(body || {})}).then((r) => r.json());
  const get = (url) => fetch(url).then((r) => r.json());
  const err = (box, msg) => box.append(el('p', {class: 'err', role: 'alert', text: msg}));
  const money = (e) => e ? `about ${e.about_usd}, at most ${e.most_usd}` : '';
  const calls = (e) => e ? `${e.calls} call${e.calls === 1 ? '' : 's'}` : '';

  function open() {
    scrim.hidden = false; requestAnimationFrame(() => scrim.classList.add('open')); sheet.focus();
    loadRuns();
  }
  function close() {
    scrim.classList.remove('open'); setTimeout(() => { scrim.hidden = true; }, 200);
  }
  $('researchbtn').addEventListener('click', open);
  $('rclose').addEventListener('click', close);
  scrim.addEventListener('click', (e) => { if (e.target === scrim) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !scrim.hidden) close(); });

  // Order 032: the joining call (the same idea found in several chats becomes one item), part of the run and its cap.
  function joinLine(j, note) {
    if (!j || !j.calls) return null;
    return el('span', {class: 'misses', text: `Joining: ${calls(j)}, ${money(j)}. ${note || ''}`});
  }

  function capBox(id) {
    return [el('label', {for: id, text: 'Dollar cap for this run'}),
            el('input', {id, type: 'text', inputmode: 'decimal', placeholder: 'Type a cap, like 2.00', value: ''})];
  }

  // Step 1: the estimates. Free.
  $('rform').addEventListener('submit', async (e) => {
    e.preventDefault();
    choice.hidden = false; choice.replaceChildren(el('p', {class: 'rnote', text: 'Working out the estimates…'}));
    const model = ($('model') || {}).value;
    const v = await post('/api/research/estimate', {question: $('rq').value, meaning_n: $('rn').value, model});
    choice.replaceChildren();
    if (v.error) return err(choice, v.error);
    choice.append(el('p', {class: 'rnote', text: `${v.sessions_total} chats in the library; ${v.with_summary} have a ` +
                                                 `summary. Model: ${v.model}. ${v.covers}`}));
    v.depths.forEach((d, i) => {
      const id = `rd-${d.depth}`;
      const line = d.then ? `${d.estimate.chats} summaries: ${calls(d.estimate)}, ${money(d.estimate)}. ${d.then_note}`
                          : `${d.chats} chats: ${calls(d.estimate)}, ${money(d.estimate)}.`;
      choice.append(el('label', {class: 'depth', for: id},
        el('input', {type: 'radio', name: 'rdepth', id, value: d.depth}),
        el('span', {}, el('strong', {text: d.label}), ' ', line),
        joinLine(d.join, d.join_note),
        el('span', {class: 'misses', text: d.misses})));
    });
    const hk = window.harvestSkills && window.harvestSkills.estimateLine(v);   // order 037
    if (hk) choice.append(el('p', {class: 'rnote', text: hk}));
    choice.append(...capBox('rcap'));
    const approve = el('button', {type: 'button', text: 'Approve and start'});
    const cancel = el('button', {type: 'button', class: 'quiet', text: 'Cancel'});
    choice.append(approve, ' ', cancel);
    cancel.addEventListener('click', async () => {
      await post('/api/research/start', {token: v.token, approve: false}); choice.replaceChildren(); choice.hidden = true;
    });
    approve.addEventListener('click', async () => {
      const pick = choice.querySelector('input[name=rdepth]:checked');
      choice.querySelectorAll('.err').forEach((n) => n.remove());
      if (!pick) return err(choice, 'Pick how much it reads.');
      approve.disabled = true;
      const st = await post('/api/research/start', {token: v.token, depth: pick.value, cap_usd: $('rcap').value,
                                                    approve: true});
      approve.disabled = false;
      if (st.error) return err(choice, st.error);
      choice.replaceChildren(); choice.hidden = true;
      show(st);
    });
  });

  function stopReason(st) {
    if (st.error) return `It stopped on an error: ${st.error}`;
    if (!st.stop) return null;
    if (st.stop.by === 'cap') return st.stop.why;
    if (st.stop.by === 'you') return 'You stopped it. What it found is kept.';
    if (st.stop.error) return `It stopped on an error: ${st.stop.error}`;
    return null;
  }

  // Where a run stands, with what it found.
  function show(st) {
    current = st.run_id; runBox.hidden = false;
    const status = {approved: 'Reading', interrupted: 'Not reading (the page was restarted)', stopped: 'Stopped',
                    finished: 'Finished', waiting: 'Read the summaries; waiting for your yes to open the chats',
                    error: 'Stopped on an error', new: 'Waiting for your yes'}[st.status] || st.status;
    const kids = [el('h3', {text: st.question}),
                  el('p', {class: 'rnote', text: `${st.label}. ${status}. Spent ${st.spent_usd}` +
                    (st.cap_usd ? ` of the ${st.cap_usd} cap` : '') + ` with ${st.model}; ${st.calls} paid calls` +
                    (st.reused ? `, ${st.reused} batches reused at no cost` : '') + '.'})];
    if (st.depth === 'summaries') {
      kids.push(el('p', {class: 'rnote', text: `Summaries read: ${st.summaries_read} of ${st.summaries_total}. ` +
        `Chats they point at: ${st.picked.length}.`}));
    }
    if (st.chats_total) {
      kids.push(el('progress', {max: st.chats_total, value: st.chats_read}),
                el('p', {class: 'rnote', text: `Chats read whole: ${st.chats_read} of ${st.chats_total}.` +
                  (st.not_read.length && st.status !== 'approved' ? ` Not read: ${st.not_read.length}.` : '')}));
    }
    if (st.running && st.progress) {
      kids.push(el('p', {class: 'rnote', text: `Batch ${st.progress.batch}: ${st.progress.kind}` +
                                               (st.progress.title ? `, ${st.progress.title}` : '') + '…'}));
    }
    const why = stopReason(st);
    if (why) kids.push(el('p', {class: 'err', text: why}));
    st.notes.forEach((n) => kids.push(el('p', {class: 'rnote', text: n})));
    const btns = el('div', {});
    if (st.running) {
      const stop = el('button', {type: 'button', text: 'Stop'});
      stop.addEventListener('click', async () => { stop.disabled = true; await post(`/api/research/${st.run_id}/stop`); });
      btns.append(stop);
    } else if (st.status !== 'finished') {
      const on = el('button', {type: 'button', text: st.status === 'waiting' ? 'Open the chats…' : 'Go on…'});
      on.addEventListener('click', () => goOn(st.run_id, btns));
      btns.append(on);
    }
    kids.push(btns);
    kids.push(el('h3', {text: `Found: ${st.items.length} (Todd ${st.said_by.Todd}, Assistant ${st.said_by.Assistant}` +
                              (st.said_by.Both ? `, both ${st.said_by.Both}` : '') + ')'}));
    const where = (x) => el('div', {class: 'where', text: `${x.platform || ''} · ${x.date || ''} · ${x.title || ''} · ` +
                                                         `session ${x.session_id} · message ${x.message_id}`});
    const quote = (x) => x.quote ? el('q', {text: x.quote + (x.quote_checked ? '' : ' (not found word for word in the message)')}) : null;
    kids.push(el('ol', {class: 'items'}, st.items.map((x) => {
      const src = x.sources || [x];
      if (src.length < 2) {
        return el('li', {}, el('span', {class: 'who', text: x.said_by}), el('strong', {text: x.what}), where(x), quote(x));
      }
      // Order 032: the same idea found in several places, shown once; open it to see every place it was found.
      return el('li', {class: 'joined'}, el('span', {class: 'who', text: x.said_by}), el('strong', {text: x.what}),
        el('div', {class: 'where', text: `Found in ${src.length} places, ${x.chats} chat${x.chats === 1 ? '' : 's'}`}),
        el('details', {}, el('summary', {text: `See what was joined (${src.length})`}),
          el('ol', {}, src.map((s) => el('li', {}, el('span', {class: 'who', text: s.said_by}),
            el('strong', {text: s.what}), where(s), quote(s))))));
    })));
    if (st.items.length) kids.push(writeBox(st.run_id));
    // Order 037: what the skill improvement hook proposed once the research finished.
    if (window.harvestSkills) (st.skill_hook || []).forEach((h) => kids.push(window.harvestSkills.ideas(h)));
    runBox.replaceChildren(...kids);
    clearTimeout(timer);
    if (st.running) timer = setTimeout(() => refresh(st.run_id), 1500);
    else loadRuns();
  }

  async function refresh(id) {
    if (id !== current) return;
    const st = await get(`/api/research/${id}`);
    if (st.error && !st.run_id) return err(runBox, st.error);
    show(st);
  }

  // Go on: what is left and its estimate first (free), then a cap and Approve.
  async function goOn(id, box) {
    const v = await post(`/api/research/${id}/continue`, {});
    box.replaceChildren();
    if (v.error) return err(box, v.error);
    box.append(el('p', {class: 'rnote', text: `Next: ${v.what}` + (v.step === 'join' ? '. ' : `, ${v.chats}. `) +
                                              `${calls(v.estimate)}, ${money(v.estimate)}. ${v.cap_note}`}));
    const jl = joinLine(v.join, v.join_note);
    if (jl) box.append(el('p', {class: 'rnote'}, jl));
    if (v.picked && v.picked.length) {
      box.append(el('ul', {}, v.picked.map((p) => el('li', {text: `${p.title || p.session_id}: ${p.why || ''}`}))));
    }
    const hk2 = window.harvestSkills && window.harvestSkills.estimateLine(v);   // order 037
    if (hk2) box.append(el('p', {class: 'rnote', text: hk2}));
    box.append(...capBox('rcap2'));
    const ok = el('button', {type: 'button', text: 'Approve and go on'});
    const no = el('button', {type: 'button', class: 'quiet', text: 'Cancel'});
    box.append(ok, ' ', no);
    no.addEventListener('click', async () => { await post(`/api/research/${id}/continue`, {token: v.token, approve: false}); refresh(id); });
    ok.addEventListener('click', async () => {
      ok.disabled = true;
      const st = await post(`/api/research/${id}/continue`, {token: v.token, approve: true, cap_usd: $('rcap2').value});
      ok.disabled = false;
      if (st.error) return err(box, st.error);
      show(st);
    });
  }

  function writeBox(id) {
    const box = el('div', {class: 'ticks'}, el('h3', {text: 'Write the list out'}));
    [['fmt_docx', 'Word'], ['fmt_pdf', 'PDF'], ['fmt_md', 'Markdown'],
     ['dest_downloads', 'Downloads'], ['dest_folder', 'A folder I choose (on the Mac running the page)']]
      .forEach(([v, t]) => box.append(el('label', {}, el('input', {type: 'checkbox', value: v}), ' ', t)));
    const btn = el('button', {type: 'button', text: 'Write'});
    btn.addEventListener('click', async () => {
      box.querySelectorAll('.err, .rnote').forEach((n) => n.remove());
      const ticked = [...box.querySelectorAll('input:checked')].map((i) => i.value);
      const r = await post(`/api/research/${id}/write`, {ticked});
      if (r.error) return err(box, r.error);
      if (r.write_error) err(box, r.write_error);
      (r.written || []).forEach((p) => box.append(el('p', {class: 'rnote', text: `Written: ${p}`})));
    });
    box.append(el('div', {}, btn));
    return box;
  }

  async function loadRuns() {
    const v = await get('/api/research/runs');
    list.replaceChildren();
    if (!v.runs || !v.runs.length) return list.append(el('p', {class: 'rnote', text: 'None yet.'}));
    list.append(el('ul', {}, v.runs.map((r) => {
      const a = el('button', {type: 'button', class: 'quiet', text: `${r.question} (${r.label.toLowerCase()}): ` +
        `${r.status}, ${r.items} found, ${r.spent_usd} spent`});
      a.addEventListener('click', () => refresh((current = r.run_id)));
      return el('li', {}, a);
    })));
  }
})();
