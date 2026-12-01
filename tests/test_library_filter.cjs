const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../workbench/index.html'), 'utf8');
const library = page.slice(page.indexOf('let LIB_JOBS ='), page.indexOf("$$('#libcat button').forEach(b=>"));
const jobs = [
  {id: 'work-a', cat: 'work', title: 'Lunar cover'},
  {id: 'work-b', cat: 'work', title: 'Field notes', artist: 'Lunar', created: '2026-11-30'},
  {id: 'work-c', cat: 'work', title: 'Daylight', items: [{name: 'Morning Song'}]},
  {id: 'mini-a', cat: 'minicd', title: 'Quiet', album: 'Lunar'},
];

function setup(){
  const elements = new Map();
  const element = selector => {
    if(!elements.has(selector)) elements.set(selector, {});
    return elements.get(selector);
  };
  const events = [];
  const requests = [];
  const window = {};
  const context = vm.createContext({
    window,
    $: element,
    $$: () => [],
    document: {dispatchEvent: event => events.push([event.type, event.detail.reason])},
    CustomEvent: class { constructor(type, {detail}){ Object.assign(this, {type, detail}); } },
    esc: value => String(value),
    jsq: value => String(value),
    asset: value => value,
    confirm: () => true,
    alert: () => {},
    toast: () => {},
    jget: async () => ({jobs}),
    jpost: async (url, body) => {
      requests.push([url, JSON.parse(JSON.stringify(body))]);
      return body.ids ? {moved: body.ids, failed: []} : {ok: true};
    },
  });
  vm.runInContext(library, context);
  return {context, window, element, events, requests};
}

test('search and category determine rendered rows, counts, select-all, invert and batch trash', async () => {
  const {context, window, element, events, requests} = setup();
  await context.libLoad(true);
  context.libSetCat('work');
  context.libPickAll(true);
  window.setLibQuery('  LuNaR  ');
  assert.doesNotMatch(element('#libbd').innerHTML, /lib-work-c|lib-mini-a/);
  assert.match(element('#libSelHint').innerHTML, /<b>0<\/b>/);
  context.libPickAll(true);
  assert.match(element('#libSelHint').innerHTML, /<b>2<\/b>/);
  assert.equal(element('#libAll').checked, true);
  context.libPickInv();
  assert.match(element('#libSelHint').innerHTML, /<b>0<\/b>/);
  context.libPickAll(true);
  const recordRequest = context.jpost;
  context.jpost = async (url, body) => {
    await recordRequest(url, body);
    return {moved: [body.ids[0]], failed: [{...body.ids[1], error: 'busy'}]};
  };
  await context.libDelSel();
  assert.deepEqual(requests, [['/api/jobs/delete', {ids: [
    {id: 'work-a', cat: 'work'}, {id: 'work-b', cat: 'work'},
  ]}]]);
  assert.doesNotMatch(element('#libbd').innerHTML, /lib-work-a/);
  assert.match(element('#libbd').innerHTML, /lib-work-b/);
  assert.match(element('#libSelHint').innerHTML, /<b>1<\/b>/);
  window.setLibQuery('no match');
  assert.match(element('#libbd').innerHTML, /没有匹配/);
  assert.equal(element('#libDelSel').disabled, true);
  window.setLibQuery('morning SONG');
  assert.match(element('#libbd').innerHTML, /lib-work-c/);
  assert.deepEqual(events, ['refresh', 'batch-delete'].map(reason => ['workbench:library-changed', reason]));
});

test('only confirmed changes emit events, and a stale refresh cannot restore a trashed row', async () => {
  const {context, window, element, events} = setup();
  await context.libLoad(true);
  window.setLibQuery('2026-11-30');
  context.libPickAll(true);
  context.confirm = () => false;
  await context.libDelSel();
  context.confirm = () => true;
  const successfulPost = context.jpost;
  context.jpost = async () => ({moved: [], failed: [{id: 'work-b', error: 'busy'}]});
  await context.libDelSel();
  context.jpost = async () => ({ok: false});
  await context.libDel('work-b');
  context.jget = async () => { throw new Error('offline'); };
  await context.libLoad(true);
  assert.deepEqual(events.map(([, reason]) => reason), ['refresh']);
  assert.match(element('#libbd').innerHTML, /lib-work-b/);

  let finishRefresh;
  context.jget = () => new Promise(resolve => { finishRefresh = resolve; });
  const refresh = context.libLoad(true);
  context.jpost = successfulPost;
  await context.libDel('work-b');
  finishRefresh({jobs});
  await refresh;
  assert.doesNotMatch(element('#libbd').innerHTML, /lib-work-b/);
  assert.deepEqual(events.map(([, reason]) => reason), ['refresh', 'delete']);
});
