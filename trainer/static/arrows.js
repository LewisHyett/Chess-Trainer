// Board helpers shared by pages: move arrows, eval bar, last-move highlight.
// Arrows: Pages provide: a global `board`, a
// global `arrows` list [{from, to, kind:'best'|'played'}], and an <svg id="arrows">
// with <g id="arrow-lines"> and markers #head-best / #head-played.
function drawArrows() {
  const g = $('arrow-lines'), inner = document.querySelector('#board .board-b72b1');
  g.innerHTML = '';
  if (!inner || !arrows.length) return;
  const wrap = $('arrows').getBoundingClientRect(), r = inner.getBoundingClientRect();
  const sq = inner.clientWidth / 8, white = board.orientation() === 'white';  // clientWidth skips the 2px border
  const ox = r.left - wrap.left + inner.clientLeft, oy = r.top - wrap.top + inner.clientTop;
  const centre = s => {
    const f = s.charCodeAt(0) - 97, k = +s[1] - 1;
    return [ox + ((white ? f : 7 - f) + 0.5) * sq, oy + ((white ? 7 - k : k) + 0.5) * sq];
  };
  for (const a of arrows) {
    const [x1, y1] = centre(a.from), [x2, y2] = centre(a.to);
    const len = Math.hypot(x2 - x1, y2 - y1), cut = sq * 0.3;  // stop short so the head sits on the square
    const ex = x2 - (x2 - x1) / len * cut, ey = y2 - (y2 - y1) / len * cut;
    g.insertAdjacentHTML('beforeend',
      `<line x1="${x1}" y1="${y1}" x2="${ex}" y2="${ey}" stroke="${{ best: '#2e9b3a', played: '#d23c3c', alt: '#257de0' }[a.kind]}"
        stroke-width="${sq * (a.kind === 'alt' ? 0.12 : 0.18)}" stroke-linecap="round" opacity="${a.kind === 'alt' ? 0.6 : 0.8}" marker-end="url(#head-${a.kind})"/>`);
  }
}

const evalText = cp => (cp >= 0 ? "+" : "") + (cp / 100).toFixed(1);
const squash = cp => 2 / (1 + Math.exp(-cp / 300)) - 1;  // -1..1, flattens big advantages
function setEvalBar(cp) {
  // White's share grows from White's side of the board (bottom, or top when you're Black)
  const whiteBottom = board.orientation() === 'white', w = $('evalwhite').style, t = $('evaltext').style;
  w.height = `${50 + 50 * squash(cp)}%`;
  w.top = whiteBottom ? 'auto' : '0'; w.bottom = whiteBottom ? '0' : 'auto';
  $('evaltext').textContent = Math.abs(cp) >= 1000 ? (cp > 0 ? '+10' : '−10') : evalText(cp);
  // label sits at the leading side's end, in a colour that reads on that side
  const atWhite = cp >= 0, atBottom = atWhite === whiteBottom;
  t.top = atBottom ? 'auto' : '4px'; t.bottom = atBottom ? '4px' : 'auto';
  t.color = atWhite ? '#222' : '#eee';
  if ($('evalbar')) $('evalbar').title = `Engine evaluation: ${evalText(cp)} (${cp >= 0 ? 'White' : 'Black'} better). +1.0 ≈ one pawn.`;
}

let lastHL = [];
function highlightLast(from, to) {
  lastHL = [from, to];
  document.querySelectorAll('#board .sq-last').forEach(e => e.classList.remove('sq-last'));
  for (const sq of [from, to]) if (sq) document.querySelector(`#board .square-${sq}`)?.classList.add('sq-last');
}
// Note: board.resize() rebuilds the squares, so pages call highlightLast(...lastHL) after it.
