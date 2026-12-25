'use strict';
let animeJob = null, animePoll = 0, animeProviders = [], animeBusy = false, animeOpening = false;
let animeRenderKey='', selectedSource='';
const animeChoices=new Map();
function animePreferences() {
  try { localStorage.setItem('mediahub-anime', JSON.stringify({query:$('#anime-query').value,
    source:selectedSource,language:$('#anime-language').value,unknown:$('#anime-unknown').checked,job:animeJob?.id})); } catch {}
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
    for (const version of group.versions) {
      const row=node('div','','anime-version');
      const tracks = version.languages.map(lang => (lang==='sub'?'Sub':'Dub') +
        (version.counts?.[lang] ? ' ' + version.counts[lang] : ''));
      row.append(node('strong',version.source_name),node('span',tracks.join(' · ') || 'Unlabelled','anime-language'));
      if (version.shared) row.append(node('span','Shared episode links · Check audio before queuing.','shared-track'));
      const choice=document.createElement('select');choice.setAttribute('aria-label',`Language for ${group.title} on ${version.source_name}`);
      const choices=!version.shared && version.languages.length?version.languages:['all'];
      for (const value of choices) {const option=node('option',value==='all'?'Review language':value==='sub'?'Sub':'Dub');option.value=value;choice.append(option);}
      const choiceKey=version.source_id+version.url;
      if(choices.includes(animeChoices.get(choiceKey)))choice.value=animeChoices.get(choiceKey);
      if(choices.includes(language)){choice.value=language;choice.disabled=true;}
      choice.onchange=()=>animeChoices.set(choiceKey,choice.value);
      const actions = node('div', '', 'anime-actions');
      if(choices.length>1)actions.append(choice);
      const button=node('button','Find episodes','secondary');button.type='button';button.disabled=animeOpening;
      button.onclick=async()=>{
        if(animeOpening)return;animeOpening=true;
        for(const b of document.querySelectorAll('#anime-results button'))b.disabled=true;
        try{await animeEpisodes(version.episodes_url || version.url,group.title,choice.value);}finally{animeOpening=false;animeRenderKey='';renderAnime();}
      };
      actions.append(button,animeLink(version.url,'Open source'));
      row.append(actions);card.append(row);
    }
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
async function pollAnime(id, sequence) {
  try {
    const value=await api(`/api/anime/search/${id}`);
    if(sequence!==animePoll)return;
    animeJob=value;animeRunning(!value.done);renderAnime();animePreferences();
    if(!value.done)setTimeout(()=>pollAnime(id,sequence),1000);
  }catch(error){if(sequence===animePoll){animeRunning(false);$('#anime-status').textContent=error.message;
    $('#anime-cancel').hidden=!animeJob||animeJob.done;$('#anime-refresh').hidden=false;}}
}
async function searchAnime(fresh=false) {
  if(animeBusy)return;const sequence=++animePoll;animeRunning(true);$('#anime-cancel').hidden=true;animeChoices.clear();$('#anime-status').textContent='Starting source searches…';
  try{animeJob=await api('/api/anime/search','POST',{query:$('#anime-query').value,source_id:selectedSource,fresh});
    renderAnime();animePreferences();await pollAnime(animeJob.id,sequence);
  }catch(error){animeRunning(false);$('#anime-status').textContent=error.message;}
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
  if(!animeJob)return;$('#anime-cancel').disabled=true;
  try{await api(`/api/anime/search/${animeJob.id}/cancel`,'POST',{});$('#anime-status').textContent='Stopping source searches…';pollAnime(animeJob.id,++animePoll);}
  catch(error){$('#anime-status').textContent=error.message;}finally{$('#anime-cancel').disabled=false;}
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
    animeProviders=(await api('/api/anime/sources')).sources;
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
