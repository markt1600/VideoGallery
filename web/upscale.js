'use strict';
const upscaleSelection=new Set();
let upscaleState=null;

function upscaleSelectMarkup(video) {
    if(video.is_upscaled)return '<span class="upscale-badge">1080p Upscale</span>';
    const state=video.upscale_status;
    if(['queued','running','paused'].includes(state))return `<span class="small muted">Upscale ${escapeHTML(state)}</span>`;
    return `<label class="upscale-select"><input type="checkbox" data-upscale-video="${video.id}" ${upscaleSelection.has(video.id)?'checked':''}> Select for upscale${state==='done'?' · copy saved':''}</label>`;
}

function bindUpscaleSelection() {
    document.querySelectorAll('[data-upscale-video]').forEach(box=>{
        box.onchange=()=>{
            const id=+box.dataset.upscaleVideo;
            if(box.checked)upscaleSelection.add(id);else upscaleSelection.delete(id);
            document.querySelectorAll(`[data-upscale-video="${id}"]`).forEach(other=>other.checked=box.checked);
            updateUpscaleSelection();
        };
    });
    updateUpscaleSelection();
}

function updateUpscaleSelection() {
    document.querySelectorAll('.upscale-selected-count').forEach(e=>e.textContent=`${upscaleSelection.size} selected`);
    document.querySelectorAll('.upscale-selected').forEach(e=>e.disabled=!upscaleSelection.size);
}

async function queueSelectedUpscales() {
    if(!upscaleSelection.size)return;
    const result=await api('upscale',{video_ids:[...upscaleSelection]});
    upscaleSelection.clear();updateUpscaleSelection();
    toast(`${result.queued.length} video${result.queued.length===1?'':'s'} queued for 1080p upscaling.${result.already_queued_or_upscaled.length?' Existing jobs/copies skipped.':''}`);
    await refreshUpscaleStatus();await load();
}

function renderUpscaleQueue() {
    if(!upscaleState)return;
    const data=upscaleState;
    $('#upscale-pause').textContent=data.paused?'Resume upscaling':'Pause upscaling';
    $('#upscale-message').textContent=!data.ready?'Local SeedVR2 models are unavailable.':data.paused?'Upscaling paused. Running chunks finish and are saved before GPU memory is released.':data.message;
    $('#upscale-job-list').innerHTML=data.jobs.map(j=>`<article class="upscale-job"><div class="panel-heading"><h3>${escapeHTML(j.title)}</h3><span class="upscale-badge">${escapeHTML(j.status)}${j.gpu!==null?' · GPU '+j.gpu:''}</span></div><progress max="1" value="${j.progress}"></progress><p class="small muted">${escapeHTML(j.message)} · ${Math.round(j.progress*100)}%</p>${j.error?`<p class="error small">${escapeHTML(j.error)}</p>`:''}<p class="small muted upscale-output">${escapeHTML(j.output_path)}</p><div>${['queued','running','paused'].includes(j.status)?`<button data-cancel-upscale="${j.id}">Cancel</button>`:''}${['error','cancelled'].includes(j.status)?`<button data-retry-upscale="${j.id}">Retry saved job</button>`:''}${j.status==='done'&&j.output_video_id?`<button data-play-upscale="${j.output_video_id}" class="primary">Play upscaled video</button>`:''}</div></article>`).join('')||empty('Choose videos to enhance','Select videos in your filtered library or a playlist, then choose Upscale selected.');
    document.querySelectorAll('[data-cancel-upscale]').forEach(b=>b.onclick=action(async()=>{await api('upscale/control',{cancel:+b.dataset.cancelUpscale});await refreshUpscaleStatus();}));
    document.querySelectorAll('[data-retry-upscale]').forEach(b=>b.onclick=action(async()=>{await api('upscale/control',{retry:+b.dataset.retryUpscale});await refreshUpscaleStatus();}));
    document.querySelectorAll('[data-play-upscale]').forEach(b=>b.onclick=action(()=>openVideo(+b.dataset.playUpscale)));
}

async function refreshUpscaleStatus() {
    upscaleState=await api('upscale');
    const active=upscaleState.jobs.filter(j=>['queued','running','paused'].includes(j.status)).length;
    $('#upscale-count').textContent=active;
    if(view==='upscale')renderUpscaleQueue();
}

document.querySelectorAll('.upscale-selected').forEach(b=>b.onclick=action(queueSelectedUpscales));
document.querySelectorAll('.upscale-select-visible').forEach(b=>b.onclick=()=>{
    document.querySelectorAll(`#${view==='playlists'?'playlists':'video'}-view [data-upscale-video]`).forEach(box=>{box.checked=true;upscaleSelection.add(+box.dataset.upscaleVideo);});
    updateUpscaleSelection();
});
document.querySelectorAll('.upscale-clear').forEach(b=>b.onclick=()=>{upscaleSelection.clear();document.querySelectorAll('[data-upscale-video]').forEach(box=>box.checked=false);updateUpscaleSelection();});
$('#upscaled-filter').onchange=()=>{offset=0;load().catch(e=>toast(e.message));};
$('#upscale-pause').onclick=action(async()=>{await api('upscale/control',{paused:!upscaleState?.paused});await refreshUpscaleStatus();});
refreshUpscaleStatus().catch(e=>toast(e.message));
setInterval(()=>refreshUpscaleStatus().catch(()=>{}),4000);
