'use strict';
const $ = selector => document.querySelector(selector);
const token = $('meta[name="csrf-token"]').content;
const socialSources = new Set(['YouTube', 'TikTok', 'Instagram', 'X/Twitter']);
const formats = {
  video: [['360', '360p · Small'], ['480', '480p · Standard'], ['720', '720p · HD'], ['1080', '1080p · Full HD']],
  audio: [['128', '128 kbps · Small'], ['192', '192 kbps · Balanced'], ['320', '320 kbps · High']]
};
const pageSize = 60;
const libraryTools = $('#view-library').dataset.libraryTools === 'yes';
let jobs = [], filter = 'all', paused = false, historyLimit = pageSize, refreshPromise;
let activeSeries = '', seriesGroups = [], currentCast = null, freeBytes = 0;
let libraryTimer, loadedKey = '', hasMore = false, busyQueue = false, allLoaded = false;
const jobRows = new Map();
function libraryFilters() {
  return {text: $('#search').value.trim(), status: filter,
    platform: $('#source-filter').value, media: $('#media-filter').value};
}
function filtering({text, status, platform, media} = libraryFilters()) {
  return status !== 'all' || !!text || media !== 'all' || platform !== 'all' ||
    (activeSeries && $('#unwatched').checked);
}
function requestKey() {
  return activeSeries || JSON.stringify([libraryFilters(), historyLimit]);
}
function libraryFilterChanged(event) {
  clearTimeout(libraryTimer);
  historyLimit = pageSize;
  $('#library-message').textContent = '';
  const pending = !activeSeries && !allLoaded && loadedKey !== requestKey();
  $('#jobs').setAttribute('aria-busy', String(pending));
  render();
  if (pending) libraryTimer = setTimeout(refresh, event?.type === 'input' ? 180 : 0);
}
let activeView = 'add';
const viewHashes = {add:'download', library:'library', discover:'anime'};
const hashViews = {download:'add', add:'add', library:'library', anime:'discover', discover:'discover'};
let sharedViewPending = Boolean($('#url').value.trim() || $('#message').textContent.trim());
const openJobDetails = new Set();
let preferences = {};
try { preferences = JSON.parse(localStorage.getItem('mediahub-preferences') || '{}') || {}; } catch {}

function node(tag, text, cls) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (cls) element.className = cls;
  return element;
}
function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg'), use = document.createElementNS(ns, 'use');
  svg.classList.add('icon');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('viewBox', '0 0 24 24');
  use.setAttribute('href', '/static/art/icons.svg#' + name);
  svg.append(use);
  return svg;
}
function coverArt(title) {
  // Deterministic local art keeps results private and works without remote images.
  const seed = Array.from(title).reduce((hash, c) => (hash * 31 + c.codePointAt(0)) >>> 0, 0);
  const art = node('span', '', 'cover-art cover-' + (seed % 4));
  art.setAttribute('aria-hidden', 'true');
  return art;
}
function message(text) {
  $(activeView === 'library' ? '#library-message' : '#message').textContent = text;
}
function showTools(target) {
  const dialog = $('#app-tools');
  if (!dialog.open) dialog.showModal();
  if (target && target !== dialog) {
    const section = target.closest('details');
    if (section) section.open = true;
    target.scrollIntoView({block:'nearest'});
  }
}
$('#open-tools').onclick = () => showTools();
$('#close-tools').onclick = () => $('#app-tools').close();
$('#app-tools').onclose = () => {
  if (document.getElementById(location.hash.slice(1))?.closest('#app-tools')) showView(activeView, {scroll:false});
};
function showView(name, {scroll = true, remember = true} = {}) {
  if (!['discover','library','add'].includes(name)) return;
  const focusWasInPanel = document.activeElement?.closest('.app-view');
  const enteringLibrary = name === 'library' && activeView !== name;
  if ($('#app-tools').open) $('#app-tools').close();
  activeView = name;
  for (const panel of document.querySelectorAll('.app-view')) panel.hidden = panel.id !== 'view-' + name;
  for (const button of document.querySelectorAll('[data-view]')) {
    const selected = button.dataset.view === name;
    button.setAttribute('aria-selected', String(selected)); button.tabIndex = selected ? 0 : -1;
  }
  if (remember) {
    history.replaceState(null, '', location.pathname + '#' + viewHashes[name] + (name === 'library' && activeSeries ? '/' + activeSeries : ''));
    try { localStorage.setItem('mediahub-view-v2', name); } catch {}
  }
  const panel = $('#view-' + name);
  if (focusWasInPanel?.hidden) { panel.tabIndex = -1; panel.focus({preventScroll:true}); }
  if (scroll) window.scrollTo(0, 0);
  if (enteringLibrary && scroll && loadedKey && !refreshPromise) refresh();
}
function restoreView() {
  if (sharedViewPending) { sharedViewPending = false; showView('add', {scroll:false}); return; }
  const hash = location.hash.slice(1);
  const collection = /^library\/([a-f0-9]{32})$/.exec(hash);
  if (collection) {
    activeSeries = collection[1];
    showView('library', {scroll:false});
    return;
  }
  if (hash === 'library') activeSeries = '';
  if (hashViews[hash]) { showView(hashViews[hash], {scroll:false}); return; }
  const target = document.getElementById(hash);
  const panel = target?.closest('.app-view');
  if (panel) {
    showView(panel.id.slice(5), {scroll:false, remember:false});
    for (let element = target; element && element !== panel; element = element.parentElement) if (element.tagName === 'DETAILS') element.open = true;
    target.scrollIntoView({block:'start'});
    return;
  }
  if (target?.closest('#app-tools')) {
    showTools(target);
    return;
  }
  let saved = 'add';
  try { saved = localStorage.getItem('mediahub-view-v2') || saved; } catch {}
  if (!['discover','library','add'].includes(saved)) saved = 'add';
  showView(saved, {scroll:false});
}
for (const button of document.querySelectorAll('[data-view]')) {
  button.onclick = () => showView(button.dataset.view);
  button.onkeydown = event => {
    const buttons = [...document.querySelectorAll('[data-view]')], index = buttons.indexOf(button);
    const next = event.key === 'ArrowRight' ? (index + 1) % buttons.length : event.key === 'ArrowLeft' ?
      (index + buttons.length - 1) % buttons.length : event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : -1;
    if (next < 0) return;
    event.preventDefault(); showView(buttons[next].dataset.view); buttons[next].focus({preventScroll:true});
  };
}
for (const button of document.querySelectorAll('[data-go-view]')) button.onclick = () => {
  $('#series-import').open = false;
  showView(button.dataset.goView);
  $('#url').focus({preventScroll:true});
};
window.addEventListener('hashchange', () => { restoreView(); refresh(); });
function source(url) {
  try {
    const host = new URL(url).hostname.replace(/\.$/, '');
    if (['x.com', 'twitter.com'].some(domain => host === domain || host.endsWith('.' + domain))) return 'X/Twitter';
    if (host === 'instagram.com' || host.endsWith('.instagram.com')) return 'Instagram';
    if (host === 'tiktok.com' || host.endsWith('.tiktok.com')) return 'TikTok';
    if (host === 'youtu.be' || host.endsWith('.youtu.be') || host === 'youtube.com' || host.endsWith('.youtube.com')) return 'YouTube';
    return host.replace(/^www\./, '');
  } catch {}
  return 'Media';
}
const active = job => ['queued', 'downloading', 'processing', 'cancelling'].includes(job.status);
function transferRate(bytes) {
  return bytes < 1000000 ? Math.max(1, Math.round(bytes / 1000)) + ' KB/s' : (bytes / 1000000).toFixed(1) + ' MB/s';
}
function subtitleCodes(job) {
  let languages = job.subtitle_languages || [];
  if (typeof languages === 'string') { try { languages = JSON.parse(languages); } catch { languages = []; } }
  return Array.isArray(languages) ? languages.filter(value => typeof value === 'string' && value.trim()) : [];
}
function subtitleName(code) {
  try { return new Intl.DisplayNames(['en'], {type:'language'}).of(code.replaceAll('_','-')); } catch { return code; }
}
function retryWithPlayer(job) {
  // A page extractor can find the MP4 without running the player's
  // caption setup. Only switch on an explicit retry of a saved video page.
  if (job.mode !== 'auto' || job.kind !== 'video' || job.file_bytes === 0 ||
      $('#browser-mode').dataset.available !== 'yes' || socialSources.has(source(job.url))) return false;
  const path = job.url.split(/[?#]/, 1)[0];
  return !/\.(?:mp4|m4v|webm|mkv|mov|avi|flv|ts|m3u8|mpd|ogv|mpg|mpeg)$/i.test(path);
}
function subtitleInfo(job) {
  if (job.kind !== 'video' || job.status !== 'complete') return null;
  const languages = [...new Set(subtitleCodes(job).map(subtitleName))];
  const names = languages.slice(0,4).join(', ') + (languages.length > 4 ? ` +${languages.length - 4} more` : '');
  const included = names ? ` · ${names}` : Number(job.subtitle_count) > 0 ? ` · ${job.subtitle_count} track(s)` : '';
  const states = {
    included: {summary:'Subtitles included' + included, detail:'Choose an embedded subtitle track in VLC or use the CC menu in Play. For casting, open Subtitles in VLC and prepare a copy with visible subtitles.'},
    none: {summary:'No separate subtitles found', detail:'The video may still have subtitles already drawn into the picture. Download again to check for separate tracks and keep your original file.'},
    partial: {summary:'Subtitles partly saved' + included, detail:'Some available subtitle tracks could not be saved. Open Diagnostics for the download details.', warning:true},
    unavailable: {summary:'Subtitles could not be saved', detail:'The video is ready, but the available subtitle tracks could not be saved. Open Diagnostics for the download details.', warning:true},
    unknown: {summary:'', detail:'Subtitle availability was not checked for this saved file. Download it again if you need Media Hub to look for separate subtitle tracks.'}
  };
  return states[job.subtitle_status] || states.unknown;
}
function savePreferences() {
  const kind = $('input[name=kind]:checked').value;
  preferences = {...preferences, kind, [kind]: $('#quality').value};
  try { localStorage.setItem('mediahub-preferences', JSON.stringify(preferences)); } catch {}
}
function setFormat(kind) {
  const remembered = preferences[kind] || (preferences.kind === kind ? preferences.quality : '');
  const quality = formats[kind].some(([value]) => value === remembered) ? remembered : kind === 'audio' ? '192' : '720';
  $('#quality').replaceChildren(...formats[kind].map(([value, label]) => {
    const option = node('option', label); option.value = value; option.selected = value === quality; return option;
  }));
  syncSeriesFormat();
}
function showFormat() {
  const kind = $('#series-kind').value;
  const quality = $('#series-quality').value;
  const format = kind === 'audio' ? 'MP3 · ' + quality + ' kbps' : 'MP4 · ' + quality + 'p';
  $('#batch-format').textContent = format + ($('#series-browser').checked ? ' · Browser playback' : ' · Automatic');
  $('#mode-indicator').textContent = $('#browser-mode').checked ? 'Browser playback' : '';
}
function syncSeriesFormat() {
  const kind = $('input[name=kind]:checked').value;
  $('#series-kind').value = kind;
  $('#series-quality').replaceChildren(...formats[kind].map(([value,label]) => {
    const option = node('option',label); option.value = value; option.selected = value === $('#quality').value; return option;
  }));
  showFormat();
}
async function api(url, method = 'GET', data, timeoutMs = 15000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, {
      method, signal: controller.signal,
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': token},
      body: data ? JSON.stringify(data) : undefined
    });
    if (response.status === 204) return;
    const body = await response.json().catch(error => {
      if (response.ok) throw error;
      return {};
    });
    if (!response.ok) {
      const error = new Error(body.error || (response.status === 403 ? 'Session expired. Refresh the page.' : 'Request failed. Try again.'));
      error.restarted = body.restarted === true;
      error.status = response.status;
      throw error;
    }
    return body;
  } catch (error) {
    if (error.name === 'AbortError' || error instanceof TypeError) {
      const failure = new Error(error.name === 'AbortError' ? 'Media Hub took too long to respond. Check the service and try again.' :
        'Cannot reach Media Hub. Open Termux and try again.');
      failure.connection = true;
      throw failure;
    }
    throw error;
  } finally { clearTimeout(timeout); }
}
function openPlayer(job) {
  const player = document.createElement(job.kind === 'audio' ? 'audio' : 'video');
  player.controls = true; player.preload = 'metadata'; player.setAttribute('playsinline', '');
  player.src = `/api/jobs/${job.id}/file?play=1`;
  player.addEventListener('error', () => { $('#player-message').textContent = 'This file could not be played here. Try Open in VLC below.'; });
  $('#player-title').textContent = job.title || 'Preview';
  $('#player-message').textContent = '';
  $('#player-body').replaceChildren(player);
  if (job.kind === 'video' && job.subtitle_count) {
    const codes = subtitleCodes(job);
    for (let index = 0; index < job.subtitle_count; index++) {
      const track = document.createElement('track');
      track.kind = 'subtitles';
      // The summary lists unique languages. With duplicates only the
      // first stream is guaranteed to match the order of the summary.
      const code = codes.length === job.subtitle_count || !index ? codes[index] : '';
      if (code && code !== 'und') track.srclang = code;
      track.label = track.srclang ? subtitleName(code) : 'Track ' + (index + 1);
      track.default = index === 0;
      track.addEventListener('error', () => {
        if (player.isConnected && !player.error) $('#player-message').textContent = 'Could not display that subtitle track here. Try Open in VLC.';
      });
      track.src = '/api/jobs/' + job.id + '/subtitles/' + index + '.vtt';
      player.append(track);
    }
  }
  const vlc = MediaHubVLC.link('jobs', job.id, 'Open in VLC', job.kind === 'audio', job.title || '');
  vlc.className = 'secondary';
  vlc.addEventListener('click', () => player.pause());
  $('#player-body').append(vlc);
  $('#player-dialog').showModal();
}
$('#close-player').onclick = () => $('#player-dialog').close();
$('#player-dialog').addEventListener('close', () => {
  const player = $('#player-body').firstElementChild;
  if (player) { player.pause(); player.removeAttribute('src'); player.load(); }
  $('#player-body').replaceChildren();
});

let diagnosticsUrl = '/api/diagnostics', diagnosticsRequest = 0;
async function loadDiagnostics() {
  const request = ++diagnosticsRequest;
  const url = diagnosticsUrl;
  $('#refresh-diagnostics').disabled = true;
  try {
    const data = await api(url, 'GET', undefined, 25000);
    if (request !== diagnosticsRequest) return;
    $('#diagnostics-report').value = data.report;
    $('#diagnostics-report').scrollTop = 0;
    $('#save-diagnostics').href = url + '?download=1';
    $('#save-diagnostics').download = data.filename;
    $('#copy-diagnostics').disabled = false;
  } catch (error) {
    if (request === diagnosticsRequest) $('#diagnostics-status').textContent = error.message;
  } finally { if (request === diagnosticsRequest) $('#refresh-diagnostics').disabled = false; }
}
function openDiagnostics(job) {
  diagnosticsUrl = job ? `/api/jobs/${job.id}/diagnostics` : '/api/diagnostics';
  $('#diagnostics-title').textContent = job ? 'Download diagnostics' : 'Media Hub diagnostics';
  $('#diagnostics-report').value = '';
  $('#save-diagnostics').removeAttribute('href');
  $('#copy-diagnostics').disabled = true;
  $('#diagnostics-status').textContent = 'Save or copy this report to share the failure details.';
  $('#diagnostics-dialog').showModal();
  loadDiagnostics();
}
$('#open-diagnostics').onclick = () => openDiagnostics();
$('#close-diagnostics').onclick = () => $('#diagnostics-dialog').close();
$('#refresh-diagnostics').onclick = loadDiagnostics;
$('#copy-diagnostics').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('#diagnostics-report').value);
    $('#diagnostics-status').textContent = 'Log copied. Paste it into your message.';
  } catch {
    $('#diagnostics-report').focus(); $('#diagnostics-report').select();
    $('#diagnostics-status').textContent = 'Report selected. Press and hold, then choose Copy, or use Save log.';
  }
};
$('#check-browser').onclick = async () => {
  const button = $('#check-browser'); button.disabled = true;
  $('#diagnostics-status').textContent = 'Testing Chromium startup… This can take up to 50 seconds.';
  try {
    const result = await api('/api/diagnostics/browser-check', 'POST', {}, 60000);
    await loadDiagnostics();
    $('#diagnostics-status').textContent = result.message;
  } catch (error) { $('#diagnostics-status').textContent = error.message; }
  finally { button.disabled = false; }
};

function render() {
  const filters = libraryFilters(), {platform, media} = filters;
  const search = filters.text.toLowerCase();
  const filtered = filtering(filters);
  const overview = !activeSeries && !filtered;
  const collections = activeSeries || overview ? seriesGroups :
    (search && filter === 'all' && platform === 'all' ? seriesGroups.filter(group =>
      (media === 'all' || media === group.kind) && group.name.toLowerCase().includes(search)) : []);
  renderSeries(collections);
  $('#search').placeholder = activeSeries ? 'Search this collection' : 'Search files and collections';
  const hiddenWatched = activeSeries && $('#unwatched').checked;
  const extra = Number(media !== 'all') + Number(platform !== 'all') + Number(!!hiddenWatched);
  $('#library-toggle span').textContent = extra ? 'Filters (' + extra + ')' : 'Filters';
  const names = new Map(seriesGroups.map(group => [group.id,group.name]));
  const matched = libraryTools && !allLoaded && !activeSeries && loadedKey === requestKey() ? jobs : jobs.filter(job => {
    if (overview && job.batch_id || hiddenWatched && job.watched) return false;
    const name = source(job.active_url || job.url);
    const matchesSource = platform === 'all' || platform === name || (platform === 'web' && !socialSources.has(name));
    const matchesStatus = filter === 'all' || (filter === 'active' ? active(job) : job.status === filter);
    const fields = [job.title, job.episode_label, job.url, job.active_url, name, activeSeries ? '' : names.get(job.batch_id)];
    return matchesSource && matchesStatus && (media === 'all' || job.kind === media) &&
      (!search || fields.some(value => value?.toLowerCase().includes(search)));
  });
  const visible = activeSeries ? matched.slice(0,historyLimit) : matched;
  const more = activeSeries ? visible.length < matched.length : hasMore && historyLimit < 5000;
  const pending = $('#jobs').getAttribute('aria-busy') === 'true';
  $('#load-more').hidden = pending || !more;
  $('#load-more').textContent = activeSeries ? 'Show more items' : 'Show more history';
  $('#list-label').textContent = activeSeries ? 'Items' : filtered ? 'Matching files' : seriesGroups.length ? 'Singles' : 'Downloads';
  $('.downloads-list').hidden = !visible.length && !more && !activeSeries && !!collections.length;
  $('#count').textContent = pending ? '…' : more && !activeSeries ? visible.length + '+' : matched.length;
  $('#filter-info').hidden = $('#clear-filters').hidden = !filtered;
  $('#filter-description').textContent = [
    media !== 'all' && $('#media-filter').selectedOptions[0].textContent,
    platform !== 'all' && $('#source-filter').selectedOptions[0].textContent,
    hiddenWatched && $('#unwatched-option span').textContent
  ].filter(Boolean).join(' · ') || (search ? 'Search results' : 'Filtered by status');
  $('#empty').hidden = pending || !!visible.length || (collections.length > 0 && !activeSeries);
  $('#empty h3').textContent = filtered ? 'No matching downloads' : 'No downloads yet';
  $('#empty p').textContent = filtered ? 'Try another search or clear the filters.' : 'Add a link or choose a show in Anime.';
  $('#empty button').hidden = !!filtered;
  // Keep unchanged rows mounted. A progress tick should not disturb a focused action or open details.
  const focusKey = document.activeElement?.dataset.focusKey;
  const list = $('#jobs');
  const ids = new Set(visible.map(job => job.id));
  for (const [id, row] of jobRows) {
    if (!ids.has(id)) { row.card.remove(); jobRows.delete(id); }
  }
  let cursor = list.firstElementChild;
  const groupPaused = new Set(seriesGroups.filter(group => group.paused).map(group => group.id));
  for (const job of visible) {
    const held = paused || groupPaused.has(job.batch_id);
    const key = JSON.stringify([job, activeSeries, names.get(job.batch_id), job.status === 'queued' && held]);
    let row = jobRows.get(job.id);
    if (!row || row.key !== key) {
      const card = jobCard(job,held);
      if (row) {
        if (cursor === row.card) cursor = card;
        row.card.replaceWith(card);
      }
      row = {key,card};
      jobRows.set(job.id, row);
    }
    if (row.card !== cursor) list.insertBefore(row.card,cursor);
    cursor = row.card.nextElementSibling;
  }
  if (focusKey && !document.activeElement?.dataset.focusKey) {
    [...list.querySelectorAll('[data-focus-key]')].find(el => el.dataset.focusKey === focusKey)?.focus({preventScroll:true});
  }
}

function jobCard(job, held) {
  const card = node('article', '', 'job'); card.dataset.status = job.status;
  card.dataset.id = job.id;
  const badge = node('div', job.batch_id ? (job.watched ? '✓' : job.position) : '', 'job-icon');
  badge.setAttribute('aria-hidden','true');
  if (!job.batch_id) badge.append(icon(job.kind === 'audio' ? 'audio' : 'video'));
  card.append(badge);
  card.classList.toggle('watched', !!job.watched);
  const content = node('div', '');
  if (job.batch_id && !activeSeries) {
    const group = seriesGroups.find(group=>group.id===job.batch_id);
    content.append(actionButton((group?.name || 'Collection') + ' →',job.id + ':group',()=>viewSeries(job.batch_id),'episode-label'));
  }
  const origin = source(job.active_url || job.url);
  const title = job.title || job.episode_label || (job.kind === 'audio' ? 'Audio from ' : 'Video from ') + origin;
  const label = job.batch_id ? job.episode_label : origin;
  if (label && label !== title) content.append(node('span', label, 'source-badge'));
  content.append(node('h3', title));
  const format = job.kind === 'audio' ? 'MP3 · ' + job.quality + ' kbps' : 'MP4 · ' + job.quality + 'p max';
  const statuses = {complete: job.watched ? (job.kind === 'audio' ? 'Played' : 'Watched') : 'Ready',
    processing:'Finishing file…', queued:held ? 'Paused' : 'Waiting in queue', cancelling:'Cancelling…',
    cancelled:'Cancelled', failed:'Failed'};
  if (job.file_bytes === 0) statuses.complete = 'File missing · Download again in Details';
  else if (job.file_bytes) statuses.complete += ' · ' + bytesLabel(job.file_bytes);
  let transfer = `Downloading · ${Math.round(job.progress)}%`;
  if (job.progress === -1) transfer = 'Looking for video in the browser…';
  if (job.progress === -2) transfer = 'Recording playback in real time…';
  if (job.speed_bps > 0 && job.stage === 'download') transfer += ' · ' + transferRate(job.speed_bps);
  if (job.retry_count) {
    const retry = `Retry ${job.retry_count} of 3`;
    statuses.queued = held ? retry + ' · Paused' : retry + ' · After ' + new Date(job.retry_at * 1000).toLocaleTimeString();
    transfer = retry + ' · ' + transfer;
    statuses.failed += ' · ' + job.retry_count + (job.retry_count === 1 ? ' retry used' : ' retries used');
  }
  const state = job.status === 'downloading' ? transfer : statuses[job.status] || job.status;
  content.append(node('p',state + (job.status === 'complete' && job.file_bytes === 0 ? '' : ' · ' + format),'status'));
  const subtitles = subtitleInfo(job);
  if (subtitles?.summary && job.file_bytes !== 0) content.append(node('p', subtitles.summary, 'subtitle-summary' + (subtitles.warning ? ' job-error' : '')));
  if (active(job) && job.status !== 'queued') {
    const progress = document.createElement('progress'); progress.max = 100;
    if (job.status === 'downloading' && job.progress >= 0) progress.value = job.progress;
    progress.setAttribute('aria-label', 'Download progress'); content.append(progress);
  }
  if (job.error) content.append(node('p', job.error.length > 240 ? job.error.slice(0,237) + '…' : job.error, 'job-error'));
  card.append(content);
  const actions = node('div', '', 'actions');
  const details = document.createElement('details'); details.className = 'job-more'; details.open = openJobDetails.has(job.id);
  const detailToggle = node('summary', 'Details'); detailToggle.dataset.focusKey = job.id + ':details'; details.append(detailToggle);
  details.append(node('p',[origin, new Date(job.created * 1000).toLocaleDateString(),
    job.mode === 'browser' ? 'Browser playback' : 'Automatic'].join(' · '),'hint'));
  if (job.stage_label && ['downloading','processing','failed'].includes(job.status)) {
    details.append(node('p', (job.status === 'failed' ? 'Stopped at ' : 'Step · ') + job.stage_label));
  }
  if (job.error?.length > 240) details.append(node('p', job.error, 'failure-detail'));
  if (subtitles && job.file_bytes !== 0) details.append(node('p', subtitles.detail, 'subtitle-detail hint'));
  const extraActions = node('div','','actions'); details.append(extraActions);
  details.ontoggle = () => { if (!details.isConnected) return; if (details.open) openJobDetails.add(job.id); else openJobDetails.delete(job.id); };
  const diagnostic = node('button', 'Diagnostics'); diagnostic.dataset.focusKey = job.id + ':diagnostics';
  diagnostic.onclick = () => openDiagnostics(job);
  if (job.status === 'failed' && job.error?.includes('screen recording')) {
    const add = node('a', 'Import recording'); add.href = '/editor#import-title'; actions.append(add);
  }
  if (job.status === 'failed' && job.error?.includes('rowser playback')) {
    const setup = node('a', 'Browser playback help'); setup.href = '#browser-playback';
    setup.onclick = event => { event.preventDefault(); showTools($('#browser-playback')); };
    extraActions.append(setup);
  }
  if (job.status === 'complete') {
    if (job.file_bytes !== 0) {
      const vlc = MediaHubVLC.link('jobs', job.id, job.batch_id ? 'Only this item in VLC' : 'Open in VLC', job.kind === 'audio', job.title || '');
      if (job.batch_id) {
        const from = MediaHubVLC.link('series', job.batch_id, 'Play from here in VLC', false, itemName(job), job.id);
        from.classList.add('play-action'); actions.append(from);
        const past = job.kind === 'audio' ? 'played' : 'watched';
        const mark = actionButton(job.watched ? 'Undo ' + past : 'Mark ' + past, job.id + ':watched', () => markWatched(job));
        mark.setAttribute('aria-pressed', String(!!job.watched));
        actions.append(mark); extraActions.append(vlc);
        if (job.position > 1) extraActions.append(actionButton('Mark ' + past + ' through here', job.id + ':through', () => markWatched(job,true)));
      } else {
        vlc.classList.add('play-action'); actions.append(vlc);
      }
      const play = node('button', job.kind === 'audio' ? 'Listen' : 'Play');
      play.dataset.focusKey = job.id + ':play'; play.onclick = () => openPlayer(job);
      (job.batch_id ? extraActions : actions).append(play);
      if (libraryTools) {
        const edit = node('a','Open in editor');
        edit.href = '/editor?job=' + job.id;
        extraActions.append(edit);
      }
      const save = node('a', 'Save file'); save.href = `/api/jobs/${job.id}/file`; extraActions.append(save);
    }
    if (subtitles && job.file_bytes !== 0) { const help = node('a','Subtitles in VLC'); help.href = `/vlc/jobs/${job.id}#vlc-subtitles`; extraActions.append(help); }
    const hasEnglish = subtitleCodes(job).some(code => /^en(?:g)?(?:[-_]|$)/i.test(code));
    if (job.file_bytes === 0 || (subtitles && (job.subtitle_status !== 'included' || !hasEnglish))) {
      const usePlayer = retryWithPlayer(job);
      const again = node('button', usePlayer ? 'Download again with browser playback' : 'Download again');
      again.dataset.focusKey = job.id + ':download-again';
      again.onclick = async () => {
        again.disabled = true;
        try {
          let backups = job.backups || [];
          if (typeof backups === 'string') { try { backups = JSON.parse(backups); } catch { backups = []; } }
          await api('/api/jobs','POST',{url:job.url, kind:job.kind, quality:job.quality, mode:usePlayer ? 'browser' : job.mode || 'auto', backups:Array.isArray(backups) ? backups : []});
          await viewSeries('', job.file_bytes === 0 ? 'Added a new download.' :
            'Added a new download to check available subtitles. Your saved file is unchanged.');
        } catch (error) { message(error.message); }
        finally { again.disabled = false; }
      };
      extraActions.append(again);
    }
  }
  const original = node('a', 'Original page'); original.href = job.url; original.target = '_blank'; original.rel = 'noopener noreferrer'; original.className = 'original'; extraActions.append(original);
  function addAction(label, action, method = 'POST', target = actions) {
    const button = node('button', label); button.dataset.focusKey = job.id + ':' + action;
    if (action === '/retry') button.classList.add('play-action');
    if (!action) button.classList.add('danger');
    button.onclick = async () => {
      if (!action && !confirm('Remove this download and its saved file?' +
          (currentCast?.collection === job.batch_id ? ' Any continuous video using it will also be cleared.' : ''))) return;
      button.disabled = true;
      try {
        await api(`/api/jobs/${job.id}${action}`, method);
        if (refreshPromise) await refreshPromise;
        await refresh();
      } catch (error) { message(error.message); }
      finally { button.disabled = false; }
    };
    target.append(button);
  }
  if (active(job) && job.status !== 'cancelling') addAction('Cancel', '/cancel');
  if (['failed', 'cancelled'].includes(job.status)) addAction('Retry', '/retry');
  if (['failed','cancelled','queued'].includes(job.status)) {
    const change = node('button','Change source'); change.dataset.focusKey=job.id+':source';
    change.onclick=()=>openSourceDialog(job); extraActions.append(change);
  }
  (job.status === 'failed' ? actions : extraActions).append(diagnostic);
  if (['complete', 'failed', 'cancelled'].includes(job.status)) addAction('Remove', '', 'DELETE', extraActions);
  actions.append(details);
  card.append(actions);
  return card;
}

function refresh() {
  if (refreshPromise) return refreshPromise;
  clearTimeout(libraryTimer);
  const key = requestKey(), selected = activeSeries, filters = libraryFilters();
  const singles = !selected && !filtering(filters);
  const search = libraryTools && !selected && !singles && !allLoaded;
  refreshPromise = (async () => {
    try {
      const path = search ? '/api/jobs/search' : '/api/jobs';
      const query = '?limit=' + (selected ? 1 : historyLimit) + (singles ? '&singles=1' : '') + (selected ? '' : '&sizes=1');
      const data = await api(path + query, search ? 'POST' : 'GET', search ? filters : undefined);
      if (key !== requestKey()) return;
      const groups = data.series || [];
      if (selected && !groups.some(group=>group.id===selected)) {
        activeSeries = '';
        resetLibraryFilters();
        if (activeView === 'library') showView('library',{scroll:false});
        return;
      }
      const selectedJobs = selected ? await api('/api/series/' + selected + '/jobs') : null;
      if (key !== requestKey()) return;
      seriesGroups = groups;
      const group = groups.find(g=>g.id===selected);
      jobs = selectedJobs ? selectedJobs.jobs : data.jobs;
      paused = data.paused;
      loadedKey = key;
      const total = singles ? data.total - groups.reduce((n,g)=>n+g.total,0) : data.total;
      hasMore = data.more ?? jobs.length < total;
      allLoaded = !selected && !search && !hasMore && jobs.length === data.total;
      if (!search && !singles && !selected && libraryTools && !allLoaded) {
        // A small library grew during local filtering. Repeat with filters applied in storage.
        loadedKey = '';
        queueMicrotask(refresh);
        return;
      }
      freeBytes = data.free_bytes; currentCast = data.cast;
      renderContinuous();
      const queued = data.counts.queued || 0;
      const running = (data.counts.downloading || 0) + (data.counts.processing || 0);
      const activeCount = queued + running + (data.counts.cancelling || 0);
      busyQueue = !!activeCount || currentCast?.state === 'preparing';
      $('#library-tab-count').textContent = activeCount > 99 ? '99+' : activeCount;
      $('#library-tab-count').hidden = !activeCount;
      $('#library-tab-count').setAttribute('aria-label',activeCount + ' in queue');
      $('#library-ready').textContent = group ? group.complete : data.counts.complete || 0;
      $('#library-active').textContent = group ? group.active + group.queued : activeCount;
      $('#library-failed').textContent = group ? group.failed : data.counts.failed || 0;
      $('#storage').textContent = (data.free_bytes / 1024 ** 3).toFixed(1) + ' GB free';
      $('.queue-bar').hidden = !paused && (!activeCount || (group && !group.active && !group.queued));
      const limit = $('#parallel-downloads');
      if (!limit.disabled && limit !== document.activeElement) limit.value = String(data.parallel_downloads);
      const rate = data.speed_bps > 0 ? ' · ' + transferRate(data.speed_bps) + ' (' + (data.speed_bps * 8 / 1000000).toFixed(1) + ' Mbps)' : '';
      $('#queue-summary').textContent = (paused ? 'Queue paused · ' : '') + running + ' active · ' + queued + ' waiting' + rate;
      $('#pause-queue').textContent = paused ? 'Resume all' : 'Pause all';
      $('#pause-queue').setAttribute('aria-pressed', String(paused));
      $('#app-connection').textContent = '';
      $('#jobs').setAttribute('aria-busy', 'false');
      render();
    } catch (error) {
      if (key === requestKey()) {
        $('#app-connection').textContent = error.connection ? 'Cannot reach Media Hub. Check the service in Admin hub.' : error.message;
        if (!error.connection) console.error(error);
      }
    } finally {
      refreshPromise = null;
      if (key !== requestKey()) queueMicrotask(refresh);
      else $('#jobs').setAttribute('aria-busy', 'false');
    }
  })();
  return refreshPromise;
}
$('#parallel-downloads').onchange = async event => {
  const field = event.target;
  field.disabled = true;
  try {
    const data = await api('/api/queue/parallel', 'POST', {parallel: Number(field.value)});
    field.value = String(data.parallel_downloads);
    $('#parallel-status').textContent = 'Saved. The new limit applies to upcoming downloads.';
  } catch (error) {
    $('#parallel-status').textContent = error.message;
  } finally {
    field.disabled = false;
    if (refreshPromise) await refreshPromise;
    await refresh();
  }
};
$('#pause-queue').onclick = async () => {
  const button = $('#pause-queue'); button.disabled = true;
  try { await api('/api/queue', 'POST', {paused: !paused}); if (refreshPromise) await refreshPromise; await refresh(); }
  catch (error) { message(error.message); }
  finally { button.disabled = false; }
};
$('#load-more').onclick = async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    if (refreshPromise) await refreshPromise;
    const before = $('#jobs').children.length;
    historyLimit = Math.min(5000, historyLimit + pageSize);
    if (activeSeries) render();
    else await refresh();
    $('#jobs').children[before]?.querySelector('a,button,summary')?.focus({preventScroll:true});
  } finally { button.disabled = false; }
};
$('#download-form').addEventListener('submit', async event => {
  event.preventDefault(); $('#submit').disabled = true;
  const submitted = $('#url').value;
  try {
    await api('/api/jobs', 'POST', {url: submitted, kind: $('input[name=kind]:checked').value, quality: $('#quality').value, mode: $('#browser-mode').checked ? 'browser' : 'auto'});
    savePreferences(); if ($('#url').value === submitted) $('#url').value = '';
    $('#message').textContent = '';
    await viewSeries('', paused ? 'Added to the paused queue.' : 'Added to your download queue.');
  } catch (error) { $('#message').textContent = error.message; }
  finally { $('#submit').disabled = false; }
});
for (const radio of document.querySelectorAll('input[name=kind]')) radio.addEventListener('change', () => { setFormat(radio.value); savePreferences(); });
$('#quality').addEventListener('change', () => { savePreferences(); syncSeriesFormat(); });
$('#series-kind').onchange = () => { $(`input[name=kind][value=${$('#series-kind').value}]`).checked = true; setFormat($('#series-kind').value); savePreferences(); };
$('#series-quality').onchange = () => { $('#quality').value = $('#series-quality').value; savePreferences(); showFormat(); };
if (['audio', 'video'].includes(preferences.kind)) document.querySelector(`input[value=${preferences.kind}]`).checked = true;
setFormat($('input[name=kind]:checked').value);
function pasteBatch(text) {
  const lines = text.trim().split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  if (lines.length < 2 || !lines.every(line => /^https?:\/\/\S+$/i.test(line))) return false;
  if (lines.length > 500) {
    $('#message').textContent = 'Paste up to 500 links at a time.';
    return true;
  }
  if ((episodeDraft.length || $('#series-text').value.trim()) && !confirm('Replace your current list with the pasted links?')) return true;
  $('#series-text').value = lines.join('\n');
  $('#series-name').value = $('#series-page').value = '';
  $('#series-browser').checked = $('#browser-mode').checked;
  $('#series-import').open = true;
  getPreview(false);
  return true;
}
$('#url').addEventListener('paste',event => {
  if (pasteBatch(event.clipboardData?.getData('text') || '')) event.preventDefault();
});
$('#url').oninput = () => { $('#message').textContent = ''; };
$('#browser-mode').onchange = $('#series-browser').onchange = showFormat;
$('#paste').onclick = async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (!text.trim()) { $('#message').textContent = 'Copy a link first.'; return; }
    if (pasteBatch(text)) return;
    $('#url').value = text;
    $('#url').dispatchEvent(new Event('input'));
    $('#url').dispatchEvent(new Event('change'));
  } catch { $('#message').textContent = 'Press and hold the link field, then choose Paste.'; }
  $('#url').focus();
};
function resetLibraryFilters() {
  $('#source-filter').value = $('#media-filter').value = filter = 'all';
  $('#search').value = '';
  $('#unwatched').checked = false;
  historyLimit = pageSize;
  for (const button of document.querySelectorAll('[data-filter]')) {
    button.setAttribute('aria-pressed', String(button.dataset.filter === 'all'));
  }
}
for (const button of document.querySelectorAll('[data-filter]')) button.onclick = () => {
  filter = button.dataset.filter;
  for (const other of document.querySelectorAll('[data-filter]')) other.setAttribute('aria-pressed', String(other === button));
  libraryFilterChanged();
};
$('#library-toggle').onclick = () => {
  const options = $('#library-options');
  options.hidden = !options.hidden;
  $('#library-toggle').setAttribute('aria-expanded', String(!options.hidden));
};
$('#clear-filters').onclick = () => {
  resetLibraryFilters();
  libraryFilterChanged();
  $('#search').focus();
};
$('#search').addEventListener('input', libraryFilterChanged);
for (const field of [$('#source-filter'),$('#media-filter'),$('#unwatched')]) {
  field.addEventListener('change', libraryFilterChanged);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
let installPrompt;
window.addEventListener('beforeinstallprompt', event => { event.preventDefault(); installPrompt = event; $('#install-app').hidden = false; });
$('#install-app').onclick = async () => {
  if (!installPrompt) return;
  await installPrompt.prompt(); installPrompt = null; $('#install-app').hidden = true;
};
window.addEventListener('appinstalled', () => { $('#install-app').hidden = true; });
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/service-worker.js').catch(() => {});
restoreView();
if (location.search) history.replaceState(null, '', location.pathname + location.hash);
async function poll() {
  if (!document.hidden) await refresh();
  setTimeout(poll, busyQueue ? 2500 : 12000);
}
document.addEventListener('DOMContentLoaded', poll, {once:true});
