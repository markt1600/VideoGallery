const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const nodes=new Map(),calls=[];
const boxes=[1,2].map(id=>({dataset:{upscaleVideo:String(id)},checked:false}));
const buttons={'.upscale-selected':[{}],'.upscale-clear':[{}],'.upscale-select-visible':[{}],'.upscale-selected-count':[{}]};
const $=selector=>{if(!nodes.has(selector))nodes.set(selector,{textContent:'',value:'',innerHTML:''});return nodes.get(selector);};
const context=vm.createContext({$,view:'videos',offset:48,escapeHTML:String,action:fn=>fn,toast:()=>{},empty:()=>'',openVideo:async()=>{},load:async()=>{},setInterval:()=>{},
 document:{querySelectorAll(selector){
   if(buttons[selector])return buttons[selector];
   if(selector==='[data-upscale-video]'||selector.startsWith('#video-view'))return boxes;
   const found=selector.match(/data-upscale-video="(\d+)"/);return found?boxes.filter(b=>b.dataset.upscaleVideo===found[1]):[];
 }},api:async(path,data)=>{calls.push({path,data});return data?{queued:[10,11],already_queued_or_upscaled:[]}:{jobs:[],ready:true,paused:false,message:'Ready'};}
});
vm.runInContext(fs.readFileSync('web/upscale.js','utf8'),context);
(async()=>{
  vm.runInContext('bindUpscaleSelection()',context);
  boxes[0].checked=true;boxes[0].onchange();
  assert.equal(buttons['.upscale-selected-count'][0].textContent,'1 selected');
  buttons['.upscale-select-visible'][0].onclick();
  assert.equal(buttons['.upscale-selected-count'][0].textContent,'2 selected');
  await buttons['.upscale-selected'][0].onclick();
  const sent=calls.find(c=>c.path==='upscale'&&c.data);
  assert.equal(JSON.stringify(sent.data.video_ids),'[1,2]');
  assert.equal(buttons['.upscale-selected-count'][0].textContent,'0 selected');
  assert.match(vm.runInContext('upscaleSelectMarkup({id:3,is_upscaled:1})',context),/1080p Upscale/);
  assert.doesNotMatch(vm.runInContext("upscaleSelectMarkup({id:3,upscale_status:'running'})",context),/checkbox/);
  $('#upscaled-filter').onchange();assert.equal(context.offset,0);
  console.log('PASS: selecting visible videos, queuing selected IDs, selection clearing, output badges and filter pagination.');
})().catch(e=>{console.error(e);process.exitCode=1;});
