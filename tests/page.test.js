const fs = require('node:fs');
const vm = require('node:vm');
const { test } = require('node:test');
const assert = require('node:assert/strict');
const page = fs.readFileSync('templates/index.html', 'utf8');
const script = page.split('<script>')[1].split('</script>')[0];
new vm.Script(script.replace('__DATA__', '{}'));
const check = vm.runInNewContext('(' + script.slice(script.indexOf('function canReplace'),
  script.indexOf('(function ()', script.indexOf('function canReplace'))).trim() + ')');
const sample = {
  schema: 3, from: '2026-12', updated: '2026-12-11', revision: 1, d0: 20797, d: [0, 1],
  s: [10, 11], u: [7, 8], r: [1, 2], z: [-1.9, 0], buys: [[0, -1.9]],
  now: { z: 0, zone: 'mid', mu: 2, sd: 1, pct: 55, toBuy: -10, toSell: 10 },
  counts: { low: 1, high: 0 }
};
const fixed = { ...sample, revision: 2, s: [10, 12] };
test('dense chart includes the right endpoint even on fractional widths', () => {
  const part = script.slice(script.indexOf('var dense ='),script.indexOf('var oLo=Infinity'));
  assert.match(part, /function edge/);
  for (const [pw,i0,i1] of [[199,0,4840],[254.2,16,516],[519,200,3850]]) {
    const env = {pw, i0, i1, pl:5, pr:pw+5};
    vm.runInNewContext(part,env);
    assert.equal(env.dense,true);
    assert.equal(env.edge(0),i0);
    assert.equal(env.edge(env.cols),i1+1);
    assert.equal(env.columnX(env.cols-1),env.pr);
    for(let i=0;i<env.cols;i++) assert.ok(env.edge(i+1)>env.edge(i));
  }
});
test('newer same-day correction replaces all arrays', () => {
  assert.equal(check(sample, fixed), true);
  assert.equal(check(fixed, sample), false);
  assert.equal(check(sample, sample), false);
});
test('reject partial, conflicting and legacy responses', () => {
  for (const bad of [{d:[0,0]}, {d:[0,2]}, {u:[5]}, {s:[0,1]}, {counts:null},
    {buys:[[0,-2],[0,-2]]}, {updated:'2026-12-10'}, {schema:2}, {now:{z:1}}]) {
    assert.equal(check(sample, {...fixed,...bad}), false, JSON.stringify(bad));
  }
});
test('reject impossible summaries, preserve ambiguous rounded values', () => {
  for (const part of [{from:undefined}, {from:'2000-02'}, {buys:[[0,1.4]]},
    {counts:{low:0,high:0}}, {now:{...fixed.now,zone:'high'}}]) {
    assert.equal(check(sample, {...fixed,...part}), false);
  }
  assert.equal(check(sample, {...fixed,z:[-1.9,-1.5],now:{...fixed.now,z:-1.5}}),true);
  assert.equal(check(sample, {...fixed,z:[-1.9,1],now:{...fixed.now,z:1}}),true);
});
test('dynamic history text comes from original counts', () => {
  const elements = {};
  const context = {
    document: {getElementById(id) {return elements[id] ??= {style:{}};}},
    D: {...sample, from:'2026-12'}, N: 2, setTimeout() {}, fmtPct: String
  };
  vm.runInNewContext(script.slice(script.indexOf('function initToday()'),
    script.indexOf('function buildBuyList()')) + 'initToday()', context);
  assert.match(elements.historyStats.textContent, /2 个交易日，低位占 50.0%，高位占 0.0%/);
});
test('a rounded boundary can keep two lows together or separate them', () => {
  const next = {...fixed, d:[0,1,2,3,4], s:[1,2,3,4,5], u:[1,2,3,4,5], r:[1,2,3,4,5],
    updated:'2026-12-14', z:[-2,-1.5,-1.8,0,-2.1], counts:{low:4,high:0},
    now:{...fixed.now, z:-2.1,zone:'low'}, buys:[[0,-2],[4,-2.1]]};
  assert.equal(check(sample, next), true);
  assert.equal(check(sample, {...next, buys:[[0,-2]]}), false);
  assert.equal(check(sample, {...next, now:{...next.now,mu:-1}}), false);
  const split = {...next, counts:{low:3,high:0}};
  assert.equal(check(sample, split), false);
  assert.equal(check(sample, {...split, buys:[[0,-2],[2,-1.8],[4,-2.1]]}), true);
});

test('page renders the latest point, accessible controls and preserves zoom after refresh', async () => {
  const data = JSON.parse(fs.readFileSync('market.json', 'utf8'));
  const controls = new Map();
  function el(id) {
    if (!controls.has(id)) {
      const classes = new Set();
      controls.set(id, {
        id, style: {}, events: {}, attrs: {},
        classList: {
          add(c) {classes.add(c);}, contains(c) {return classes.has(c);},
          toggle(c, on) {if (on) classes.add(c); else classes.delete(c);}
        },
        addEventListener(name, f) {this.events[name] = f;},
        setAttribute(k, v) {this.attrs[k] = v;}, getAttribute(k) {return this.attrs[k];}
      });
    }
    return controls.get(id);
  }
  const ranges = Array.from(page.matchAll(/<button data-k="(\d+)"[^>]*>([^<]+)<\/button>/g),
    ([, k, text]) => {
      const b = el('range' + k);
      b.setAttribute('data-k', k);
      b.textContent = text;
      return b;
    });
  assert.equal(ranges.length, 10);
  const cv = el('cvz');
  let width = 326, lineEnd, marker, requested;
  const ctx = {
    measureText(s) {return {width: s.length * 6};},
    lineTo(x, y) {assert.ok(Number.isFinite(x) && Number.isFinite(y)); lineEnd = [x, y];},
    arc(x, y) {marker = [x, y];}
  };
  for (const method of 'save restore beginPath stroke moveTo rect clip fillRect setLineDash setTransform clearRect fillText fill'.split(' ')) {
    ctx[method] = () => {};
  }
  cv.getBoundingClientRect = () => ({width, left: 0, top: 0});
  cv.getContext = () => ctx;
  const env = {
    document: {getElementById: el, querySelectorAll: s => s.includes('.ranges') ? ranges : []},
    window: {devicePixelRatio: 2, addEventListener() {}, fetch: true},
    location: {protocol: 'https:'}, setTimeout: f => f(),
    fetch: () => new Promise(resolve => {requested = resolve;})
  };
  vm.runInNewContext(script.replace('__DATA__', JSON.stringify(data)), env);
  for (width of [256, 326, 376.5, 576]) {
    for (const range of ranges) {
      range.events.click();
      assert.equal(range.attrs['aria-pressed'], 'true');
      assert.ok(el('cinfo').innerHTML.includes(data.updated));
      assert.match(el('rchg').textContent, /比价变化/);
      assert.ok(Math.abs(marker[0] - lineEnd[0]) < 1e-6);
      assert.ok(Math.abs(marker[1] - lineEnd[1]) < 1e-6);
    }
  }
  cv.events.keydown({key: 'ArrowLeft', preventDefault() {}});
  assert.equal(env.hover, data.d.length - 2);
  cv.events.keydown({key: 'Escape', preventDefault() {}});
  assert.equal(env.hover, null);
  el('range500').events.click();
  env.V.a -= 19.25;
  env.V.b -= 19.25;
  const before = [env.V.a, env.V.b];
  requested({ok: true, json: () => ({...data, revision: data.revision + 1})});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(env.D.revision, data.revision + 1);
  assert.deepEqual([env.V.a, env.V.b], before);
});
