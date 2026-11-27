'use strict';
let selectedPlaylist = null, playlistData = null, playbackQueue = null, playbackIndex = 0;

async function loadPlaylists() {
    $('#load-more').hidden = true;
    if (selectedPlaylist !== null) {
        const data = await api(`playlists/${selectedPlaylist}`);
        if (view !== 'playlists' || selectedPlaylist !== data.id) return;
        playlistData = data;
        $('#playlist-list').hidden = true;
        $('#playlist-detail').hidden = false;
        $('#playlist-title').textContent = data.name;
        $('#playlist-meta').textContent = `${data.items.length} videos · ${duration(data.items.reduce((sum,v)=>sum+v.duration,0))}`;
        $('#play-playlist').disabled = !data.items.length;
        $('#playlist-items').innerHTML = data.items.map((v,index)=>`<article class="playlist-row">
          <button class="playlist-watch" data-index="${index}" aria-label="Play ${escapeHTML(v.title)}"><img loading="lazy" src="/api/images/thumb/${v.id}" alt=""></button>
          <div class="playlist-row-title">${upscaleSelectMarkup(v)}<button class="playlist-watch card-title" data-index="${index}">${escapeHTML(v.title)}</button><span class="muted small">${index+1} · ${duration(v.duration)}</span></div>
          <div class="playlist-row-actions"><button data-move="${index}" data-direction="-1" ${index===0?'disabled':''} aria-label="Move ${escapeHTML(v.title)} up">↑</button><button data-move="${index}" data-direction="1" ${index===data.items.length-1?'disabled':''} aria-label="Move ${escapeHTML(v.title)} down">↓</button><button data-remove="${v.id}">Remove</button></div></article>`).join('') || empty('An empty playlist, ready for your videos','Open any video and use Add to playlist to build this collection.');
        bindUpscaleSelection();
        document.querySelectorAll('.playlist-watch').forEach(b=>b.onclick=action(()=>playPlaylist(+b.dataset.index)));
        document.querySelectorAll('[data-move]').forEach(b=>b.onclick=action(async()=>{
            const order=data.items.map(v=>v.id), a=+b.dataset.move, other=a+(+b.dataset.direction);
            [order[a],order[other]]=[order[other],order[a]];
            await api(`playlists/${data.id}`,{order},'PATCH'); await loadPlaylists();
        }));
        document.querySelectorAll('[data-remove]').forEach(b=>b.onclick=action(async()=>{
            await api(`playlists/${data.id}/items/${b.dataset.remove}`,{},'DELETE'); await loadPlaylists();
        }));
    } else {
        const lists=await api('playlists?'+new URLSearchParams({search:$('#search').value}));
        if(view!=='playlists'||selectedPlaylist!==null)return;
        $('#playlist-detail').hidden=true; $('#playlist-list').hidden=false;
        $('#playlist-list').innerHTML=lists.map(p=>`<article class="video-card"><button class="thumb-button open-playlist" data-id="${p.id}" aria-label="Open ${escapeHTML(p.name)}"><img loading="lazy" src="/api/images/thumb/${p.cover||0}" alt=""><span class="duration">${p.count} videos</span></button><button class="card-title open-playlist" data-id="${p.id}">${escapeHTML(p.name)}</button><span class="muted small">${duration(p.duration)} total</span></article>`).join('') || empty('Your own collections','Create a playlist for a trip, a person, or any videos you want to watch together.');
        document.querySelectorAll('.open-playlist').forEach(b=>b.onclick=action(async()=>{selectedPlaylist=+b.dataset.id;await loadPlaylists();}));
    }
}

async function refreshPlaylistPicker() {
    const lists=await api('playlists');
    $('#playlist-picker').innerHTML='<option value="">Choose a playlist</option>'+lists.map(p=>`<option value="${p.id}">${escapeHTML(p.name)}</option>`).join('');
}

async function openVideo(id, queue=null, index=0) {
    await openVideoBase(id);
    playbackQueue=queue; playbackIndex=index;
    $('#playlist-playback').hidden=!queue;
    if(queue){
        $('#playlist-now').textContent=`${queue.name} · ${index+1} of ${queue.items.length}`;
        $('#playlist-prev').disabled=index===0;
        $('#playlist-next').disabled=index>=queue.items.length-1;
    }
    await refreshPlaylistPicker();
}

async function playPlaylist(index=0) {
    const queue={name:playlistData.name,items:playlistData.items.map(v=>v.id)};
    await openVideo(queue.items[index],queue,index);
    try{await $('#player').play();}catch{toast('Press play to start this playlist.');}
}

async function advancePlaylist(direction) {
    const queue=playbackQueue, next=playbackIndex+direction;
    if(!queue||next<0||next>=queue.items.length)return;
    await openVideo(queue.items[next],queue,next);
    try{await $('#player').play();}catch{toast('Press play to continue the playlist.');}
}

$('#new-playlist').onclick=action(async()=>{
    const name=$('#new-playlist-name').value.trim();
    if(!name)return toast('Enter a playlist name.');
    const created=await api('playlists',{name}); $('#new-playlist-name').value='';
    selectedPlaylist=created.id; await loadPlaylists(); toast('Playlist created.');
});
$('#playlist-back').onclick=action(async()=>{selectedPlaylist=null;await loadPlaylists();});
$('#rename-playlist').onclick=action(async()=>{
    const name=prompt('Playlist name',playlistData.name); if(name===null)return;
    await api(`playlists/${selectedPlaylist}`,{name},'PATCH');await loadPlaylists();
});
$('#delete-playlist').onclick=action(async()=>{
    if(!confirm(`Delete “${playlistData.name}”? Your videos will remain in the library.`))return;
    await api(`playlists/${selectedPlaylist}`,{},'DELETE');selectedPlaylist=null;await loadPlaylists();
});
$('#play-playlist').onclick=action(()=>playPlaylist());
$('#add-to-playlist').onclick=action(async()=>{
    const pid=$('#playlist-picker').value;if(!pid)return toast('Choose a playlist first.');
    await api(`playlists/${pid}/items`,{video_id:currentVideo.id});toast('Video saved to playlist.');
});
$('#create-and-add').onclick=action(async()=>{
    const name=$('#player-playlist-name').value.trim();if(!name)return toast('Enter a playlist name.');
    const videoId=currentVideo.id;
    const p=await api('playlists',{name});await api(`playlists/${p.id}/items`,{video_id:videoId});
    $('#player-playlist-name').value='';await refreshPlaylistPicker();$('#playlist-picker').value=String(p.id);toast('Playlist created and video added.');
});
$('#playlist-prev').onclick=action(()=>advancePlaylist(-1));
$('#playlist-next').onclick=action(()=>advancePlaylist(1));
$('#player').addEventListener('ended',action(async()=>{
    if(playbackQueue&&playbackIndex<playbackQueue.items.length-1)await advancePlaylist(1);
    else if(playbackQueue)toast('Playlist finished.');
}));
$('#player-dialog').addEventListener('close',()=>{playbackQueue=null;});
