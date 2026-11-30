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
    $('#series-status').textContent=result.existing?'This group was already queued.':`${result.added} ${animeBatch?'episodes':'items'} queued; ${result.skipped} already queued or saved.`;
    if(token===episodeToken){episodeDraft=[];episodeToken='';$('#series-preview').hidden=true;$('#series-name').value='';setBatchContext(false);}
    $('#library-message').textContent=$('#series-status').textContent;
    await viewSeries(result.id);
  }catch(error){$('#series-status').textContent=error.message;}
  finally{queueingSeries=false;episodeCount();}
};

async function viewSeries(id){
  showView('library', {scroll:false});
  activeSeries=id;previous='';filter='all';$('#search').value='';$('#source-filter').value='all';$('#media-filter').value='all';
  for(const button of document.querySelectorAll('[data-filter]'))button.setAttribute('aria-pressed',String(button.dataset.filter==='all'));
  if(refreshPromise)await refreshPromise;await refresh();$('.collection-heading').scrollIntoView({block:'start'});
}
$('#all-downloads').onclick=()=>viewSeries('');
function renderSeries(groups){
  const signature=JSON.stringify(groups);if(signature===seriesSignature)return;seriesSignature=signature;
  const focusKey=document.activeElement?.dataset.focusKey;
  $('#series-section').hidden=!groups.length;$('#series-groups').replaceChildren();
  for(const group of groups){
    const card=node('article','','series-card');card.append(node('h3',group.name));
    card.append(node('p',`${group.complete}/${group.total} ready${group.queued?` · ${group.queued} waiting`:''}${group.active?` · ${group.active} active`:''}${group.failed?` · ${group.failed} failed`:''}${group.cancelled?` · ${group.cancelled} cancelled`:''}${group.paused?' · Paused':''}`));
    const actions=node('div','','actions');
    if(group.complete){const vlc=MediaHubVLC.link('series',group.id,'Play ready in VLC',false,group.name);vlc.classList.add('play-action');actions.append(vlc);}
    const view=node('button','View items');view.onclick=()=>viewSeries(group.id);actions.append(view);
    const manage=document.createElement('details');manage.className='series-management';manage.open=openSeriesDetails.has(group.id);
    const toggle=node('summary','Manage group');toggle.dataset.focusKey=group.id+':manage';manage.append(toggle);
    const management=node('div','','actions');manage.append(management);
    manage.ontoggle=()=>{if(!manage.isConnected)return;if(manage.open)openSeriesDetails.add(group.id);else openSeriesDetails.delete(group.id);};
    for(const [label,action] of [[group.paused?'Resume':'Pause',group.paused?'resume':'pause'],['Retry failed / cancelled','retry'],['Cancel remaining','cancel']]){
      if(action==='retry'&&!group.failed&&!group.cancelled)continue;
      if(action==='cancel'&&!group.queued&&!group.active)continue;
      const button=node('button',label);button.dataset.focusKey=group.id+action;
      button.onclick=async()=>{
        if(action==='cancel'&&!confirm('Cancel the remaining downloads in this group? Saved files stay available.'))return;
        button.disabled=true;
        try{const result=await api(`/api/series/${group.id}/${action}`,'POST',{});$('#series-action-status').textContent=action==='pause'?'Group paused. The current download will finish.':action==='retry'?`${result.retried} items requeued; ${result.skipped} already queued or saved elsewhere.`:'Group updated.';if(refreshPromise)await refreshPromise;await refresh();}
        catch(error){$('#series-action-status').textContent=error.message;}
        finally{button.disabled=false;}
      };management.append(button);
    }
    if(group.complete){
      const playlist=node('a','VLC playlist / help');playlist.href=`/vlc/series/${group.id}`;management.append(playlist);
      const save=node('a',`Save ${group.complete} ready file(s) · ZIP`);save.href=`/api/series/${group.id}/archive`;management.append(save);
    }
    card.append(actions,manage);$('#series-groups').append(card);
  }
  if(focusKey)[...document.querySelectorAll('[data-focus-key]')].find(el=>el.dataset.focusKey===focusKey)?.focus({preventScroll:true});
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
