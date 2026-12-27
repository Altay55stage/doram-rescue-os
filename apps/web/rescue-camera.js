'use strict';

function installCameraLab({details, dialog, start, stop, video, status, metrics}, browser) {
  const media = browser.navigator.mediaDevices;
  const supported = typeof media?.getUserMedia === 'function';
  let session = null;
  let requesting = false;

  function buttons() {
    start.disabled = !supported || requesting || session !== null;
    stop.disabled = session === null;
  }

  function close(message = 'Caméra inactive.') {
    if (!session) return;
    const current = session;
    session = null;
    if (current.callback !== undefined) video.cancelVideoFrameCallback(current.callback);
    if (current.loaded) video.removeEventListener('loadeddata', current.loaded);
    for (const track of current.stream?.getTracks() ?? []) track.stop();
    video.srcObject = null;
    video.hidden = true;
    metrics.hidden = true;
    metrics.textContent = '';
    status.textContent = message;
    buttons();
  }

  function showMetrics(current, now, frameCount) {
    if (current.firstFrameAt === undefined) {
      current.firstFrameAt = now;
      current.firstFrameCount = frameCount;
      current.description = [
        new Date().toISOString(),
        `${video.videoWidth} × ${video.videoHeight}`,
        `Première image : ${Math.round(now - current.requestedAt)} ms depuis l’activation`,
      ].join(' · ');
      status.textContent = 'Aperçu local actif.';
      metrics.textContent = current.description;
      metrics.hidden = false;
    }
    const elapsed = now - current.firstFrameAt;
    if (elapsed < 1000 || !Number.isFinite(frameCount)) return false;
    const fps = (frameCount - current.firstFrameCount) * 1000 / elapsed;
    metrics.textContent = `${current.description} · Cadence affichée : ${fps.toFixed(1)} im/s`;
    return true;
  }

  function monitor(current) {
    if (typeof video.requestVideoFrameCallback !== 'function') {
      current.loaded = () => {
        if (session === current) showMetrics(current, browser.performance.now());
      };
      video.addEventListener('loadeddata', current.loaded, {once: true});
      return;
    }
    function onFrame(now, frame) {
      current.callback = undefined;
      if (session !== current) return;
      if (!showMetrics(current, now, frame.presentedFrames)) {
        current.callback = video.requestVideoFrameCallback(onFrame);
      }
    }
    current.callback = video.requestVideoFrameCallback(onFrame);
  }

  async function activate() {
    if (!supported || requesting || session || !dialog.open || !details.open || browser.document.hidden) return;
    const current = {requestedAt: browser.performance.now()};
    session = current;
    requesting = true;
    buttons();
    status.textContent = 'Autorisation et ouverture de la caméra…';
    try {
      const stream = await media.getUserMedia({
        audio: false,
        video: {facingMode: {ideal: 'user'}, width: {ideal: 640}, height: {ideal: 480}},
      });
      if (session !== current || !dialog.open || !details.open || browser.document.hidden) {
        for (const track of stream.getTracks()) track.stop();
        if (session === current) close();
        return;
      }
      current.stream = stream;
      for (const track of stream.getVideoTracks()) {
        track.addEventListener('ended', () => {
          if (session === current) close('Caméra déconnectée ou accès interrompu.');
        }, {once: true});
      }
      video.hidden = false;
      monitor(current);
      video.srcObject = stream;
      await video.play();
    } catch (error) {
      if (session !== current) return;
      const messages = {
        NotAllowedError: 'Autorisation caméra refusée. Vérifiez le navigateur et macOS.',
        NotFoundError: 'Aucune caméra disponible.',
        NotReadableError: 'Caméra indisponible ou déjà utilisée.',
      };
      close(messages[error.name] ?? 'Impossible d’ouvrir l’aperçu caméra.');
    } finally {
      requesting = false;
      buttons();
    }
  }

  buttons();
  if (!supported) status.textContent = 'Caméra indisponible. Ouvrez DORaM sur localhost ou via HTTPS avec un navigateur compatible.';
  start.addEventListener('click', activate);
  stop.addEventListener('click', () => close());
  dialog.addEventListener('close', () => close());
  details.addEventListener('toggle', () => { if (!details.open) close(); });
  browser.document.addEventListener('visibilitychange', () => { if (browser.document.hidden) close(); });
  browser.addEventListener('pagehide', () => close());
}

if (typeof window !== 'undefined') {
  const select = id => window.document.getElementById(id);
  const details = select('camera-lab');
  if (details) installCameraLab({
    details,
    dialog: select('settings-dialog'),
    start: select('camera-start'),
    stop: select('camera-stop'),
    video: select('camera-preview'),
    status: select('camera-status'),
    metrics: select('camera-metrics'),
  }, window);
}

if (typeof module !== 'undefined') module.exports = {installCameraLab};
