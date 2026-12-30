'use strict';
let animeJob = null, animePoll = 0, animeProviders = [], animeBusy = false, animeOpening = false;
let animeRenderKey='', selectedSource='', animeInstance='', animeStarting='';
const animeReconnectDelays = [2000, 4000, 8000];
const animeChoices=new Map();
const chosenVersions = new Map();
function animePreferences() {
  try { localStorage.setItem('mediahub-anime', JSON.stringify({query:$('#anime-query').value,
    source:selectedSource,language:$('#anime-language').value,unknown:$('#anime-unknown').checked,job:animeJob?.id || animeStarting || undefined})); } catch {}
}
function animeLink(url, label) {
  const link=node('a',label);link.append(icon('external'));link.href=url;link.target='_blank';link.rel='noopener noreferrer';return link;
}
function renderAnime() {
  const language=$('#anime-language').value, unknown=$('#anime-unknown').checked;
  $('#anime-show-unknown').hidden = language === 'all';
  if (!animeJob) return;
  const key=JSON.stringify([animeJob,language,unknown,animeOpening]);
  if(key===animeRenderKey)return;animeRenderKey=key;
  const visible=(animeJob.groups||[]).map(group=>({...group,versions:group.versions.filter(v=>
    language==='all'||v.languages.includes(language)||(!v.languages.length&&unknown))})).filter(g=>g.versions.length);
  const finished=animeJob.sources.filter(s=>['ok','partial','empty','error'].includes(s.status)).length;
  const failed=animeJob.sources.filter(s=>s.status==='error').length;
  const retrying=animeJob.sources.filter(s=>s.retries && ['retrying','searching'].includes(s.status));
  const unavailable = animeJob.done && failed > 0 && failed === animeJob.sources.length;
  const title = '“' + animeJob.query + '”';
  const count = visible.length + (visible.length === 1 ? ' matching title' : ' matching titles');
  const summary = animeJob.cancelled ? 'Search stopped for ' + title :
    unavailable ? 'Could not search for ' + title :
    !animeJob.done && !visible.length ? 'Searching for ' + title + '…' :
    count + ' for ' + title + (animeJob.done ? ' · Finished' : ' · Searching…');
  $('#anime-status').textContent = summary +
    (retrying.length ? ' · ' + (retrying.length === 1 ? 'Retry ' + retrying[0].retries + ' of 3' : 'Retrying ' + retrying.length + ' sources') : '') +
    (failed && !unavailable ? ' · ' + failed + (failed===1?' source':' sources') + ' unavailable' : '') +
    (animeJob.cached?' · Recent results':'') + (animeJob.notice?' · '+animeJob.notice:'');
  $('#anime-results').setAttribute('aria-busy',String(!animeJob.done));
  const details = $('#anime-progress-details');
  details.hidden = false;
  if (animeJob.done && failed && !visible.length) details.open = true;
  $('#anime-progress-summary').textContent=`· ${finished}/${animeJob.sources.length} checked${failed?` · ${failed} unavailable`:''}`;
  $('#anime-source-status').replaceChildren();
  for (const entry of animeJob.sources) {
    const row=node('div','','anime-source-state');
    const stateLabels={waiting:'Waiting',retrying:'Retry '+entry.retries+' of 3 queued',searching:entry.retries?'Retry '+entry.retries+' of 3…':'Searching…',empty:'No matches',error:'Unavailable',cancelled:'Cancelled'};
    row.append(node('strong',entry.name),node('span',['ok','partial'].includes(entry.status)?`${entry.results.length} ${entry.results.length === 1?'result':'results'}${entry.status==='partial'?' · partial':''}`:stateLabels[entry.status]||entry.status));
    if(entry.message)row.append(node('span',entry.message,'hint'));
    row.append(animeLink(entry.url,'Open search'));$('#anime-source-status').append(row);
  }
  $('#anime-results').replaceChildren();
  for (const group of visible) {
    const card=node('article','','anime-card');
    const heading=node('div','','anime-card-heading');
    heading.append(coverArt(group.title), node('h3',group.title));
    card.append(heading);
    const row = node('div','','anime-version');
    const trackLabel = version => version.languages.map(lang => (lang === 'sub' ? 'Sub' : 'Dub') +
      (version.counts?.[lang] ? ' ' + version.counts[lang] : '')).join(' · ') || 'Unlabelled';
    const versions = group.versions;
    const versionKey = v => JSON.stringify([v.source_id, v.url, v.languages]);
    const picker = document.createElement('select');
    if (versions.length > 1) {
      picker.setAttribute('aria-label','Source and version for ' + group.title);
      for (const [index, version] of versions.entries()) {
        picker.add(new Option(version.source_name + ' · ' + trackLabel(version), index));
        if (chosenVersions.get(group.title) === versionKey(version)) picker.value = String(index);
      }
      card.append(picker);
    }
    function showVersion() {
      const version = versions[Number(picker.value)];
      row.replaceChildren();
      if (versions.length === 1) row.append(node('strong',version.source_name));
      const tracks = node('span',trackLabel(version),'anime-language');
      if (versions.length > 1 && !version.shared) tracks.classList.add('sr-only');
      row.append(tracks);
      if (version.shared) row.append(node('span','Shared links. Check the audio before queuing.','shared-track'));
      const choice = document.createElement('select');
      choice.setAttribute('aria-label','Language for ' + group.title + ' on ' + version.source_name);
      const choices = !version.shared && version.languages.length ? version.languages : ['all'];
      for (const value of choices) choice.add(new Option(value==='all' ? 'Review language' : value==='sub' ? 'Sub' : 'Dub',value));
      const choiceKey = version.source_id + version.url;
      if (choices.includes(animeChoices.get(choiceKey))) choice.value = animeChoices.get(choiceKey);
      if (choices.includes(language)) { choice.value=language; choice.disabled=true; }
      choice.onchange = () => animeChoices.set(choiceKey,choice.value);
      const actions = node('div','','anime-actions');
      if (choices.length > 1) actions.append(choice);
      const button = node('button','Find episodes','primary');
      button.type = 'button';
      button.disabled = animeOpening;
      button.setAttribute('aria-label','Find episodes of ' + group.title + ' on ' + version.source_name);
      button.onclick = async () => {
        if (animeOpening) return;
        animeOpening = true;
        for (const b of document.querySelectorAll('#anime-results button')) b.disabled = true;
        try { await animeEpisodes(version.episodes_url || version.url,group.title,choice.value); }
        finally { animeOpening = false; animeRenderKey = ''; renderAnime(); }
      };
      actions.append(button,animeLink(version.url,'Open source'));
      row.append(actions);
    }
    picker.onchange = () => {
      chosenVersions.set(group.title, versionKey(versions[Number(picker.value)]));
      showVersion();
    };
    showVersion();
    card.append(row);
    $('#anime-results').append(card);
  }
  if (animeJob.done && !visible.length) {
    const filtered = animeJob.groups?.length > 0;
    const message = filtered ? 'Your language filter hides all matches.' :
      animeJob.cancelled ? 'Search stopped.' :
      unavailable ? '' : failed ? 'No titles found on the sources that responded.' :
      'No titles found. Check the spelling or try another source.';
    const empty = node('div', '', 'anime-empty');
    if (message) empty.append(node('p',message,'hint'));
    if (failed && !animeJob.cancelled) {
      const retry=node('button','Retry search','secondary');
      retry.type='button';
      retry.onclick=()=>searchAnime(true);
      empty.append(retry);
    }
    if (filtered) {
      const all=node('button','Show all languages','secondary');
      all.type='button';
      all.onclick=()=>{$('#anime-language').value='all';animePreferences();renderAnime();};
      empty.append(all);
    }
    $('#anime-results').append(empty);
  }
  $('#anime-refresh').hidden=!animeJob.done || (failed > 0 && !visible.length && !animeJob.cancelled);
}
function animeRunning(value) {
  animeBusy=value;$('#anime-source').disabled=value;$('#anime-submit').disabled=$('#anime-refresh').disabled=value;$('#anime-cancel').hidden=!value;
}
// Retry local connectivity separately from the source's own retry budget.
// Only replay a search POST if this server can recover it by request ID.
async function animeRequest(sequence, path, payload) {
  for (let attempt=0; sequence===animePoll; attempt++) {
    try {
      return await api(path, payload ? 'POST' : 'GET', payload, 6000);
    } catch (error) {
      if (sequence!==animePoll) return;
      if (!error.connection || (payload && !payload.request_id) || attempt===animeReconnectDelays.length) throw error;
      $('#anime-status').textContent='Reconnecting to Media Hub · Retry '+(attempt+1)+' of 3…';
      animeRenderKey='';
      await new Promise(resolve=>setTimeout(resolve,animeReconnectDelays[attempt]));
    }
  }
}
function animeInterrupted(error, submission) {
  animeRunning(false);
  animeStarting='';
  $('#anime-results').setAttribute('aria-busy','false');
  $('#anime-status').textContent=error.message;
  $('#anime-refresh').hidden=true;
  if (error.restarted || error.status===404) {
    animeJob=null;
    animePreferences();
    loadAnimeSources();
  }
  if (!error.connection) return;
  const resume=animeJob && !animeJob.done && animeJob.id;
  const actions=node('div','','anime-empty');
  const retry=node('button',resume?'Reconnect to search':'Retry search','secondary');
  retry.type='button';
  retry.onclick=()=>{
    if (animeBusy) return;
    actions.remove();
    if (resume) {
      animeRunning(true);
      animeRenderKey='';
      pollAnime(resume,++animePoll);
    } else searchAnime(true,submission);
  };
  actions.append(retry);
  if (submission) {
    for (const source of animeProviders.filter(p=>p.enabled && (!submission.source_id || submission.source_id===p.id))) {
      try {
        const url=new URL(source.search_url.replace('{query}',encodeURIComponent(submission.query.trim())));
        if (['https:','http:'].includes(url.protocol) && !url.username && !url.password) {
          const link=animeLink(url.href,'Open '+source.name);
          actions.append(link);
        }
      } catch { /* An invalid saved address is never a fallback link. */ }
    }
  }
  $('#anime-results').prepend(actions);
}
async function pollAnime(id, sequence) {
  if (sequence!==animePoll) return;
  try {
    const value=await animeRequest(sequence,'/api/anime/search/'+id);
    if(sequence!==animePoll)return;
    animeJob=value;animeRunning(!value.done);renderAnime();animePreferences();
    if(!value.done)setTimeout(()=>pollAnime(id,sequence),1000);
  } catch(error) {
    if(sequence===animePoll)animeInterrupted(error);
  }
}
async function searchAnime(fresh=false,previousRequest=null) {
  if(animeBusy)return;
  const sequence=++animePoll;
  const query=$('#anime-query').value;
  const reuse=previousRequest?.request_id && previousRequest.query===query &&
    previousRequest.source_id===selectedSource && previousRequest.search_instance===animeInstance;
  const payload=reuse ? previousRequest : {query,source_id:selectedSource,fresh};
  if (!reuse && animeInstance && crypto.randomUUID) {
    payload.request_id=crypto.randomUUID().replaceAll('-','');
    payload.search_instance=animeInstance;
  }
  animeStarting=payload.request_id || '';
  animeJob=null;animeRenderKey='';animeChoices.clear();chosenVersions.clear();animeRunning(true);animePreferences();
  $('#anime-cancel').hidden=!animeStarting;
  $('#anime-results').replaceChildren();
  $('#anime-results').setAttribute('aria-busy','true');
  $('#anime-progress-details').hidden=$('#anime-refresh').hidden=true;
  $('#anime-progress-details').open=false;
  $('#anime-status').textContent='Starting source searches…';
  try {
    const value=await animeRequest(sequence,'/api/anime/search',payload);
    if (sequence!==animePoll) return;
    animeStarting='';animeJob=value;
    animeRunning(!value.done);renderAnime();animePreferences();
    if (!value.done) await pollAnime(value.id,sequence);
  } catch(error) {
    if (sequence===animePoll) animeInterrupted(error,payload);
  }
}
$('#anime-form').onsubmit=event=>{event.preventDefault();searchAnime();};
$('#anime-source').onchange=()=>{
  selectedSource=$('#anime-source').value;
  animeJob=null; animeRenderKey=''; animePoll++;
  $('#anime-progress-details').hidden=$('#anime-refresh').hidden=true;
  $('#anime-status').textContent='';
  $('#anime-results').replaceChildren();
  animePreferences();
};
$('#anime-refresh').onclick=()=>searchAnime(true);
$('#anime-cancel').onclick=async()=>{
  const id=animeJob?.id || animeStarting;
  if(!id)return;
  const sequence=++animePoll;
  animeStarting='';
  $('#anime-cancel').disabled=true;
  $('#anime-status').textContent='Stopping source searches…';
  try {
    const result=await api('/api/anime/search/'+id+'/cancel','POST',{},5000);
    if (sequence!==animePoll) return;
    if (result.ok) await pollAnime(id,sequence);
    else {
      animeRunning(false);
      $('#anime-results').setAttribute('aria-busy','false');
      $('#anime-status').textContent='Search stopped.';
    }
  } catch(error) {
    if (sequence===animePoll) {
      animeRunning(false);
      $('#anime-results').setAttribute('aria-busy','false');
      $('#anime-status').textContent=error.connection?'Reconnection stopped. Media Hub could not confirm cancellation.':error.message;
    }
  } finally {$('#anime-cancel').disabled=false;}
};
for(const id of ['#anime-language','#anime-unknown'])$(id).onchange=()=>{animePreferences();renderAnime();};

function clearAnimeSource(){ $('#anime-source-form').reset();$('#anime-source-id').value=''; }
$('#anime-source-reset').onclick=clearAnimeSource;
function fillSource(entry) {
  $('#anime-source-id').value=entry.id || '';
  $('#anime-source-name').value=entry.name;
  $('#anime-source-url').value=entry.search_url;
  $('#anime-source-profile').value=entry.profile;
  $('#anime-source-enabled').checked=entry.enabled;
  $('#anime-source-name').focus();
}
function chiaSource() {
  return animeProviders.find(source=>source.profile==='chia' &&
    ['chia-anime.su','www.chia-anime.su'].includes(new URL(source.search_url).hostname));
}
$('#anime-chia').onclick=()=>fillSource(chiaSource() || {
  name:'Chia Anime',search_url:'https://chia-anime.su/browse?keyword={query}',profile:'chia',enabled:true
});
async function loadAnimeSources() {
  try {
    const settings=await api('/api/anime/sources');
    animeProviders=settings.sources;
    animeInstance=settings.search_instance || '';
    const picker=$('#anime-source');
    picker.replaceChildren(new Option('All enabled sources',''));
    for (const source of animeProviders.filter(s=>s.enabled)) picker.add(new Option(source.name,source.id));
    if (![...picker.options].some(o=>o.value===selectedSource)) selectedSource='';
    picker.value=selectedSource;
    $('#anime-submit').disabled=animeBusy;
    $('#anime-chia').textContent=chiaSource()?'Edit Chia Anime':'Set up Chia Anime';
    $('#anime-source-count').textContent=`· ${animeProviders.filter(s=>s.enabled).length} enabled`;
    $('#anime-providers').replaceChildren();
    for(const entry of animeProviders) {
      const row=node('div','','source-row'),label=node('label','','choice'),check=document.createElement('input');
      check.type='checkbox';check.checked=entry.enabled;label.append(check,node('span',entry.name));
      check.onchange=async()=>{check.disabled=true;try{await api(`/api/anime/sources/${entry.id}`,'PUT',{...entry,enabled:check.checked});await loadAnimeSources();}
        catch(error){check.checked=entry.enabled;$('#anime-provider-message').textContent=error.message;}finally{check.disabled=false;}};
      const edit=node('button','Edit','secondary');edit.type='button';edit.onclick=()=>fillSource(entry);
      const remove=node('button','Remove','secondary');remove.type='button';remove.onclick=async()=>{
        if (!confirm('Remove this search source? Existing downloads will stay in Library.')) return;
        try{await api(`/api/anime/sources/${entry.id}`,'DELETE');await loadAnimeSources();}catch(error){$('#anime-provider-message').textContent=error.message;}
      };
      row.append(label,edit,remove);$('#anime-providers').append(row);
    }
  }catch(error){$('#anime-status').textContent=error.message;$('#anime-submit').disabled=animeBusy;}
}
$('#anime-source-form').onsubmit=async event=>{
  event.preventDefault();const button=event.submitter;button.disabled=true;
  const id=$('#anime-source-id').value;
  try{await api('/api/anime/sources'+(id?'/'+id:''),id?'PUT':'POST',{
    name:$('#anime-source-name').value,search_url:$('#anime-source-url').value,
    profile:$('#anime-source-profile').value,enabled:$('#anime-source-enabled').checked});
    clearAnimeSource();$('#anime-provider-message').textContent='Source saved. Your next search will use these settings.';await loadAnimeSources();
  }catch(error){$('#anime-provider-message').textContent=error.message;}finally{button.disabled=false;}
};
try {
  const saved=JSON.parse(localStorage.getItem('mediahub-anime')||'{}');
  if (typeof saved.source==='string') selectedSource=saved.source;
  $('#anime-query').value=typeof saved.query==='string'?saved.query:'';
  if(['all','sub','dub'].includes(saved.language))$('#anime-language').value=saved.language;
  $('#anime-unknown').checked=saved.unknown===true;
  if(/^[a-f0-9]{32}$/.test(saved.job||''))pollAnime(saved.job,++animePoll);
}catch{}
renderAnime();
loadAnimeSources();
