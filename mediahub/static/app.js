'use strict';
const $ = selector => document.querySelector(selector);
const token = $('meta[name="csrf-token"]').content;
const socialSources = new Set(['YouTube', 'TikTok', 'Instagram', 'X/Twitter']);
const formats = {
  video: [['360', '360p · Small'], ['480', '480p · Standard'], ['720', '720p · HD'], ['1080', '1080p · Full HD']],
  audio: [['128', '128 kbps · Small'], ['192', '192 kbps · Balanced'], ['320', '320 kbps · High']]
};
let jobs = [], filter = 'all', previous = '', paused = false, historyLimit = 200, refreshPromise;
let activeSeries = '', seriesGroups = [], currentCast = null, freeBytes = 0;
let loadedSingles = false;
const filtering = () => filter !== 'all' || !!$('#search').value.trim() ||
  $('#media-filter').value !== 'all' || $('#source-filter').value !== 'all';
const singlesOnly = () => !activeSeries && !filtering();
function libraryFilterChanged() {
  render();
  if (!activeSeries && loadedSingles !== singlesOnly()) refresh();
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
  $('#message').textContent = text;
  $('#library-message').textContent = text;
}
function showView(name, {scroll = true, remember = true} = {}) {
  if (!['discover','library','add'].includes(name)) return;
  const focusWasInPanel = document.activeElement?.closest('.app-view');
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
  if (scroll) panel.scrollIntoView({block:'start'});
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
    $('#app-tools').open = true;
    if (target.tagName === 'DETAILS') target.open = true;
    target.scrollIntoView({block:'start'});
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
for (const button of document.querySelectorAll('[data-go-view]')) button.onclick = () => showView(button.dataset.goView);
window.addEventListener('hashchange', () => { restoreView(); refresh(); });
function source(url) {
  try {
    const host = new URL(url).hostname;
    if (['x.com', 'twitter.com'].some(domain => host === domain || host.endsWith('.' + domain))) return 'X/Twitter';
    if (host === 'instagram.com' || host.endsWith('.instagram.com')) return 'Instagram';
    if (host === 'tiktok.com' || host.endsWith('.tiktok.com')) return 'TikTok';
    if (host === 'youtu.be' || host === 'youtube.com' || host.endsWith('.youtube.com')) return 'YouTube';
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
function syncSeriesFormat() {
  const kind = $('input[name=kind]:checked').value;
  $('#series-kind').value = kind;
  $('#series-quality').replaceChildren(...formats[kind].map(([value,label]) => {
    const option = node('option',label); option.value = value; option.selected = value === $('#quality').value; return option;
  }));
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
  const search = $('#search').value.trim().toLowerCase();
  const platform = $('#source-filter').value;
  const media = $('#media-filter').value;
  const filtered = filtering();
  const overview = !activeSeries && !filtered;
  const collections = activeSeries || overview ? seriesGroups :
    (search && filter === 'all' && platform === 'all' ? seriesGroups.filter(group =>
      (media === 'all' || media === group.kind) && group.name.toLowerCase().includes(search)) : []);
  renderSeries(collections);
  $('#search').placeholder = activeSeries ? 'Search this collection' : 'Search files and collections';
  $('#library-toggle').textContent = (filter === 'all' && media === 'all' && platform === 'all') ? 'Filters' : 'Filters •';
  const visible = jobs.filter(job => {
    if (overview && job.batch_id) return false;
    const name = source(job.active_url || job.url);
    const matchesSource = platform === 'all' || platform === name || (platform === 'web' && !socialSources.has(name));
    const matchesStatus = filter === 'all' || (filter === 'active' ? active(job) : job.status === filter);
    return matchesSource && matchesStatus && (media === 'all' || job.kind === media) && (job.title + ' ' + (job.episode_label || '') + ' ' + job.url + ' ' + name).toLowerCase().includes(search);
  });
  $('#list-label').textContent = activeSeries ? 'Items' : filtered ? 'Matching files' : seriesGroups.length ? 'Singles' : 'Downloads';
  $('.downloads-list').hidden = !visible.length && overview && !!seriesGroups.length;
  $('#count').textContent = visible.length;
  const signature = JSON.stringify([activeSeries, collections.length, visible, filter, platform, media, search, jobs.length]);
  if (signature === previous) return;
  previous = signature;
  // Restore keyboard focus across polling updates without changing the open player.
  const focusKey = document.activeElement?.dataset.focusKey;
  $('#jobs').replaceChildren();
  $('#empty').hidden = visible.length > 0 || (collections.length > 0 && !activeSeries);
  $('#clear-filters').hidden = !(filter !== 'all' || search || platform !== 'all' || media !== 'all');
  $('#empty h3').textContent = jobs.length ? 'No downloads match this view.' : 'No downloads yet.';
  $('#empty p').textContent = jobs.length ? 'Try another filter, search, or load more history.' : 'Open Download and paste a link to save your first video or audio file.';
  for (const job of visible) {
    const card = node('article', '', 'job'); card.dataset.status = job.status;
    const badge = node('div', job.batch_id ? (job.watched ? '✓' : job.position) : '', 'job-icon');
    if (!job.batch_id) badge.append(icon(job.kind === 'audio' ? 'audio' : 'video'));
    card.append(badge);
    card.classList.toggle('watched', !!job.watched);
    const content = node('div', '');
    if (job.batch_id && !activeSeries) {
      const group = seriesGroups.find(group=>group.id===job.batch_id);
      content.append(actionButton((group?.name || 'Collection') + ' →',job.id + ':group',()=>viewSeries(job.batch_id),'episode-label'));
    }
    content.append(node('span', job.batch_id ? job.episode_label : source(job.active_url || job.url), 'source-badge'), node('h3', job.title || job.episode_label || `${job.kind === 'audio' ? 'Audio' : 'Video'} from ${source(job.url)}`), node('p',
      `${job.kind === 'audio' ? 'MP3' : 'MP4'} · ${job.quality}${job.kind === 'audio' ? ' kbps' : 'p max'} · ${new Date(job.created * 1000).toLocaleDateString()}`));
    const statuses = {complete: 'Ready to play or save', processing: 'Finishing your file…', queued: paused ? 'Waiting · Queue paused' : 'Waiting in queue', cancelling: 'Cancelling…', cancelled: 'Cancelled', failed: 'Needs attention'};
    if (job.batch_id) {
      if (job.watched) statuses.complete = job.kind === 'audio' ? 'Played' : 'Watched';
      if (job.file_bytes === 0) statuses.complete = 'Saved file missing · Download again in Details';
      else if (job.file_bytes) statuses.complete += ' · ' + bytesLabel(job.file_bytes);
    }
    let transfer = `Downloading · ${Math.round(job.progress)}%`;
    if (job.progress === -1) transfer = 'Looking for video in the browser…';
    if (job.progress === -2) transfer = 'Recording playback in real time…';
    if (job.speed_bps > 0 && job.stage === 'download') transfer += ' · ' + transferRate(job.speed_bps);
    if (job.retry_count) {
      const retry = `Retry ${job.retry_count} of 3`;
      const held = paused || seriesGroups.some(group => group.id === job.batch_id && group.paused);
      statuses.queued = held ? retry + ' · Paused' : retry + ' · After ' + new Date(job.retry_at * 1000).toLocaleTimeString();
      transfer = retry + ' · ' + transfer;
      statuses.failed += ' · ' + job.retry_count + (job.retry_count === 1 ? ' retry used' : ' retries used');
    }
    content.append(node('p', job.status === 'downloading' ? transfer : statuses[job.status] || job.status, 'status'));
    const subtitles = subtitleInfo(job);
    if (subtitles?.summary) content.append(node('p', subtitles.summary, 'subtitle-summary' + (subtitles.warning ? ' job-error' : '')));
    if (job.stage_label && ['downloading','processing','failed'].includes(job.status)) {
      content.append(node('p', `${job.status === 'failed' ? 'Stopped at' : 'Step'}: ${job.stage_label}`));
    }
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
    if (job.error?.length > 240) details.append(node('p', job.error, 'failure-detail'));
    if (subtitles) details.append(node('p', subtitles.detail, 'subtitle-detail hint'));
    const extraActions = node('div','','actions'); details.append(extraActions);
    details.ontoggle = () => { if (!details.isConnected) return; if (details.open) openJobDetails.add(job.id); else openJobDetails.delete(job.id); };
    const diagnostic = node('button', 'Diagnostics'); diagnostic.dataset.focusKey = job.id + ':diagnostics';
    diagnostic.onclick = () => openDiagnostics(job);
    if (job.status === 'failed' && job.error?.includes('screen recording')) {
      const add = node('a', 'Import recording'); add.href = '/editor#import-title'; actions.append(add);
    }
    if (job.status === 'failed' && job.error?.includes('rowser playback')) {
      const setup = node('a', 'Browser playback help'); setup.href = '#browser-playback';
      setup.onclick = () => { $('#app-tools').open = true; $('#browser-playback').open = true; };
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
        const save = node('a', 'Save file'); save.href = `/api/jobs/${job.id}/file`; extraActions.append(save);
      }
      if (subtitles) { const help = node('a','Subtitles in VLC'); help.href = `/vlc/jobs/${job.id}#vlc-subtitles`; extraActions.append(help); }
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
            message(job.file_bytes === 0 ? 'Added a new download.' : 'Added a new download to check available subtitles. Your saved file is unchanged.');
            await viewSeries('');
          } catch (error) { message(error.message); }
          finally { again.disabled = false; }
        };
        extraActions.append(again);
      }
    }
    const original = node('a', 'Original page'); original.href = job.url; original.target = '_blank'; original.rel = 'noopener noreferrer'; original.className = 'original'; extraActions.append(original);
    function addAction(label, action, method = 'POST', target = actions) {
      const button = node('button', label); button.dataset.focusKey = job.id + ':' + action;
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
      change.onclick=()=>openSourceDialog(job); actions.append(change);
    }
    (['failed','downloading','processing'].includes(job.status) ? actions : extraActions).append(diagnostic);
    if (['complete', 'failed', 'cancelled'].includes(job.status)) addAction('Remove', '', 'DELETE', extraActions);
    actions.append(details);
    card.append(actions); $('#jobs').append(card);
  }
  if (focusKey) [...document.querySelectorAll('[data-focus-key]')].find(element => element.dataset.focusKey === focusKey)?.focus({preventScroll: true});
}
function refresh() {
  if (refreshPromise) return refreshPromise;
  refreshPromise = (async () => {
    try {
      const singles = singlesOnly(), selected = activeSeries;
      const data = await api(`/api/jobs?limit=${selected ? 1 : historyLimit}${singles ? '&singles=1' : ''}`);
      if (singles !== singlesOnly() || selected !== activeSeries) { queueMicrotask(refresh); return; }
      if (paused !== data.paused) previous = '';
      seriesGroups = data.series || [];
      if (selected && !seriesGroups.some(group=>group.id===selected)) {
        activeSeries = '';
        if (activeView === 'library') showView('library',{scroll:false});
        queueMicrotask(refresh); return;
      }
      const selectedJobs = selected ? await api(`/api/series/${selected}/jobs`) : null;
      if (selected !== activeSeries) return;
      jobs = selectedJobs ? selectedJobs.jobs : data.jobs; paused = data.paused;
      loadedSingles = singles;
      freeBytes = data.free_bytes; currentCast = data.cast;
      renderContinuous();
      $('#library-tab-count').textContent = data.total; $('#library-tab-count').hidden = !data.total;
      $('#library-ready').textContent = data.counts.complete || 0;
      $('#library-active').textContent = ['queued','downloading','processing','cancelling'].reduce((sum,status)=>sum+(data.counts[status]||0),0);
      $('#library-failed').textContent = data.counts.failed || 0;
      $('#storage').textContent = `${(data.free_bytes / 1024 ** 3).toFixed(1)} GB free on device`;
      $('.queue-bar').hidden = !paused && !Number($('#library-active').textContent);
      const limit = $('#parallel-downloads');
      if (!limit.disabled && limit !== document.activeElement) limit.value = String(data.parallel_downloads);
      const running = (data.counts.downloading || 0) + (data.counts.processing || 0);
      const rate = data.speed_bps > 0 ? ' · ' + transferRate(data.speed_bps) + ' (' + (data.speed_bps * 8 / 1000000).toFixed(1) + ' Mbps)' : '';
      $('#queue-summary').textContent = `${paused ? 'Queue paused · ' : ''}${running} active · ${data.counts.queued || 0} waiting${rate}`;
      $('#pause-queue').textContent = paused ? 'Resume queue' : 'Pause queue';
      $('#pause-queue').setAttribute('aria-pressed', String(paused));
      const total = singles ? data.total - seriesGroups.reduce((n,g)=>n+g.total,0) : data.total;
      $('#load-more').hidden = Boolean(activeSeries) || jobs.length >= total || historyLimit >= 5000;
      $('#connection').textContent = $('#app-connection').textContent = ''; render();
    } catch (error) { $('#connection').textContent = $('#app-connection').textContent = 'Cannot reach Media Hub. Check the service in your admin hub.'; }
    finally { $('#jobs').setAttribute('aria-busy', 'false'); refreshPromise = null; }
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
$('#load-more').onclick = async () => { if (refreshPromise) await refreshPromise; historyLimit = Math.min(5000, historyLimit + 200); await refresh(); };
$('#download-form').addEventListener('submit', async event => {
  event.preventDefault(); $('#submit').disabled = true;
  const submitted = $('#url').value;
  try {
    await api('/api/jobs', 'POST', {url: submitted, kind: $('input[name=kind]:checked').value, quality: $('#quality').value, mode: $('#browser-mode').checked ? 'browser' : 'auto'});
    savePreferences(); if ($('#url').value === submitted) $('#url').value = '';
    message('Added to your download queue.');
    await viewSeries('');
  } catch (error) { message(error.message); }
  finally { $('#submit').disabled = false; }
});
for (const radio of document.querySelectorAll('input[name=kind]')) radio.addEventListener('change', () => { setFormat(radio.value); savePreferences(); });
$('#quality').addEventListener('change', () => { savePreferences(); syncSeriesFormat(); });
$('#series-kind').onchange = () => { $(`input[name=kind][value=${$('#series-kind').value}]`).checked = true; setFormat($('#series-kind').value); savePreferences(); };
$('#series-quality').onchange = () => { $('#quality').value = $('#series-quality').value; savePreferences(); };
if (['audio', 'video'].includes(preferences.kind)) document.querySelector(`input[value=${preferences.kind}]`).checked = true;
setFormat($('input[name=kind]:checked').value);
$('#paste').onclick = async () => {
  try { $('#url').value = await navigator.clipboard.readText(); $('#url').focus(); }
  catch { $('#url').focus(); message('Press and hold the link field, then choose Paste.'); }
};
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
  $('#source-filter').value = 'all';
  $('#media-filter').value = 'all';
  $('#search').value = '';
  document.querySelector('[data-filter="all"]').click();
  $('#search').focus();
};
$('#search').addEventListener('input', libraryFilterChanged);
$('#source-filter').addEventListener('change', libraryFilterChanged);
$('#media-filter').addEventListener('change', libraryFilterChanged);
for (const button of document.querySelectorAll('[data-library-filter]')) button.onclick = async () => {
  await viewSeries('');
  if ($('#library-options').hidden) $('#library-toggle').click();
  document.querySelector(`[data-filter="${button.dataset.libraryFilter}"]`).click();
};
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
async function poll() { if (!document.hidden) await refresh(); setTimeout(poll, 2500); }
document.addEventListener('DOMContentLoaded', poll, {once:true});
