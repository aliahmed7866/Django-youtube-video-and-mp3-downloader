// Record only the selected clear, finite media element using the browser's
// normal capture permissions. A recording is publishable only after it ends.
const [video, limit] = arguments;
const mime = ['video/webm;codecs=vp8,opus', 'video/webm'].find(t => window.MediaRecorder?.isTypeSupported(t));
if (!mime || !video.captureStream || video.mediaKeys || window.__mediaHubEncrypted ||
    !Number.isFinite(video.duration) || video.duration <= 0 || video.duration > 300) return false;
const state = window.__mediaHubRecording = {ready: false, error: '', size: 0};
(async () => {
  let stream, recorder;
  const chunks = [];
  const fail = reason => {
    state.error = reason;
    if (recorder && recorder.state !== 'inactive') recorder.stop();
  };
  try {
    video.pause();
    video.loop = false;
    if (video.currentTime > 0.02) {
      if (!video.seekable.length || video.seekable.start(0) > 0.02) throw Error();
      await new Promise((resolve, reject) => {
        const timer = setTimeout(reject, 3000);
        video.addEventListener('seeked', () => { clearTimeout(timer); resolve(); }, {once: true});
        video.currentTime = 0;
      });
    }
    if (video.currentTime > 0.05 || video.mediaKeys || window.__mediaHubEncrypted) throw Error();
    stream = video.captureStream();
    if (!stream.getVideoTracks().length) throw Error();
    recorder = new MediaRecorder(stream, {mimeType: mime, videoBitsPerSecond: 1500000});
    recorder.ondataavailable = e => {
      state.size += e.data.size;
      if (state.size > limit) return fail('limit');
      if (e.data.size) chunks.push(e.data);
    };
    recorder.onerror = () => fail('capture');
    video.addEventListener('encrypted', () => fail('drm'), {once:true});
    video.addEventListener('error', () => fail('capture'), {once:true});
    video.addEventListener('ended', () => {
      if (recorder.state !== 'inactive') recorder.stop();
    }, {once:true});
    recorder.onstop = () => {
      if (!state.error && video.ended && video.currentTime >= video.duration - 0.2 && state.size) {
        window.__mediaHubFile = new Blob(chunks, {type: mime});
        state.ready = true;
      } else state.error ||= 'incomplete';
      stream.getTracks().forEach(t => t.stop());
    };
    recorder.start(500);
    await video.play();
  } catch {
    fail('capture');
    stream?.getTracks().forEach(t => t.stop());
  }
})();
return true;
