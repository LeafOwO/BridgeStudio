'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function setup() {
  const observers = [];
  class Observer {
    constructor(cb) { this.cb = cb; observers.push(this); }
    observe() {}
    unobserve() {}
    disconnect() { this.closed = true; }
    show(nodes) { this.cb(nodes.map(target => ({target, isIntersecting:true}))); }
  }
  const ctx = {IntersectionObserver:Observer, window:{IntersectionObserver:Observer}, el:(tag, opts) => opts};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../plugins/extractor/static/app-wardrobe.js'), 'utf8'), ctx);
  return {ctx, observers};
}

test('directory search combines group, alias and ID in any term order', () => {
  const {ctx} = setup();
  const row = {label:'旅人', id:'scout_north', group:'山谷', alias:'Dawn'};
  assert.ok(ctx.wardMatches(row, '山谷', ['north', '旅', 'dawn']));
  assert.equal(ctx.wardMatches(row, '海边', []), false);
  assert.equal(ctx.wardMatches(row, '', ['旅', 'guide']), false);
});

test('thumbnail queue waits for visibility, limits batches and ignores a stale response', async () => {
  const {ctx, observers} = setup();
  const slots = Array.from({length:9}, (_,i) => ({dataset:{thumb:String(i)},
    replaceChildren(image) { this.src = image.src; }}));
  const pending = [], url = 'data:image/jpeg;base64,AA==';
  const queue = ctx.wardImages({querySelectorAll:() => slots, contains:() => true},
    (name, body) => new Promise(resolve => pending.push({name,body,resolve})));
  queue.watch('characters');
  assert.equal(pending.length, 0);
  observers[0].show(slots);
  assert.equal(pending.length, 1);
  assert.equal(pending[0].body.ids.length, 6);
  queue.stop();
  queue.watch('scenes');
  observers[0].show(slots);
  observers[1].show(slots.slice(1,3));
  pending[0].resolve({images:{0:url}});
  await new Promise(setImmediate);
  assert.ok(observers[0].closed);
  assert.equal(slots[0].src, undefined);
  assert.equal(pending[1].body.kind, 'scenes');
  assert.equal(pending[1].body.ids.length, 2);
  pending[1].resolve({images:{1:url, 2:'https://example.org'}});
  await new Promise(setImmediate);
  assert.equal(slots[1].src, url);
  assert.equal(slots[2].src, undefined);
  assert.equal(pending.length, 2);
});
