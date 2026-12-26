'use strict';
let episodeDraft = [], episodeToken = '', previewSequence = 0, queueingSeries = false, seriesSignature = '';
let sourceBookmarks = [], replacingJob = null;
let animeBatch = false;
const openSeriesDetails = new Set();
function setBatchContext(fromAnime) {
  if (animeBatch && !fromAnime) $('#series-language').value = 'all';
  animeBatch = fromAnime; $('#back-to-search').hidden = !fromAnime;
}

function invalidatePreview() {
  previewSequence++; episodeDraft=[]; episodeToken=''; $('#series-preview').hidden=true;
}
$('#series-text').addEventListener('input', () => { setBatchContext(false); invalidatePreview(); });
$('#series-page').addEventListener('input', () => { setBatchContext(false); invalidatePreview(); });
$('#series-language').addEventListener('change', invalidatePreview);

function episodeCount() {
  const count=episodeDraft.filter(entry=>entry.selected).length;
  $('#episode-count').textContent=`${count} of ${episodeDraft.length} ${animeBatch?'episodes':'items'} selected`;
  $('#queue-series').disabled=queueingSeries || !count;
}
function showEpisodePreview(data) {
  episodeDraft=data.entries.map(entry=>({...entry,selected:true})); episodeToken=data.token;
  if (data.name && !$('#series-name').value.trim()) $('#series-name').value=data.name;
  $('#series-status').textContent=data.notice;
  $('#episode-to').value=episodeDraft.length;
  $('#episode-list').replaceChildren();
  episodeDraft.forEach((entry,index)=>{
    const row=node('div','','episode-row'), choice=node('label','','choice'), check=document.createElement('input');
    check.type='checkbox';check.checked=true;check.dataset.episodeIndex=String(index);
    check.onchange=()=>{entry.selected=check.checked;episodeCount();};
    choice.append(check,node('span',`${index+1}. ${entry.label}`));row.append(choice);
    const link=node('a',source(entry.url));link.href=entry.url;link.target='_blank';link.rel='noopener noreferrer';row.append(link);
    const details=document.createElement('details');details.append(node('summary',entry.backups.length ? `${entry.backups.length} backup source(s)` : 'Add backup sources'));
    const help=node('p',animeBatch?'Same episode and language only. One link per line, up to two.':'Use links to the same video or audio. One link per line, up to two.','hint');
    const field=document.createElement('textarea');field.rows=2;field.value=entry.backups.join('\n');field.maxLength=16002;
    field.setAttribute('aria-label',`Backup links for ${entry.label}`);
    field.oninput=()=>{entry.backups=field.value.split('\n').map(line=>line.trim()).filter(Boolean);};
    details.append(help,field);row.append(details);$('#episode-list').append(row);
  });
  $('#series-preview').hidden=false;episodeCount();
}
async function getPreview(discover, fromAnime = discover && animeBatch) {
  setBatchContext(fromAnime);
  const sequence=++previewSequence;
  $('#preview-series').disabled=$('#discover-series').disabled=true;
  $('#series-preview').hidden=true;episodeDraft=[];episodeToken='';
  $('#series-status').textContent=discover?'Finding links on the page… Up to 75 seconds.':'Checking links…';
  try {
    const data=await api(discover?'/api/series/discover':'/api/series/preview','POST',
      discover?{url:$('#series-page').value,language:$('#series-language').value}:{text:$('#series-text').value},discover?85000:15000);
    if(sequence===previewSequence)showEpisodePreview(data);
  } catch(error){if(sequence===previewSequence)$('#series-status').textContent=error.message;}
  finally{$('#preview-series').disabled=$('#discover-series').disabled=false;}
}
$('#preview-series').onclick=()=>getPreview(false);
$('#discover-series').onclick=()=>getPreview(true);
async function animeEpisodes(url, title, language) {
  invalidatePreview();
  $('#series-page').value=url; $('#series-language').value=language;
  $('#series-name').value=(title+(language==='all'?'':` · ${language==='sub'?'Sub':'Dub'}`)).slice(0,160);
  $('#series-import').open=true; $('#series-browser').checked=true;
  $('#series-link-options').open=false;
  $('input[name=kind][value=video]').checked=true; setFormat('video'); savePreferences();
  showView('add', {scroll:false});
  $('#series-import').scrollIntoView({behavior:'smooth',block:'start'});
  await getPreview(true, true);
}
$('#back-to-search').onclick = () => showView('discover');
function selectEpisodes(predicate){
  episodeDraft.forEach((entry,index)=>{entry.selected=predicate(index);});
  for(const check of document.querySelectorAll('[data-episode-index]'))check.checked=episodeDraft[Number(check.dataset.episodeIndex)].selected;
  episodeCount();
}
$('#select-episodes').onclick=()=>selectEpisodes(()=>true);
$('#clear-episodes').onclick=()=>selectEpisodes(()=>false);
$('#range-episodes').onclick=()=>{
  const from=Number($('#episode-from').value),to=Number($('#episode-to').value);
  if(!Number.isInteger(from)||!Number.isInteger(to)||from<1||to<from||to>episodeDraft.length){$('#series-status').textContent='Choose a valid range of row numbers.';return;}
  selectEpisodes(index=>index+1>=from&&index+1<=to);
};
$('#queue-series').onclick=async()=>{
  if(queueingSeries)return;
  const entries=episodeDraft.filter(entry=>entry.selected).map(({selected,...entry})=>entry), token=episodeToken;
  queueingSeries=true;episodeCount();
  try {
    const result=await api('/api/series','POST',{entries,token,name:$('#series-name').value,
      kind:$('input[name=kind]:checked').value,quality:$('#quality').value,mode:$('#series-browser').checked?'browser':'auto'});
    $('#series-status').textContent=result.existing?'This collection was already queued.':`${result.added} ${animeBatch?'episodes':'items'} queued; ${result.skipped} already queued or saved.`;
    if(token===episodeToken){episodeDraft=[];episodeToken='';$('#series-preview').hidden=true;$('#series-name').value='';setBatchContext(false);}
    $('#library-message').textContent=$('#series-status').textContent;
    await viewSeries(result.id);
  }catch(error){$('#series-status').textContent=error.message;}
  finally{queueingSeries=false;episodeCount();}
};

async function viewSeries(id) {
  activeSeries = id;
  $('#series-action-status').textContent = '';
  $('#library-options').hidden = true;
  $('#library-toggle').setAttribute('aria-expanded', 'false');
  showView('library', {scroll:false});
  previous = ''; filter = 'all';
  $('#search').value = ''; $('#source-filter').value = 'all'; $('#media-filter').value = 'all';
  for (const button of document.querySelectorAll('[data-filter]')) button.setAttribute('aria-pressed', String(button.dataset.filter === 'all'));
  if (refreshPromise) await refreshPromise;
  await refresh();
  $('#view-library').scrollIntoView({block:'start'});
}
$('#all-downloads').onclick = () => viewSeries('');

function bytesLabel(size) {
  return size >= 1024**3 ? (size / 1024**3).toFixed(2) + ' GB' : Math.max(1, Math.ceil(size / 1024**2)) + ' MB';
}
function itemName(job) { return job.episode_label || job.title || 'Item ' + job.position; }
function savedItem(job) { return job.status === 'complete' && job.file_bytes > 0; }
function actionButton(label, key, action, cls = '') {
  const button = node('button', label, cls);
  button.type = 'button';
  button.dataset.focusKey = key;
  button.onclick = async () => {
    button.disabled = true;
    try { await action(); }
    catch (error) { $('#library-message').textContent = error.message; }
    finally { button.disabled = false; }
  };
  return button;
}
async function updateLibrary() {
  if (refreshPromise) await refreshPromise;
  await refresh();
}
async function markWatched(job, through = false) {
  await api(`/api/series/${job.batch_id}/watched`, 'POST', {id:job.id, watched:through || !job.watched, through});
  await updateLibrary();
}
async function removeCollection(group, watched) {
  const targets = jobs.filter(job => job.batch_id === group.id && (!watched || job.watched));
  const size = targets.reduce((n, j) => n + j.file_bytes, 0);
  const played = group.kind === 'audio' ? 'played' : 'watched';
  const what = watched ? played + (targets.length === 1 ? ' item from' : ' items from') :
    (targets.length === 1 ? 'item and the collection' : 'items and the entire collection');
  if (!targets.length || !confirm(`Delete ${targets.length} ${what} “${group.name}”?` +
      `\n\nThis permanently removes their Media Hub files${size ? ' (' + bytesLabel(size) + ')' : ''} and logs. ` +
      'Any continuous video using them will also be cleared. Files saved separately stay on your phone.')) return;
  const result = await api(`/api/series/${group.id}`, 'DELETE', {scope:watched ? 'watched' : 'all', ids:targets.map(j=>j.id)}, 60000);
  $('#library-message').textContent = `Deleted ${result.removed} ${result.removed === 1 ? 'item' : 'items'} from “${group.name}”.`;
  if (result.removed === group.total) await viewSeries('');
  else await updateLibrary();
}
function manageCollection(group) {
  const manage = document.createElement('details');
  manage.className = 'series-management'; manage.open = openSeriesDetails.has(group.id);
  const toggle = node('summary', 'Manage collection'); toggle.dataset.focusKey = group.id + ':manage';
  const controls = node('div', '', 'actions');
  manage.append(toggle, controls);
  manage.ontoggle = () => {
    if (!manage.isConnected) return;
    if (manage.open) openSeriesDetails.add(group.id); else openSeriesDetails.delete(group.id);
  };
  function add(label, action) {
    controls.append(actionButton(label, group.id + action, async () => {
      if (action === 'cancel' && !confirm('Cancel remaining downloads? Saved files stay available.')) return;
      const result = await api(`/api/series/${group.id}/${action}`, 'POST', {});
      $('#series-action-status').textContent = action === 'pause' ? 'Collection paused. Active downloads will finish.' :
        action === 'retry' ? `${result.retried} requeued · ${result.skipped} already queued or saved elsewhere` : 'Collection updated.';
      await updateLibrary();
    }));
  }
  if (group.queued || group.active) {
    add(group.paused ? 'Resume' : 'Pause', group.paused ? 'resume' : 'pause');
    add('Cancel remaining', 'cancel');
  }
  if (group.failed || group.cancelled) add('Retry failed / cancelled', 'retry');
  if (group.complete) {
    const playlist = node('a','VLC playlist / help'); playlist.href = `/vlc/series/${group.id}`;
    const save = node('a','Save ready files · ZIP'); save.href = `/api/series/${group.id}/archive`;
    controls.append(playlist, save);
  }
  if (group.automatic) {
    controls.append(actionButton('Ungroup and keep files', group.id + ':ungroup', async () => {
      if (!confirm('Show these items separately in Library? All downloads and watch marks will be kept. Any continuous video for this collection will be cleared.')) return;
      const result = await api(`/api/series/${group.id}/ungroup`, 'POST', {});
      $('#library-message').textContent = `${result.ungrouped} downloads returned to Singles.`;
      await viewSeries('');
    }));
  }
  if (group.watched) controls.append(actionButton(`Delete ${group.kind === 'audio' ? 'played' : 'watched'} (${group.watched})`, group.id + ':delete-watched', () => removeCollection(group, true), 'danger'));
  if (!group.queued && !group.active) {
    controls.append(actionButton('Delete collection', group.id + ':delete', () => removeCollection(group, false), 'danger'));
  } else manage.append(node('p', 'To delete the collection, cancel the remaining downloads or wait for them to finish.', 'hint'));
  return manage;
}

function renderSeries(groups) {
  const selected = groups.find(g => g.id === activeSeries);
  const list = selected ? [selected] : groups;
  const available = selected ? jobs.filter(savedItem) : [];
  const next = available.find(job => !job.watched);
  const signature = JSON.stringify([activeSeries, list, next?.id, available.map(j=>j.id), currentCast?.id]);
  if (signature === seriesSignature) return;
  seriesSignature = signature;
  const focusKey = document.activeElement?.dataset.focusKey;
  $('#series-section').hidden = !list.length;
  $('#series-title').hidden = !!selected;
  $('#series-title').textContent = `Collections (${list.length})`;
  $('#series-groups').replaceChildren();
  $('#view-library').classList.toggle('inside-collection', !!selected);
  $('#series-filter').hidden = !selected;
  $('#view-library .view-heading').hidden = $('.library-overview').hidden = !!selected;
  for (const group of list) {
    const card = node('article','','series-card');
    const ready = selected ? available.length : group.complete;
    const meta = node('div', '', 'collection-meta');
    meta.append(node('span', group.kind === 'audio' ? 'Audio' : 'Video'),
      node('span', `${ready} / ${group.total} ready`));
    if (group.automatic) meta.firstChild.append(node('span', 'Auto', 'auto-badge'));
    const heading = node('div', '', 'series-heading');
    heading.append(coverArt(group.name), node('h3', group.name));
    const progress = document.createElement('progress');
    progress.value = group.watched; progress.max = group.total;
    progress.setAttribute('aria-label', group.kind === 'audio' ? 'Played' : 'Watched');
    card.append(meta, heading, progress);
    const parts = [`${group.watched} of ${group.total} ${group.kind === 'audio' ? 'played' : 'watched'}`];
    if (group.active) parts.push(`${group.active} active`);
    if (group.queued) parts.push(`${group.queued} waiting`);
    if (group.failed) parts.push(`${group.failed} failed`);
    if (group.cancelled) parts.push(`${group.cancelled} cancelled`);
    if (group.paused) parts.push('Paused');
    if (selected && ready < group.complete) parts.push(`${group.complete - ready} missing`);
    card.append(node('p', parts.join(' · ')));
    const actions = node('div','','actions');
    if (!selected) {
      actions.append(actionButton('Open collection →',group.id + ':open',()=>viewSeries(group.id),'play-action'));
    }
    if (ready) {
      const start = group.watched ? (selected ? next?.id : group.next_id) || '' : '';
      const label = start ? 'Continue in VLC' : 'Play ready in VLC';
      const play = MediaHubVLC.link('series',group.id,label,false,group.name,start);
      if (selected) play.classList.add('play-action');
      actions.append(play);
    }
    card.append(actions);
    if (selected) {
      if (!currentCast && group.kind === 'video' && jobs.some((j,i) => i > 0 && savedItem(j) && savedItem(jobs[i-1]))) {
        actions.querySelector('.play-action')?.classList.remove('play-action');
        actions.prepend(actionButton('Continuous video',group.id + ':continuous',()=>openContinuous(group.id),'play-action'));
        card.append(node('p', 'For Chromecast, choose Continuous video and cast once in VLC.', 'cast-tip'));
      }
      if (next && group.watched) card.append(node('p', 'Up next · ' + itemName(next), 'next-item'));
      const manage = manageCollection(group);
      if (ready) manage.append(node('p', 'VLC doesn’t report progress here. Mark items as you finish them.', 'hint'));
      card.append(manage);
    }
    $('#series-groups').append(card);
  }
  if (focusKey) [...document.querySelectorAll('[data-focus-key]')].find(el => el.dataset.focusKey === focusKey)?.focus({preventScroll:true});
}

function openSourceDialog(job){
  replacingJob=job;$('#replacement-url').value=job.url;
  $('#replacement-backups').value=JSON.parse(job.backups||'[]').join('\n');
  $('#replacement-browser').checked=job.mode==='browser';$('#replace-source-status').textContent='';$('#source-dialog').showModal();
}
$('#close-source').onclick=()=>$('#source-dialog').close();
$('#replace-source-form').onsubmit=async event=>{
  event.preventDefault();const button=event.submitter;button.disabled=true;
  try{await api(`/api/jobs/${replacingJob.id}/source`,'POST',{url:$('#replacement-url').value,
    backups:$('#replacement-backups').value.split('\n').map(line=>line.trim()).filter(Boolean),mode:$('#replacement-browser').checked?'browser':'auto'});
    $('#source-dialog').close();if(refreshPromise)await refreshPromise;await refresh();}
  catch(error){$('#replace-source-status').textContent=error.message;}finally{button.disabled=false;}
};
async function loadSources(){
  try{
    sourceBookmarks=(await api('/api/sources')).sources;$('#saved-sources').replaceChildren();
    for(const entry of sourceBookmarks){
      const row=node('div','','source-row'),link=node('a',entry.name);link.href=entry.url;link.target='_blank';link.rel='noopener noreferrer';row.append(link);
      const use=node('button','Use preferences');use.onclick=()=>{
        $('#browser-mode').checked=$('#series-browser').checked=entry.mode==='browser';$('#series-page').value=entry.url;setBatchContext(false);invalidatePreview();
        $('#source-status').textContent=$('#series-status').textContent=`Using ${entry.name} preferences. Paste links, or find them on the saved page.`;
        $('#series-import').open=$('#series-link-options').open=true;showView('add', {scroll:false});$('#series-import').scrollIntoView({block:'start'});$('#series-page').focus({preventScroll:true});
      };row.append(use);
      const remove=node('button','Remove');remove.onclick=async()=>{try{await api(`/api/sources/${entry.id}`,'DELETE');await loadSources();}catch(error){$('#source-status').textContent=error.message;}};row.append(remove);$('#saved-sources').append(row);
    }
  }catch(error){$('#source-status').textContent=error.message;}
}
$('#source-form').onsubmit=async event=>{
  event.preventDefault();const button=event.submitter;button.disabled=true;
  try{await api('/api/sources','POST',{name:$('#source-name').value,url:$('#source-url').value,mode:$('#source-browser').checked?'browser':'auto'});
    $('#source-name').value=$('#source-url').value='';$('#source-status').textContent='Source saved.';await loadSources();}
  catch(error){$('#source-status').textContent=error.message;}finally{button.disabled=false;}
};
$('#url').addEventListener('change',()=>{
  try{const host=new URL($('#url').value.trim()).hostname;const entry=sourceBookmarks.find(item=>new URL(item.url).hostname===host);if(entry)$('#browser-mode').checked=entry.mode==='browser';}catch{}
});
loadSources();

function openContinuous(id) {
  // Keep the exact choices shown to the user even if downloads finish while the dialog is open.
  const snapshot = jobs.filter(job => job.batch_id === id);
  const first = $('#continuous-first'), last = $('#continuous-last'), form = $('#continuous-form');
  const starts = snapshot.map((item, i) => i).filter(i => savedItem(snapshot[i]) && snapshot[i+1] && savedItem(snapshot[i+1]));
  if (!starts.length) return;
  first.replaceChildren(...starts.map(i => new Option(itemName(snapshot[i]), i)));
  const next = snapshot.findIndex(job => savedItem(job) && !job.watched);
  first.value = starts.includes(next) ? next : starts[0];
  const selection = () => snapshot.slice(Number(first.value), Number(last.value) + 1);
  const track = $('#continuous-track');
  function estimate() {
    const range = selection();
    const preferred = track.value;
    track.replaceChildren(new Option('Keep selectable tracks · Original quality', ''));
    const count = Math.min(...range.map(item => item.subtitle_status === 'unknown' ? 1 : item.subtitle_count || 0));
    for (let index = 0; index < count; ++index) {
      const languages = range.map(item => {
        const codes = subtitleCodes(item);
        return codes.length === item.subtitle_count ? codes[index] : '';
      });
      const language = languages[0] && languages.every(code => code === languages[0]) ? subtitleName(languages[0]) : '';
      track.add(new Option('Draw track ' + (index + 1) + (language ? ' · ' + language : ''), index));
    }
    if (preferred && Number(preferred) < count) track.value = preferred;
    track.disabled = !count;
    const size = range.reduce((n, item) => n + item.file_bytes, 0);
    const enough = freeBytes >= size * 1.05 + 256 * 1024**2;
    $('#continuous-size').textContent = `${range.length} videos · ${bytesLabel(size)} before processing · ${bytesLabel(freeBytes)} free`;
    $('#continuous-error').textContent = enough ? '' : 'Choose fewer videos. Media Hub keeps space free for downloads.';
    form.querySelector('button').disabled = !enough;
  }
  first.onchange = () => {
    last.replaceChildren();
    for (let i = Number(first.value) + 1; i < snapshot.length && savedItem(snapshot[i]); ++i) {
      last.add(new Option(itemName(snapshot[i]), i));
    }
    last.selectedIndex = last.length - 1;
    estimate();
  };
  last.onchange = estimate;
  track.replaceChildren();
  first.onchange();
  form.onsubmit = async event => {
    event.preventDefault();
    const button = event.submitter; button.disabled = true;
    try {
      currentCast = await api(`/api/series/${id}/continuous`, 'POST', {
        ids:selection().map(j=>j.id), track:track.value === '' ? null : Number(track.value)
      });
      $('#continuous-dialog').close();
      renderContinuous();
      await updateLibrary();
      $('#continuous-status').scrollIntoView({block:'start'});
    } catch (error) { $('#continuous-error').textContent = error.message; }
    finally { button.disabled = false; }
  };
  $('#continuous-dialog').showModal();
}
$('#close-continuous').onclick = () => $('#continuous-dialog').close();

let castSignature = '';
function renderContinuous() {
  const box = $('#continuous-status'), state = currentCast;
  const signature = JSON.stringify(state);
  if (signature === castSignature) return;
  castSignature = signature;
  box.hidden = !state; box.replaceChildren();
  if (!state) return;
  const name = seriesGroups.find(g=>g.id === state.collection)?.name || 'Continuous video';
  const drawn = state.track != null;
  const title = state.count === 1 ? state.title || state.first || 'Video' : `${name} · ${state.first} – ${state.last}`;
  box.append(node('h3', title));
  const actions = node('div', '', 'actions');
  if (state.state === 'ready') {
    const description = drawn ? 'Temporary MP4 with visible subtitles' : `${state.count} videos in one MP4`;
    box.append(node('p', `${description} · ${bytesLabel(state.bytes)}. In VLC, tap Cast and choose your Chromecast. Keep Termux running. Clear this copy after watching.`));
  } else if (state.state === 'preparing') {
    const activity = drawn ? 'Drawing subtitles for casting' : `Preparing ${state.count} videos for VLC`;
    box.append(node('p', `${activity} · ${state.progress}%`));
    if (drawn) {
      let hint = 'Play now in VLC will appear when the first few seconds are ready.';
      if (state.playable) hint = 'Start from the beginning and tap Cast in VLC. Playback may pause if it catches up. Reopen when ready to seek.';
      // The updater can refresh static files before a running service restarts.
      if (state.playable === undefined) hint = 'This copy needs to finish first. Restart Media Hub when idle to enable early playback for new copies.';
      box.append(node('p', hint, 'hint'));
    }
  } else box.append(node('p',state.error));
  if (state.state === 'ready' || state.playable) {
    const launch = MediaHubVLC.link('continuous',state.id,state.state === 'ready' ? 'Open in VLC' : 'Play now in VLC',false,title);
    launch.classList.add('play-action');
    const help = node('a','Copy link / help'); help.href = '/vlc/continuous/' + state.id;
    actions.append(launch,help);
  }
  const label = state.state === 'preparing' ? 'Cancel preparation' : state.state === 'ready' ? 'Clear temporary copy' : 'Dismiss';
  actions.append(actionButton(label, state.id + ':clear', async () => {
    if ((state.state === 'ready' || state.playable) && !confirm('Clear the temporary video? This can interrupt playback. Your original files will stay in Library.')) return;
    await api('/api/continuous/' + state.id, 'DELETE');
    await updateLibrary();
  }));
  box.append(actions);
}
