const {test} = require('node:test');
const assert = require('node:assert/strict');
const {addresses} = require('../mediahub/static/vlc.js');
const id = 'a'.repeat(32);

test('Android handoff retains local port, range-capable endpoint and fallback', () => {
  const value = addresses('jobs', id, 'http://127.0.0.1:8083', false, 'Episode 1');
  assert.equal(value.media, `http://127.0.0.1:8083/api/jobs/${id}/file?play=1`);
  assert.ok(value.intent.startsWith(`intent://127.0.0.1:8083/api/jobs/${id}/file?play=1#Intent;scheme=http;`));
  assert.ok(value.intent.includes('package=org.videolan.vlc;action=android.intent.action.VIEW;type=video/mp4;'));
  assert.ok(value.intent.endsWith(`S.browser_fallback_url=${encodeURIComponent(value.fallback)};end`));
  assert.equal(value.fallback, `http://127.0.0.1:8083/vlc/jobs/${id}`);
});

test('audio and series playlists use their own MIME and endpoints', () => {
  assert.ok(addresses('jobs', id, 'http://localhost:8083', true).intent.includes('type=audio/mpeg;'));
  const value = addresses('series', id, 'http://localhost:8083');
  assert.equal(value.media, `http://localhost:8083/api/series/${id}/playlist.xspf`);
  assert.ok(value.intent.includes('type=application/xspf%2Bxml;'));
});

test('source titles cannot inject extra intent fields', () => {
  const title = '題名;package=evil;#Intent;end\n';
  const value = addresses('jobs', id, 'http://127.0.0.1:8083', false, title);
  assert.ok(value.intent.includes('S.title=' + encodeURIComponent(title) + ';'));
  assert.equal(value.intent.split('#Intent;').length, 2);
  assert.equal(value.intent.split(';package=').length, 2);
});

test('handoff rejects external origins, credentials and arbitrary routes', () => {
  for (const origin of ['https://evil.test', 'http://localhost.evil.test', 'file:///tmp/', 'http://user:secret@localhost']) {
    assert.throws(() => addresses('jobs', id, origin));
  }
  assert.throws(() => addresses('jobs', '../secret', 'http://localhost'));
  assert.throws(() => addresses('proxy', id, 'http://localhost'));
});

test('episode start is bound to the playlist and preserved on fallback', () => {
  const start = 'b'.repeat(32);
  const value = addresses('series', id, 'http://localhost:8083', false, 'Season', start);
  assert.equal(value.media, `http://localhost:8083/api/series/${id}/playlist.xspf?start=${start}`);
  assert.ok(value.intent.includes(`?start=${start}#Intent;`));
  assert.equal(value.fallback, `http://localhost:8083/vlc/series/${id}?start=${start}`);
  assert.throws(() => addresses('jobs', id, 'http://localhost', false, '', start));
  assert.throws(() => addresses('series', id, 'http://localhost', false, '', start+'#Intent;'));
});

test('the continuous video opens as one local MP4 in VLC', () => {
  const value = addresses('continuous', id, 'http://127.0.0.1:8084');
  assert.equal(value.media, `http://127.0.0.1:8084/api/continuous/${id}.mp4`);
  assert.equal(value.fallback, `http://127.0.0.1:8084/vlc/continuous/${id}`);
  assert.ok(value.intent.includes('type=video/mp4;'));
});
