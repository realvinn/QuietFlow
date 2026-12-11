/* QuietFlow pill — renders engine state.
 *
 * Input is one JSON object per line on the Rust side's stdin, republished here as
 * a `qf://state` Tauri event:
 *
 *   {"state":"recording","label":"Listening","level":0.42}
 *   {"state":"processing","label":"Transcribing"}
 *   {"state":"done","label":"Inserted","detail":"1.1s","ok":true}
 *   {"state":"hidden"}
 *
 * Only `state` is required. Unknown fields are ignored and unknown states fall
 * back to idle, so the engine and the shell can be upgraded independently.
 */

const el = {
  pill: document.getElementById('pill'),
  dot: document.getElementById('dot'),
  label: document.getElementById('label'),
  detail: document.getElementById('detail'),
  meter: document.getElementById('meter'),
};
const bars = Array.from(el.meter.querySelectorAll('i'));

const STATES = new Set(['idle', 'recording', 'processing', 'done', 'error', 'hidden']);
const DEFAULT_LABEL = {
  idle: 'Ready',
  recording: 'Listening',
  processing: 'Working',
  done: 'Inserted',
  error: 'Failed',
};

// Where the pill sits. The engine can change it at runtime by sending
// {"state":"...","position":"top-right"}; it mirrors the overlay_position config.
let POSITION = 'bottom-center';

let timerId = null;
let hideId = null;
let startedAt = 0;

function clearTimers() {
  if (timerId) { clearInterval(timerId); timerId = null; }
  if (hideId) { clearTimeout(hideId); hideId = null; }
}

/** Grow the OS window to whatever the pill actually measures.
 *
 * The window is frameless and transparent, so its size is the pill's hit area and
 * clip rect. A fixed width would cut off the long strings — which are the error
 * messages, the ones that most need reading. Measured after a frame so layout has
 * settled, and only sent when it actually changed.
 */
let lastSize = '';
function fitWindow() {
  requestAnimationFrame(() => {
    const r = el.pill.getBoundingClientRect();
    // scrollWidth reports the natural content width even when the element is
    // wider than the viewport, which it is for one frame before the window grows.
    const natural = Math.max(r.width, el.pill.scrollWidth);
    // +16 so the drop shadow is not clipped by the window edge.
    const w = Math.ceil(natural) + 16;
    const h = Math.ceil(Math.max(r.height, el.pill.scrollHeight)) + 16;
    const key = `${w}x${h}`;
    if (key === lastSize) return;
    lastSize = key;
    invoke('resize_pill', { width: w, height: h, position: POSITION });
  });
}

function show() {
  el.pill.classList.add('visible');
  fitWindow();
  invoke('show_pill');
}

function hide() {
  clearTimers();
  el.pill.classList.remove('visible');
  // Wait for the fade-out before actually hiding the OS window, or the
  // transition is never seen.
  setTimeout(() => invoke('hide_pill'), 200);
}

/** Live microphone level, 0..1, mapped onto the five bars. */
function setLevel(level) {
  if (typeof level !== 'number' || Number.isNaN(level)) {
    el.meter.classList.remove('live');
    return;
  }
  el.meter.classList.add('live');   // stops the idle keyframes
  const v = Math.max(0, Math.min(1, level));
  bars.forEach((bar, i) => {
    // Centre bars react more than the outer ones, which reads as a voice rather
    // than a flat level bar.
    const weight = 1 - Math.abs(i - (bars.length - 1) / 2) / bars.length;
    const scale = 0.28 + v * weight * 1.1;
    bar.style.transform = `scaleY(${Math.min(1, scale).toFixed(3)})`;
  });
}

function render(msg) {
  if (msg.position) POSITION = String(msg.position);
  const state = STATES.has(msg.state) ? msg.state : 'idle';

  if (state === 'hidden') { hide(); return; }

  clearTimers();
  el.pill.dataset.state = state;
  el.label.textContent = msg.label || DEFAULT_LABEL[state] || '';
  el.detail.textContent = msg.detail || '';
  el.meter.hidden = state !== 'recording';

  if (state === 'recording') {
    if (!msg.label) el.label.textContent = DEFAULT_LABEL.recording;
    startedAt = Date.now() - (msg.seconds ? msg.seconds * 1000 : 0);
    el.detail.textContent = formatElapsed(0);
    timerId = setInterval(() => {
      el.detail.textContent = formatElapsed(Date.now() - startedAt);
      fitWindow();   // "9.9s" -> "10.0s" is a width change
    }, 100);
    setLevel(msg.level);
  } else {
    el.meter.classList.remove('live');
  }

  if (state === 'done' || state === 'error') {
    // Auto-dismiss: the pill is a status glance, not something to close.
    hideId = setTimeout(hide, state === 'error' ? 4000 : 1600);
  }

  show();
}

function formatElapsed(ms) {
  const s = Math.max(0, ms / 1000);
  return s < 60 ? `${s.toFixed(1)}s`
                : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
}

/* ------------------------------------------------------------ Tauri glue -- */

function invoke(cmd, args = {}) {
  const t = window.__TAURI__;
  if (!t || !t.core) return Promise.resolve();      // running in a plain browser
  return t.core.invoke(cmd, args).catch(() => {});
}

function connect() {
  const t = window.__TAURI__;
  if (!t || !t.event) {
    // No Tauri: run the demo so the design can be previewed in a browser.
    demo();
    return;
  }
  t.event.listen('qf://state', (e) => {
    // A level-only update during recording should not restart the timer.
    const p = e.payload || {};
    if (p.state === 'recording' && el.pill.dataset.state === 'recording' && p.levelOnly) {
      setLevel(p.level);
      return;
    }
    render(p);
  });
  render({ state: 'idle' });
  hide();
}

/** Cycles the real states, so `npm run dev` (or opening index.html) shows the design. */
function demo() {
  const script = [
    [0,    { state: 'recording', label: 'Listening' }],
    [2600, { state: 'processing', label: 'Transcribing' }],
    [3600, { state: 'processing', label: 'Formatting' }],
    [4700, { state: 'done', label: 'Inserted', detail: '1.1s', ok: true }],
    [7000, { state: 'recording', label: 'Listening' }],
    [9000, { state: 'error', label: 'Inserted raw', detail: 'formatting unavailable' }],
    [13500, { state: 'hidden' }],
  ];
  script.forEach(([at, msg]) => setTimeout(() => render(msg), at));
  // Fake mic levels while "recording".
  setInterval(() => {
    if (el.pill.dataset.state === 'recording') {
      setLevel(0.25 + Math.random() * 0.6);
    }
  }, 90);
  setTimeout(demo, 15000);
}

connect();
