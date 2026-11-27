// Test playlist playback sequencing without a browser or GPU workers.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const elements = new Map(), opened = [], notices = [];
function element(selector) {
  if (!elements.has(selector)) elements.set(selector, {
    hidden: false, disabled: false, value: '', textContent: '', innerHTML: '',
    events: {}, addEventListener(name, fn) { this.events[name] = fn; },
    async play() { this.plays = (this.plays || 0) + 1; }
  });
  return elements.get(selector);
}
const context = vm.createContext({
  $: element, action: fn => fn, toast: text => notices.push(text),
  api: async () => [], openVideoBase: async id => opened.push(id),
  escapeHTML: String, duration: String, URLSearchParams, view: 'playlists',
  document: { querySelectorAll: () => [] }, prompt: () => null, confirm: () => false
});
vm.runInContext(fs.readFileSync('web/playlists.js', 'utf8'), context);
(async () => {
  vm.runInContext("playlistData={name:'Ordered',items:[{id:3},{id:1},{id:2}]}",context);
  await vm.runInContext('playPlaylist()',context);
  assert.deepEqual(opened,[3]);
  assert.equal(element('#playlist-prev').disabled,true);
  assert.equal(element('#playlist-now').textContent,'Ordered · 1 of 3');
  await element('#player').events.ended();
  assert.deepEqual(opened,[3,1]);
  await element('#playlist-next').onclick();
  assert.deepEqual(opened,[3,1,2]);
  assert.equal(element('#playlist-next').disabled,true);
  await element('#player').events.ended();
  assert.deepEqual(opened,[3,1,2]);
  assert.equal(notices.at(-1),'Playlist finished.');
  await element('#playlist-prev').onclick();
  assert.equal(opened.at(-1),1);
  await vm.runInContext('openVideo(99)',context);
  assert.equal(element('#playlist-playback').hidden,true);
  await element('#player').events.ended();
  assert.equal(opened.at(-1),99);
  await vm.runInContext('playPlaylist(1)',context);
  element('#player-dialog').events.close();
  const before=opened.length;
  await element('#player').events.ended();
  assert.equal(opened.length,before);
  console.log('PASS: saved playback order, auto-next, previous/next, end-of-list, standalone playback and close reset.');
})().catch(error=>{ console.error(error); process.exitCode=1; });
