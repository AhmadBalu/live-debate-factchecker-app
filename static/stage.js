/* The shared-screen set. Keep each prop mounted so room updates never reset a blink or a print. */
(() => {
  'use strict';
  const states = new WeakMap();
  let instance = 0;
  let soundContext;
  let audible = true;
  try { audible = localStorage.getItem('debate.sound') !== 'off'; } catch (_) {}
  const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

  function tone(frequency, delay, duration, shape = 'sine', volume = 0.035, end = frequency) {
    if (!audible || !soundContext || soundContext.state !== 'running') return;
    const start = soundContext.currentTime + delay;
    const osc = soundContext.createOscillator(), gain = soundContext.createGain();
    osc.type = shape;
    osc.frequency.setValueAtTime(frequency, start);
    osc.frequency.exponentialRampToValueAtTime(end, start + duration);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(volume, start + 0.006);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    osc.connect(gain).connect(soundContext.destination);
    osc.start(start); osc.stop(start + duration + 0.01);
    osc.onended = () => { osc.disconnect(); gain.disconnect(); };
  }

  function unlockAudio() {
    if (!audible) return;
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      if (Audio) soundContext ||= new Audio();
      if (soundContext?.state === 'suspended') soundContext.resume().catch(() => {});
    } catch (_) { /* Visual feedback is available when audio is unavailable. */ }
  }
  function sound(kind) {
    if (kind === 'turn') {
      tone(440, 0, 0.09); tone(659, 0.09, 0.13);
    } else if (kind === 'print') {
      for (let i = 0; i < 4; i++) tone(160, i * 0.09, 0.038, 'triangle', 0.024, 78);
      tone(614, 0.46, 0.075, 'sine', 0.025);
    } else {
      tone(540, 0, 0.045, 'triangle', 0.04, 230);
    }
  }
  document.addEventListener('pointerdown', unlockAudio, {capture: true});
  document.addEventListener('keydown', unlockAudio, {capture: true});
  document.addEventListener('click', event => {
    const button = event.target.closest('button, a.button, input[type=radio], select');
    if (!button || button.disabled || button.getAttribute('aria-disabled') === 'true') return;
    unlockAudio(); sound('click');
  });

  function television(p) {
    return `<svg class="tv-prop" viewBox="0 0 540 390" role="img" aria-label="The fact-checking TV host">
      <defs>
        <linearGradient id="${p}wood" x2="1" y2=".8" gradientUnits="objectBoundingBox">
          <stop stop-color="#ecac64"/><stop offset=".12" stop-color="#b16634"/><stop offset=".4" stop-color="#824321"/><stop offset=".72" stop-color="#ad693c"/><stop offset=".95" stop-color="#65351e"/>
        </linearGradient>
        <pattern id="${p}grain" width="140" height="24" patternUnits="userSpaceOnUse"><path d="M-15 3 Q35 8 77 3 T155 4 M-8 8 Q29 11 81 7 T153 8 M-8 15 Q39 12 73 16 T150 13 M0 20 Q34 23 90 20 T150 20" stroke="#4a281d" stroke-opacity=".34" stroke-width="1.4" fill="none"/></pattern>
        <linearGradient id="${p}chrome" x1="0" y1="0" x2=".45" y2="1"><stop stop-color="#604c36"/><stop offset=".12" stop-color="#fff7ce"/><stop offset=".24" stop-color="#8f7964"/><stop offset=".38" stop-color="#ede2bc"/><stop offset=".65" stop-color="#6b6157"/><stop offset=".85" stop-color="#f6d5a1"/><stop offset="1" stop-color="#4c392c"/></linearGradient>
        <radialGradient id="${p}glass" cx=".46" cy=".5" r=".72"><stop stop-color="var(--crt-center,#bbdfad)"/><stop offset=".66" stop-color="var(--crt-mid,#9fc5a0)"/><stop offset=".92" stop-color="var(--crt-edge,#558678)"/><stop offset="1" stop-color="#345857"/></radialGradient>
        <linearGradient id="${p}sheen" x1="0" y1="0" x2=".22" y2="1"><stop stop-color="#fffce4" stop-opacity=".55"/><stop offset=".6" stop-color="#fffce4" stop-opacity="0"/></linearGradient>
        <radialGradient id="${p}dial" cx=".32" cy=".25"><stop stop-color="#e2b580"/><stop offset=".68" stop-color="#89572c"/><stop offset="1" stop-color="#57331f"/></radialGradient>
        <pattern id="${p}scan" width="3" height="4" patternUnits="userSpaceOnUse"><path d="M0 1h3" stroke="#24483f" opacity=".11" stroke-width="1"/></pattern>
        <pattern id="${p}vents" width="5" height="6" patternUnits="userSpaceOnUse"><path d="M0 2h5" stroke="#291e18" stroke-width="2.4"/><path d="M0 4h5" stroke="#e1ab71" stroke-opacity=".7"/></pattern>
      </defs>
      <ellipse cx="276" cy="367" rx="190" ry="12" fill="#312317" opacity=".21"/>
      <g class="tv-body">
        <path fill="#443020" stroke="#251d17" stroke-width="2" d="m106 333-8 28q0 4 7 5l10-1 16-27zm305 1 14 28q6 4 14-1l-7-30z"/>
        <path d="M53 108q-1-24 31-27 159-10 354-4 27 1 44 19l10 15 3 192q0 22-26 33l-29 9-351-6q-33-3-36-25z" fill="#693b25" stroke="#51321f" stroke-width="3"/>
        <rect x="49" y="88" width="430" height="250" rx="26" fill="url(#${p}wood)" stroke="#6c3b21" stroke-width="4"/>
        <rect x="51" y="89" width="425" height="245" rx="25" fill="url(#${p}grain)" stroke="#ebba7d" stroke-width="2"/>
        <path d="M74 99q136-9 328-2" stroke="#ffe5af" stroke-width="2" opacity=".65" fill="none"/>
        <rect x="61" y="104" width="329" height="215" rx="33" fill="#482e22" stroke="#673a22" stroke-width="3"/>
        <rect x="65" y="106" width="319" height="207" rx="32" fill="#292f29" stroke="url(#${p}chrome)" stroke-width="8"/>
        <path d="M91 126q124-10 258 0 13 1 16 15 11 67 0 132-2 14-17 16-129 12-253 0-16-2-19-18-9-61 0-127 2-15 15-18z" fill="url(#${p}glass)" stroke="#36594e" stroke-width="4"/>
        <path d="M91 126q124-10 258 0 13 1 16 15 11 67 0 132-2 14-17 16-129 12-253 0-16-2-19-18-9-61 0-127 2-15 15-18z" fill="url(#${p}scan)"/>
        <g class="tv-gaze"><g class="tv-face" fill="#283c32" stroke="#283c32" stroke-linecap="round">
          <g class="tv-eyes" stroke="none"><ellipse cx="195" cy="210" rx="22" ry="31" fill="#fcf2ca" transform="rotate(-6 195 210)"/><ellipse cx="258" cy="208" rx="23" ry="32" fill="#fcf2ca" transform="rotate(6 258 208)"/><g class="tv-pupils"><ellipse cx="196" cy="218" rx="9.5" ry="14" fill="#293b31"/><ellipse cx="258" cy="216" rx="9.5" ry="14" fill="#293b31"/></g></g>
          <path class="tv-brow" d="M175 171q12-12 23-6 M249 165q13-7 26 4" fill="none" stroke-width="5.4"/>
          <path d="M216 244q9 7 19-2" fill="none" stroke-width="3.5"/>
        </g></g>
        <path d="M101 132q85-8 195-3-123 2-210 67 0-54 15-64z" fill="url(#${p}sheen)" opacity=".6"/>
        <rect x="399" y="107" width="64" height="55" rx="6" fill="url(#${p}vents)" stroke="#754b2f" stroke-width="2"/>
        <g class="tv-dial"><circle cx="431" cy="193" r="22" stroke="url(#${p}chrome)" stroke-width="4" fill="url(#${p}dial)"/><path d="m419 204 24-24" stroke="#4c301c" stroke-width="7" stroke-linecap="round"/><path d="m418 201 23-23" stroke="#eac493" stroke-width="3" stroke-linecap="round"/></g>
        <circle cx="431" cy="249" r="19" stroke="url(#${p}chrome)" stroke-width="4" fill="url(#${p}dial)"/><path d="m425 259 12-21" stroke="#e3bc8a" stroke-linecap="round" stroke-width="4"/>
        <rect x="397" y="283" width="69" height="26" rx="3" fill="#a57446" stroke="#45301f" stroke-width="2"/><rect x="403" y="289" width="57" height="11" rx="2" fill="#241e19"/>
        <path class="tv-slip" d="M406 294h50l7 22-4-2-4 2-4-2-4 2-4-2-4 2-4-2-4 2-4-2-4 2z" fill="#fff3ce"/>
        <circle cx="382" cy="326" r="2.8" fill="#ffc178"/>
      </g></svg>`;
  }

  // The raster cabinet shares the stage coordinate system with the drawn fallback.
  // Keep eyes, receipt and dial movable independently of the photograph.
  const cabinet = new Image();
  cabinet.src = '/static/art/tv.webp';
  function fitCabinet(el) {
    if (!cabinet.naturalWidth || el.dataset.cabinet) return;
    const svg = el.querySelector('.tv-prop');
    const body = svg.querySelector('.tv-body');
    const face = body.querySelector('.tv-gaze');
    const ns = 'http://www.w3.org/2000/svg';
    const image = document.createElementNS(ns, 'image');
    image.setAttribute('href', cabinet.src);
    image.setAttribute('x', '10'); image.setAttribute('y', '51');
    image.setAttribute('width', '520'); image.setAttribute('height', '325');
    const effects = document.createElementNS(ns, 'g');
    effects.innerHTML = '<path class="tv-glass-glow" d="M111 108q14-20 36-21 96-7 186 0 18 3 23 20 13 76 1 160-3 18-20 21-111 9-206 0-20-2-23-20-10-76 3-160z" fill="#6bfcf0"/><g class="tv-tuning-mark"><path d="m428 176 7-8" stroke="#544433" stroke-width="2.4" stroke-linecap="round"/></g><path class="tv-slip" d="M390 294h53l6 19-4-2-4 2-4-2-4 2-4-2-4 2-4-2-4 2-4-2-4 2-4-2z" fill="#fff2d6"/>';
    // The original printer opening sits at 73% of the cabinet image height.
    effects.querySelector('.tv-slip').setAttribute('transform', 'translate(0,-5)');
    body.replaceChildren(image, effects, face);
    el.dataset.cabinet = 'photo';
  }

  const microphones = ["ribbon", "bullet", "capsule", "disc"];

  function mount(el) {
    if (!el || states.has(el)) return;
    const prefix = 'st' + (++instance);
    el.classList.add('debate-set');
    el.innerHTML = `<div class="set-light"></div><div class="set-surface"></div>
      <div class="tv-pedestal"></div><div class="host-tv">${television(prefix)}</div>
      <div class="mic-row">${microphones.map((mic) => `<div class="mic-seat" data-empty="true">
        <div class="mic-indicator" aria-hidden="true"><i></i><i></i><i></i></div>
        <img class="mic-prop" src="/static/art/mic-${mic}.webp" width="130" height="136" alt="" draggable="false"><span class="mic-label">Open seat</span><span class="mic-tag"></span></div>`).join('')}</div>`;
    if (cabinet.complete) fitCabinet(el);
    else cabinet.addEventListener('load', () => fitCabinet(el), {once:true});
    states.set(el, {initialized:false, receipt:null, active:null, seats:[...el.querySelectorAll('.mic-seat')], printTimer:0});
  }
  function print(el, target) {
    if (!el?.isConnected || !el.getClientRects().length) return;
    const state = states.get(el);
    if (!state) return;
    clearTimeout(state.printTimer);
    el.classList.remove('printing');
    void el.offsetWidth;
    el.classList.add('printing');
    state.printTimer = setTimeout(() => el.classList.remove('printing'), 1400);
    sound('print');
    if (reduceMotion() || !target?.isConnected || !target.getClientRects().length) return;
    const a = el.querySelector('.tv-slip').getBoundingClientRect(), b = target.getBoundingClientRect();
    if (!a.width || b.top > innerHeight || b.bottom < 0) return;
    target.classList.remove('arriving');
    void target.offsetWidth;
    target.classList.add('arriving');
    const paper = document.createElement('div');
    paper.className = 'flying-receipt'; paper.setAttribute('aria-hidden','true');
    paper.style.left = (a.x+a.width/2)+'px'; paper.style.top = (a.y+a.height/2)+'px';
    document.body.append(paper);
    const dx = b.x + Math.min(b.width * .45,150) - a.x, dy = b.y+Math.min(b.height*.32,70)-a.y;
    if (!paper.animate) { paper.remove(); return; }
    const move = paper.animate([
      {transform:'translate(-50%,-50%) rotate(8deg) scale(.15)', opacity:0},
      {transform:'translate(-44%,-12%) rotate(17deg) scale(.42)', opacity:1, offset:.18},
      {transform:`translate(${dx*.5}px,${dy*.52-25}px) rotate(-7deg) scale(.9)`, opacity:1, offset:.59},
      {transform:`translate(${dx}px,${dy}px) rotate(0) scale(1.15)`, opacity:0}
    ],{duration:900, easing:'cubic-bezier(.24,.65,.4,1)',fill:'forwards'});
    move.onfinish = move.oncancel = () => paper.remove();
  }
  function update(el, data = {}) {
    if (!el) return; mount(el);
    const s = states.get(el), seats = data.seats || data.players || [];
    const current = data.currentId ?? data.activeId ?? null;
    const phase = data.phase || 'lobby';
    const theme = ['vhs','vhs-lounge','lounge'].includes(data.theme) ? 'lounge' : 'studio';
    el.dataset.setTheme = theme; el.dataset.setPhase = phase;
    const live = ['live','active','playing','debate'].includes(phase);
    const activeIndex = seats.findIndex(x => x && x.id === current);
    el.dataset.checking = String(!!data.checking);
    el.style.setProperty('--gaze-x', (activeIndex < 0 ? 0 : [-14,-5,7,15][activeIndex] || 0)+'px');
    el.style.setProperty('--gaze-y', (activeIndex < 0 ? 0 : 4)+'px');
    el.style.setProperty('--tv-lean', (activeIndex < 0 ? -1.4 : [-2.4,-1.4,1.3,2.3][activeIndex] || 0)+'deg');
    s.seats.forEach((node,i) => {
      const p = seats[i], active = !!p && p.id === current && live, absent = p?.connected === false;
      node.dataset.empty = String(!p); node.dataset.away = String(!!absent); node.dataset.active = String(active && !absent);
      node.dataset.speaking = String(active && !!data.speaking);
      const tag = absent ? 'Reconnecting' : active ? 'On air' : p?.team ? ('Team ' + String(p.team).replace(/^team\s*/i,'')) : '';
      const label = p?.name || 'Open seat';
      if(node.querySelector('.mic-label').textContent !== label) node.querySelector('.mic-label').textContent = label;
      if(node.querySelector('.mic-tag').textContent !== tag) node.querySelector('.mic-tag').textContent = tag;
    });
    const key = data.receiptKey ?? data.receipt?.id ?? null;
    if (s.initialized && key && key !== s.receipt) {
      print(el, el.closest('.game-shell')?.querySelector('.receipt-board') || document.querySelector('.receipt-board'));
    } else if (live && current && s.initialized && s.active !== current) sound('turn');
    s.active = current; s.receipt = key; s.initialized = true;
  }
  function toggleSound() {
    audible = !audible;
    try { localStorage.setItem('debate.sound',audible ? 'on':'off'); } catch (_) {}
    if (audible) { unlockAudio(); sound('click'); }
    return audible;
  }
  window.DebateStage = {mount, update, print, toggleSound, soundEnabled:() => audible};
  window.renderStage = update;
})();
