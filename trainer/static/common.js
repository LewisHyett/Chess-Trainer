// Shared by every page: settings store, theme + sound toggles, shortcuts panel,
// Stockfish warning, and background sync progress in the top menu.

// Settings and Opening reps progress live in the database (/api/kv), so the browser and
// the Windows app share them. store.get works once store.ready has resolved.
window.store = {
  data: {},
  get(k) { return this.data[k] ?? null; },
  set(k, v) {
    this.data[k] = String(v);
    fetch('/api/kv', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: k, value: String(v) }) }).catch(() => {});
  },
};
store.ready = fetch('/api/kv').then(r => r.ok ? r.json() : {}).then(d => {
  store.data = d;
  try {  // progress saved in this browser before it moved to the database
    for (const k of Object.keys(localStorage))
      if (/^(reps|ui):/.test(k) && !(k in d)) store.set(k, localStorage.getItem(k));
  } catch {}
}).catch(() => {});

// Short synthesised sounds (no audio files): move, right, wrong.
window.sfx = kind => {
  if (store.get('ui:mute') === '1') return;
  try {
    const ac = sfx.ac || (sfx.ac = new AudioContext());
    const notes = { move: [[440, 0]], right: [[660, 0], [880, 0.09]], wrong: [[220, 0], [180, 0.12]] }[kind] || [];
    for (const [f, t] of notes) {
      const o = ac.createOscillator(), g = ac.createGain(), at = ac.currentTime + t;
      o.frequency.value = f; o.type = kind === 'move' ? 'triangle' : 'sine';
      g.gain.setValueAtTime(0.12, at); g.gain.exponentialRampToValueAtTime(0.001, at + 0.15);
      o.connect(g).connect(ac.destination); o.start(at); o.stop(at + 0.16);
    }
  } catch {}
};

(function () {
  const nav = document.querySelector('nav');
  if (!nav) return;
  const pill = document.createElement('span');
  pill.id = 'jobpill';
  nav.appendChild(pill);

  // whose games these are: each user has their own separate data (add/remove on the Home page)
  const usersel = document.createElement('select');
  usersel.id = 'usersel'; usersel.hidden = true; usersel.title = 'Whose games you are looking at';
  nav.insertBefore(usersel, pill);
  fetch('/api/profiles').then(r => r.ok ? r.json() : null).then(d => {
    if (!d) return;
    usersel.innerHTML = d.profiles.map(p => `<option value="${p.id}">👤 ${p.name.replace(/[<>&"]/g, '')}</option>`).join('') +
      '<option value="+">＋ Add or remove users…</option>';
    usersel.value = d.active;
    usersel.hidden = false;
  }).catch(() => {});
  usersel.onchange = async () => {
    if (usersel.value === '+') { location.href = '/today#users'; return; }
    const res = await fetch('/api/profiles/switch', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: usersel.value }) });
    if (res.ok) location.href = '/today';
    else { alert((await res.json().catch(() => ({}))).detail || 'Could not switch user'); location.reload(); }
  };

  // theme (auto follows Windows), sound, shortcuts
  const tools = document.createElement('span');
  tools.id = 'navtools';
  tools.innerHTML = '<button id="themebtn"></button><button id="mutebtn"></button>' +
    '<button id="keysbtn" title="Keyboard shortcuts (?)">?</button>';
  nav.appendChild(tools);
  const THEMES = { auto: ['◐', 'Theme: follows Windows'], light: ['☀', 'Theme: light'], dark: ['☾', 'Theme: dark'] };
  const applyTheme = () => {
    const t = store.get('ui:theme') || 'auto';
    if (t === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
    themebtn.textContent = THEMES[t][0]; themebtn.title = THEMES[t][1] + ' (click to change)';
  };
  const applyMute = () => {
    const m = store.get('ui:mute') === '1';
    mutebtn.textContent = m ? '🔇' : '🔊'; mutebtn.title = m ? 'Sound off' : 'Sound on';
  };
  themebtn.onclick = () => {
    const order = ['auto', 'light', 'dark'];
    store.set('ui:theme', order[(order.indexOf(store.get('ui:theme') || 'auto') + 1) % 3]); applyTheme();
  };
  mutebtn.onclick = () => { store.set('ui:mute', store.get('ui:mute') === '1' ? '0' : '1'); applyMute(); };
  applyTheme(); applyMute();
  store.ready.then(() => { applyTheme(); applyMute(); });

  const KEYS = {
    '/': [['← / →', 'Step back / forward through the moves'], ['H', 'Hint'], ['Enter or Space', 'Next position']],
    '/reps': [['← / →', 'Step back / forward'], ['H', 'Hint'], ['Enter', 'Next rep']],
    '/review': [['← / →', 'Previous / next move'], ['M', 'Next mistake']],
    '/weak': [['Esc', 'Close the side panel']],
    '/tree': [['←', 'Back one move'], ['Enter', 'Follow the selected move']],
  }[location.pathname] || [];
  const panel = document.createElement('div');
  panel.id = 'keys'; panel.hidden = true;
  panel.innerHTML = '<div class="panel"><b>Keyboard shortcuts</b><table>' +
    [...KEYS, ['?', 'Show or hide this list']].map(([k, d]) => `<tr><td><kbd>${k}</kbd></td><td>${d}</td></tr>`).join('') +
    '</table><button>Close</button></div>';
  document.body.appendChild(panel);
  const toggleKeys = () => { panel.hidden = !panel.hidden; };
  keysbtn.onclick = toggleKeys;
  panel.onclick = e => { if (e.target === panel || e.target.tagName === 'BUTTON') toggleKeys(); };
  document.addEventListener('keydown', e => {
    if (e.target.tagName === 'INPUT') return;
    if (e.key === '?') toggleKeys();
    if (e.key === 'Escape' && !panel.hidden) toggleKeys();
  });

  const banner = document.createElement('div');
  banner.id = 'sfbanner'; banner.hidden = true;
  banner.innerHTML = '⚠ Stockfish (the chess engine) isn\'t installed, so games can\'t be analysed. ' +
    'Install it by running <code>winget install Stockfish.Stockfish</code> in a terminal, then restart the trainer.';
  nav.after(banner);

  let wasRunning = false;
  async function poll() {
    try {
      const j = await fetch('/api/job').then(r => r.json());
      banner.hidden = j.stockfish !== false;
      keysbtn.title = `Keyboard shortcuts (?) · version ${j.version || 'from source'}`;
      const last = (j.log.at(-1) || '').trim();
      if (j.running) {
        pill.innerHTML = '<span class="spin"></span>' + last.replace(/[<>&]/g, '').slice(0, 60);
        pill.title = 'Fetching and analysing games in the background. Pages fill in as it goes.';
      } else {
        pill.textContent = wasRunning ? '✓ Games up to date' : (j.update || '');
        if (j.update_ready && !wasRunning) {
          pill.innerHTML = '<button id="updatebtn" class="primary" style="padding:3px 10px;font-size:13px">⟳ Update now</button>';
          pill.title = (j.update || '') + ' Click to restart into it.';
          updatebtn.onclick = () => { pill.textContent = 'Restarting…'; fetch('/api/update', { method: 'POST' }); };
        }
      }
      wasRunning = j.running;
      setTimeout(poll, j.running ? 2000 : 15000);
    } catch { setTimeout(poll, 15000); }
  }
  poll();
})();
