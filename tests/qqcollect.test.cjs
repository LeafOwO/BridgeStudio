'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../plugins/qqcollect/static/logic.js');

test('format helpers handle edge values', () => {
  assert.equal(L.formatTime(0), '');
  assert.equal(L.formatSize(0), '0 B');
  assert.equal(L.formatSize(2048), '2.0 KB');
  assert.equal(L.formatSize(2 * 1024 * 1024), '2.00 MB');
  assert.equal(L.normWeight(0.8000000001), '0.8');
  assert.equal(L.normWeight('bad'), '?');
  assert.equal(L.shortModel('models\some_really_long_name_here.safetensors', 18).length, 18);
  assert.equal(L.pageCount(0, 48), 1);
  assert.equal(L.pageCount(49, 48), 2);
});

test('lora helpers ignore inactive entries and format tags', () => {
  const meta = { groups: [{ loras: [
    { name: 'a.safetensors', model_weight: 0.8, clip_weight: 1, active: true },
    { name: 'off.safetensors', model_weight: 1, clip_weight: 1, active: false },
    { name: 'b.safetensors', model_weight: 0.5, clip_weight: 0.4, active: true },
  ] }] };
  const rows = L.flattenLoras(meta);
  assert.deepEqual(rows.map(r => r.name), ['a.safetensors', 'b.safetensors']);
  assert.equal(L.loraLine(rows[0]), 'a.safetensors:0.8:1');
  assert.equal(L.loraLine(rows[1]), 'b.safetensors:0.5:0.4');
  assert.equal(L.loraTagsText({ meta }), '<lora:a.safetensors:0.8:1> <lora:b.safetensors:0.5:0.4>');
  assert.equal(L.loraTagsText({ loras: ['x'] }), '<lora:x:1>');
  assert.equal(L.escapeLoraName('a\x1fb'), 'ab');
});

test('recipe text includes prompt, model, sampler and loras', () => {
  const item = {
    positive: 'a cat', negative: 'lowres', model: 'm.safetensors',
    meta: { sampler: { steps: 20, cfg: 7, sampler: 'euler', scheduler: 'normal', seed: 42 },
            groups: [{ loras: [{ name: 'x.safetensors', model_weight: 1, clip_weight: 1, active: true }] }] },
  };
  const text = L.recipeText(item);
  for (const part of ['正向: a cat', '负向: lowres', '模型: m.safetensors', 'Steps 20', 'CFG 7', 'Seed 42', 'x.safetensors:1']) {
    assert.ok(text.includes(part), part);
  }
  assert.deepEqual(L.recipeLines(null), []);
  assert.equal(L.recipeText({ preview: 'only preview' }), '正向: only preview');
});

test('similarity and similar items rank by loras and model', () => {
  assert.equal(L.jaccard([], []), 0);
  assert.equal(L.jaccard(['a', 'b'], ['b', 'c']), 1 / 3);
  const cur = { md5: 'a', model: 'm', loras: ['x', 'y'] };
  const pool = [
    cur,
    { md5: 'b', model: 'm', loras: ['x', 'y'] },
    { md5: 'c', model: 'other', loras: ['x'] },
    { md5: 'd', model: 'other', loras: [] },
  ];
  assert.deepEqual(L.similarItems(cur, pool, 2).map(x => x.md5), ['b', 'c']);
  assert.deepEqual(L.similarItems(null, pool), []);
});

test('group and keyword parsing are bounded and deduplicated', () => {
  const groups = L.parseGroups([
    { code: '123', name: ' A ', nsfw: 1 }, { code: '123', name: 'dup' }, { code: '012' },
    { code: '456', name: '' }, { code: '789', name: 'x'.repeat(80), nsfw: true },
  ]);
  assert.deepEqual(groups.map(g => g.code), ['123', '456', '789']);
  assert.equal(groups[0].name, 'A');
  assert.equal(groups[0].nsfw, true);
  assert.equal(groups[1].name, '456');
  assert.equal(groups[2].name.length, 64);
  assert.equal(groups[2].nsfw, true);
  assert.deepEqual(L.parseKeywords('提示词，prompt、提示词; x\n' + 'y'.repeat(30)), ['提示词', 'prompt', 'x']);
  assert.deepEqual(L.parseKeywords(''), []);
});


test('jobEnded detects running to terminal transitions', () => {
  assert.equal(L.jobEnded('running', 'done'), true);
  assert.equal(L.jobEnded('running', 'error'), true);
  assert.equal(L.jobEnded('cancelling', 'cancelled'), true);
  assert.equal(L.jobEnded('running', 'running'), false);
  assert.equal(L.jobEnded('running', 'cancelling'), false);
  assert.equal(L.jobEnded('done', 'running'), false);
  assert.equal(L.jobEnded(null, 'done'), false);
  assert.equal(L.jobEnded('running', null), false);
  assert.equal(L.jobTerminal('done'), true);
  assert.equal(L.jobTerminal('error'), true);
  assert.equal(L.jobTerminal('cancelled'), true);
  assert.equal(L.jobTerminal('running'), false);
  assert.equal(L.jobTerminal('idle'), false);
  assert.equal(L.jobTerminal(undefined), false);
});

test('parseQQList accepts numeric QQ values and deduplicates', () => {
  assert.deepEqual(L.parseQQList('12345，87654321 12345\n10000;abc;01234'), ['12345', '87654321', '10000']);
  assert.deepEqual(L.parseQQList('7 12345678901234567890'), ['7', '12345678901234567890']);
  assert.deepEqual(L.parseQQList(''), []);
  assert.equal(L.parseQQList(Array.from({length: 80}, (_, i) => String(10000 + i)).join(',')).length, 64);
});

test('joinRecipes keeps full prompt, negative, sampler and lora weights', () => {
  const long = 'p'.repeat(250);
  const a = { positive: long, negative: 'neg-word', model: 'm',
    meta: { sampler: { steps: 12, cfg: 5.5, seed: 7 }, groups: [{ loras: [
      { name: 'w.safetensors', model_weight: 0.65, clip_weight: 0.4, active: true }] }] } };
  const b = { preview: 'short preview' };
  const text = L.joinRecipes([a, b, null]);
  assert.ok(text.includes('正向: ' + long));
  assert.ok(text.includes('负向: neg-word'));
  assert.ok(text.includes('Steps 12'));
  assert.ok(text.includes('w.safetensors:0.65:0.4'));
  assert.ok(text.includes('\n\n---\n\n'));
  assert.equal(L.joinRecipes('bad'), '');
});
