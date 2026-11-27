const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const nodes=new Map(), clicks=[{dataset:{person:'7'}},{dataset:{person:'8'}}];
let switched=null, paused=false, closed=false;
const $=selector=>{
  if(!nodes.has(selector))nodes.set(selector,{value:'old filter',innerHTML:'',querySelectorAll:()=>clicks,
    pause(){paused=true;},close(){closed=true;}});
  return nodes.get(selector);
};
const ratingButtons=['','1','0','-1'].map(r=>({dataset:{rating:r},classList:{toggle(_,selected){this.selected=selected;}}}));
const context=vm.createContext({$,person:null,rating:'-1',
  escapeHTML:v=>String(v).replaceAll('<','&lt;').replaceAll('>','&gt;'),
  document:{querySelectorAll:()=>ratingButtons},switchView:v=>switched=v});
const source=fs.readFileSync('web/app.js','utf8');
vm.runInContext(source.slice(source.indexOf('function showOtherVideosForPerson')),context);
vm.runInContext(`renderVideoPeople({id:42,status:'done',people:[
  {id:7,name:'Alex <test>',face_id:12,other_videos:3},
  {id:8,name:'',face_id:13,other_videos:0}]})`,context);
assert.match($('#video-people').innerHTML,/Alex &lt;test&gt;/);
assert.match($('#video-people').innerHTML,/3 other videos/);
assert.match($('#video-people').innerHTML,/Person 8/);
clicks[0].onclick();
assert.equal(context.person.id,7);
assert.equal(context.person.excludeVideo,42);
assert.equal(context.rating,'');
assert.equal($('#category').value,'');
assert.equal(switched,'videos');
assert.ok(paused&&closed);
assert.equal(ratingButtons[0].classList.selected,true);
assert.equal(ratingButtons[1].classList.selected,false);
vm.runInContext("renderVideoPeople({id:42,status:'done',people:[]})",context);
assert.match($('#video-people').innerHTML,/No faces were identified/);
vm.runInContext("renderVideoPeople({id:42,status:'processing',people:[]})",context);
assert.match($('#video-people').innerHTML,/as this video is processed/);
console.log('PASS: face gallery, safe labels, person navigation, cleared filters and empty/processing states.');
