(() => {
  'use strict';
  const script = document.currentScript;
  const canvas = document.getElementById(script.dataset.canvas || 'groovy-santa');
  if (!canvas) throw new Error('Groovy Santa: manca il canvas di destinazione.');
  const ctx = canvas.getContext('2d', { alpha: false });
  const baseURL = new URL('.', script.src);
  const timeline = __TIMELINE__;
  const assetNames = __ASSET_NAMES__;
  const images = {};
  const duration = 15.6;
  const media = matchMedia('(prefers-reduced-motion: reduce)');
  const statusElement = document.getElementById('groovy-santa-status');
  let time = 0;
  let playing = false;
  let loaded = false;
  let last = 0;
  let animationID = 0;
  let currentFrame = -1;
  let width = 1280;
  let height = 720;
  let activeSegment = null;
  let previousPhase = '';
  let visibilityPaused = false;
  // Testo del pannello crema impostato dall'applicazione (null = testo originale).
  let customLines = null;

  function emit(name, detail) {
    canvas.dispatchEvent(new CustomEvent(`groovysanta:${name}`, { detail, bubbles: true }));
  }
  function originalState(seconds) {
    return timeline[Math.min(timeline.length - 1, Math.max(0, Math.round(seconds * 30)))];
  }
  function stateFor(seconds) {
    if (!media.matches) return originalState(seconds);
    const still = seconds < 1 ? 1 : seconds < 2.6 ? 1.65 : seconds < 4.7 ? 3.1 :
      seconds < 7.8 ? 6.7 : seconds < 10 ? 9.4 : seconds < 12.6 ? 11.4 :
      seconds < 14.2 ? 13.3 : duration;
    return { ...originalState(still), hoY: [0, 0, 0] };
  }
  function image(name, x, y, w, h, opacity = 1) {
    if (opacity <= 0) return;
    ctx.globalAlpha = opacity;
    ctx.drawImage(images[name], x, y, w, h);
    ctx.globalAlpha = 1;
  }
  function caption(lines, extra, offset, opacity) {
    ctx.save();
    ctx.globalAlpha = opacity;
    ctx.fillStyle = '#faecd6';
    ctx.beginPath();
    // These are the approved instruction panels inside the artwork, not a player frame.
    if (ctx.roundRect) ctx.roundRect(638 + offset, 557 + extra, 594, 124, 12);
    else ctx.rect(638 + offset, 557 + extra, 594, 124);
    ctx.fill();
    ctx.fillStyle = '#302221';
    ctx.font = '34px Arial, sans-serif';
    // Rimpicciolisce il testo solo se una riga non sta nel pannello.
    const widest = Math.max(...lines.map(line => ctx.measureText(line).width));
    if (widest > 538) ctx.font = `${Math.floor(34 * 538 / widest)}px Arial, sans-serif`;
    ctx.textBaseline = 'top';
    lines.forEach((line, i) => ctx.fillText(line, 666 + offset,
      (lines.length === 1 ? 596 : 581) + extra + i * 45));
    ctx.restore();
  }
  function paint(force = false) {
    if (!loaded) return;
    const frame = Math.round(time * 30);
    if (!force && currentFrame === frame) return;
    currentFrame = frame;
    const aspect = width / height;
    const worldHeight = Math.max(720, 1280 / aspect);
    const worldWidth = worldHeight * aspect;
    const extra = worldHeight - 720;
    const offset = (worldWidth - 1280) / 2;
    const s = stateFor(time);
    ctx.setTransform(canvas.width / worldWidth, 0, 0, canvas.height / worldHeight, 0, 0);
    ctx.fillStyle = s.bg;
    ctx.fillRect(0, 0, worldWidth, worldHeight);
    if (s.ho) {
      const art = images['ho-ho-ho'];
      const cover = Math.max(worldWidth / art.width, worldHeight / art.height);
      const startX = (worldWidth - art.width * cover) / 2;
      const startY = (worldHeight - art.height * cover) / 2;
      ctx.globalAlpha = s.ho;
      for (let k = 0; k < 3; k++) {
        const x1 = Math.round(k * art.width / 3);
        const x2 = Math.round((k + 1) * art.width / 3);
        ctx.drawImage(art, x1, 0, x2 - x1, art.height,
          startX + x1 * cover, startY + s.hoY[k] * cover,
          (x2 - x1) * cover, art.height * cover);
      }
      ctx.globalAlpha = 1;
    }
    if (s.cta) {
      image('scegli-un-pacco', offset, -10 + extra * .45, 1280, 720, s.cta);
      caption(customLines || ['Appoggia il telefono', 'su uno dei pacchi.'], extra, offset, s.cta);
    }
    if (s.endAlpha) {
      image(s.endType, offset, extra * .45, 1280, 720, s.endAlpha);
      caption(customLines || s.lines, extra, offset, s.endAlpha);
    }
    // Uniform scale. Extend the colored scene vertically for 4:3 iPads and keep Santa on the bottom edge.
    image(s.asset, offset + s.x - s.size / 2, extra + s.y - s.size, s.size, s.size);
    const actual = originalState(time);
    if (actual.label !== previousPhase) {
      previousPhase = actual.label;
      if (statusElement) statusElement.textContent = actual.label === 'Attesa dell’interazione'
        ? 'Appoggia il telefono su uno dei pacchi.' : actual.label;
      emit('phase', { phase: actual.label, time });
    }
  }
  function resize() {
    const rect = canvas.getBoundingClientRect();
    width = Math.max(1, rect.width);
    height = Math.max(1, rect.height);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    paint(true);
  }
  function stopFrames() {
    playing = false;
    last = 0;
    cancelAnimationFrame(animationID);
  }
  function interrupt() {
    stopFrames();
    if (activeSegment) {
      const previous = activeSegment;
      activeSegment = null;
      previous.resolve({ name: previous.name, status: 'interrupted', time });
    }
  }
  function tick(now) {
    if (!playing || !activeSegment) return;
    if (last) time = Math.min(activeSegment.end, time + Math.min(now - last, 100) / 1000);
    last = now;
    // Fine segmento: si va subito al fotogramma di fermo, senza disegnare quello di "end"
    // (che è già la scena successiva e causerebbe un flash). paint() arrotonda a 30 fps,
    // quindi già da mezzo fotogramma prima di "end" si vedrebbe la scena successiva.
    if (time >= activeSegment.end - 1 / 60) {
      const completed = activeSegment;
      activeSegment = null;
      stopFrames();
      time = completed.hold;
      paint(true);
      const result = { name: completed.name, status: 'completed', time };
      emit('complete', result);
      completed.resolve(result);
      return;
    }
    paint();
    animationID = requestAnimationFrame(tick);
  }
  async function segment(name, start, end, hold = end) {
    // Interrupt immediately, even when called before image loading has finished.
    const id = ++requestID;
    interrupt();
    customLines = null;
    await ready;
    if (id !== requestID) return { name, status: 'interrupted', time };
    visibilityPaused = false;
    time = start;
    paint(true);
    return new Promise(resolve => {
      activeSegment = { name, end, hold, resolve };
      if (document.hidden) { visibilityPaused = true; return; }
      playing = true;
      last = 0;
      animationID = requestAnimationFrame(tick);
    });
  }
  let requestID = 0;
  const ready = Promise.all(assetNames.map(name => new Promise((resolve, reject) => {
    const asset = new Image();
    asset.onload = () => { images[name] = asset; resolve(); };
    asset.onerror = () => reject(new Error(`Groovy Santa: impossibile caricare ${name}.png`));
    asset.src = new URL(`assets/${name}.png`, baseURL).href;
  }))).then(() => {
    loaded = true;
    resize();
    emit('ready', { duration, width, height });
  });

  const api = {
    ready,
    playDemo: () => segment('demo', 0, duration),
    // Fermo a 7.79 e non 7.8: con "Riduci movimento" 7.8 mostrerebbe già "Hai vinto!".
    playIntro: () => segment('intro', 0, 7.8, 7.79),
    // Parte da 7.84 e non 7.8: il fotogramma di 7.8 è ancora "Scegli un pacco" (flash rosa dallo standby).
    showGift: () => segment('gift', 7.84, 10, 9.5),
    invite: () => segment('invite', 10, 12.6, 12.56),
    goodbye: () => segment('goodbye', 12.6, duration),
    // Saluto diviso in due: "Alla prossima" resta fermo finché l'applicazione chiama exit().
    // Fermo a 14.15 e non 14.2: con "Riduci movimento" 14.2 mostrerebbe già lo standby.
    farewell: () => segment('farewell', 12.6, 14.2, 14.15),
    exit: () => segment('exit', 14.2, duration),
    pause() { visibilityPaused = false; stopFrames(); },
    resume() {
      if (!activeSegment || playing) return;
      visibilityPaused = false;
      if (document.hidden) { visibilityPaused = true; return; }
      playing = true;
      last = 0;
      animationID = requestAnimationFrame(tick);
    },
    // Sostituisce le righe del pannello crema (max 2); null ripristina il testo originale.
    // Da chiamare dopo il comando di riproduzione, che azzera il testo personalizzato.
    setCaption(lines) {
      customLines = Array.isArray(lines) ? lines.filter(Boolean).map(String).slice(0, 2) : null;
      if (customLines && !customLines.length) customLines = null;
      paint(true);
    },
    reset() {
      requestID++;
      visibilityPaused = false;
      customLines = null;
      interrupt();
      time = 0;
      paint(true);
    },
    seek(seconds) {
      if (!Number.isFinite(seconds)) throw new TypeError('Il tempo deve essere un numero di secondi.');
      requestID++;
      visibilityPaused = false;
      interrupt();
      time = Math.max(0, Math.min(duration, seconds));
      paint(true);
    },
    getState() {
      return { time, phase: originalState(time).label, playing, loaded,
        width, height, landscape: width >= height };
    },
    async enterFullscreen() {
      // Call from an application button or other user gesture when supported by the host browser.
      if (document.fullscreenElement) return true;
      if (!canvas.requestFullscreen) return false;
      try { await canvas.requestFullscreen(); return true; } catch { return false; }
    }
  };
  window.GroovySanta = Object.freeze(api);
  window.addEventListener('resize', resize, { passive: true });
  if (window.visualViewport) window.visualViewport.addEventListener('resize', resize, { passive: true });
  media.addEventListener('change', () => paint(true));
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && playing) { stopFrames(); visibilityPaused = true; }
    else if (!document.hidden && visibilityPaused && activeSegment) api.resume();
  });
  resize();
  const autoplay = new URL(location.href).searchParams.get('autoplay') || script.dataset.autoplay || 'none';
  ready.then(() => {
    if (requestID !== 0) return;
    if (autoplay === 'demo') api.playDemo();
    else if (autoplay === 'intro') api.playIntro();
  }).catch(error => {
    // Stay on the dark scene; communicate failures to the embedding application without adding UI.
    emit('error', { message: error.message });
    if (statusElement) statusElement.textContent = 'Animazione non disponibile.';
  });
})();
