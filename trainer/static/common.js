// Shows background sync/analysis progress in the top menu on every page.
(function () {
  const nav = document.querySelector('nav');
  if (!nav) return;
  const pill = document.createElement('span');
  pill.id = 'jobpill';
  nav.appendChild(pill);
  let wasRunning = false;
  async function poll() {
    try {
      const j = await fetch('/api/job').then(r => r.json());
      const last = (j.log.at(-1) || '').trim();
      if (j.running) {
        pill.innerHTML = '<span class="spin"></span>' + last.replace(/[<>&]/g, '').slice(0, 60);
        pill.title = 'Fetching and analysing games in the background. Pages fill in as it goes.';
      } else {
        pill.textContent = wasRunning ? '✓ Games up to date' : '';
      }
      wasRunning = j.running;
      setTimeout(poll, j.running ? 2000 : 15000);
    } catch { setTimeout(poll, 15000); }
  }
  poll();
})();
