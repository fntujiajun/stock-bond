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
  schema: 3, updated: '2026-12-11', revision: 1, d0: 20797, d: [0, 1],
  s: [10, 11], u: [7, 8], r: [1, 2], z: [-1.9, 0], buys: [[0, -1.9]],
  now: { z: 0, zone: 'mid', mu: 2, sd: 1, pct: 55, toBuy: -10, toSell: 10 },
  counts: { low: 1, high: 0 }
};
const fixed = { ...sample, revision: 2, s: [10, 12] };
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
