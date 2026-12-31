'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const PLUGIN = path.join(ROOT, 'plugins/previz');
const read = (p) => fs.readFileSync(path.join(PLUGIN, p), 'utf8');
const data = (n) => JSON.parse(read('data/' + n));
const golden = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests/previz-golden.json'), 'utf8'));
const Engine = require(path.join(PLUGIN, 'static/engine.js'));

function catalog() {
  return {
    projections: data('projections.json').projections,
    poses: data('poses.json'),
    views: data('views.json'),
    scenes: { items: data('scenes.json').scenes },
    modules: data('modules.json').modules,
    render_modes: data('render_modes.json'),
    sample_spec: data('sample_spec.json'),
  };
}
function close(a, b, tol = 1e-7, p = '') {
  if (typeof a === 'number' && typeof b === 'number') {
    assert.ok(Math.abs(a - b) <= tol * Math.max(1, Math.abs(b)), `${p}: ${a} != ${b}`);
    return;
  }
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') {
    assert.equal(a, b, p);
    return;
  }
  assert.equal(Array.isArray(a), Array.isArray(b), p + ' array');
  if (Array.isArray(a)) {
    assert.equal(a.length, b.length, p + ' length');
    a.forEach((v, i) => close(v, b[i], tol, `${p}[${i}]`));
    return;
  }
  assert.deepEqual(Object.keys(a).sort(), Object.keys(b).sort(), p + ' keys');
  Object.keys(a).forEach((k) => close(a[k], b[k], tol, p + '.' + k));
}
function fakeCanvas() {
  const ctx = new Proxy({}, {
    get(target, prop) {
      if (prop in target) return target[prop];
      if (prop === 'measureText') return () => ({ width: 24 });
      if (prop === 'createLinearGradient' || prop === 'createRadialGradient') return () => ({ addColorStop() {} });
      return () => {};
    },
    set(target, prop, value) { target[prop] = value; return true; },
  });
  return {
    width: 0, height: 0,
    getContext: () => ctx,
    toDataURL: () => 'data:image/png;base64,iVBORw0KGgo=',
  };
}

test('static CSP, scripts, DOM ids and safety gates', () => {
  const html = read('static/index.html');
  const headless = read('static/headless.html');
  const csp = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; frame-src 'self'; font-src 'self' data:; base-uri 'none'; form-action 'self'; object-src 'none'";
  assert.ok(html.includes('Content-Security-Policy" content="' + csp + '"'));
  assert.ok(headless.includes('Content-Security-Policy" content="' + csp + '"'));
  assert.equal(/<script(?![^>]*\bsrc=)[^>]*>[\s\S]*?<\/script>/i.test(html), false);
  assert.equal(/<script(?![^>]*\bsrc=)[^>]*>[\s\S]*?<\/script>/i.test(headless), false);
  const srcs = [...html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(srcs, ['projections.js', 'engine.js', '/static/bridge-sdk.js', 'app.js']);
  assert.deepEqual([...headless.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map((m) => m[1]), ['projections.js', 'engine.js', 'headless.js']);
  assert.equal(/https?:\/\//.test(srcs.join(' ')), false);
  assert.equal(/(?:src|href)="https?:\/\//.test(html), false);
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  assert.equal(ids.size, [...html.matchAll(/\bid="([^"]+)"/g)].length, 'duplicate ids');
  for (const id of golden.ui_ids) assert.ok(ids.has(id), 'missing original id ' + id);
  for (const id of ['pvProjectModal', 'pvLibraryModal', 'pvRefsModal', 'pvRefLightbox', 'pvPoseOpenRefsBtn', 'pvRefsRegister', 'pvRefsRemove', 'pvRefsGallery']) assert.ok(ids.has(id), id);
  for (const file of ['static/app.js', 'static/headless.js']) {
    const src = read(file);
    assert.equal(/innerHTML\s*=|outerHTML\s*=|insertAdjacentHTML/.test(src), false, file);
    assert.equal(/window\.open\s*\(/.test(src), false, file);
    assert.equal(/parent\.(?:document|state)/.test(src), false, file);
    assert.equal(/\beval\s*\(|new Function\b/.test(src), false, file);
    for (const line of src.split('\n')) assert.equal(/^return\b/.test(line), false, file);
  }
  const eng = read('static/projections.js') + read('static/engine.js');
  assert.equal(/innerHTML\s*=|window\.open\s*\(|parent\.(?:document|state)|\beval\s*\(|new Function\b/.test(eng), false);
  assert.equal((eng.match(/document\./g) || []).length, 1, 'only makeCanvas document.createElement');
  const app = read('static/app.js');
  assert.ok(app.includes('rel = \'noopener noreferrer\''));
  assert.equal(/<script(?![^>]*\bsrc=)[^>]*>/.test(app), false);
  for (const needle of ['applyRole', 'localOnly', 'onUnauthorized', 'refs.current = e.target.value', 'pvRefsGallery', 'pvProjectDelete' === '' ? '' : 'confirm(', 'refImgInput']) {
    assert.ok(app.includes(needle), 'app.js missing ' + needle);
  }
  assert.ok(app.includes("disable('loadProjectInput')"));
  assert.ok(app.includes("disable('pvProjectImport')"));
  assert.ok(app.includes("localOnly('pvRefsRegister', true)"));
  assert.ok(app.includes("localOnly('pvRefsRemove', true)"));
  assert.ok(!app.includes("disable('saveProjectBtn')"));
  assert.ok(!app.includes("disable('pvProjectExport')"));
  assert.ok(!app.includes("disable('pvProjectSample')"));
  assert.ok(!app.includes("disable('refImgInput')"));
  assert.ok(!app.includes("disable('clearRefImgBtn')"));
  assert.ok(!app.includes("disable('refOpacitySlider')"));
  assert.ok(app.includes('if (role.admin) {') && app.includes("const del = h('button', 'btn tiny danger', '删除')"));
});

test('builtin data counts and full 21 view patches', () => {
  const cat = catalog();
  assert.equal(cat.projections.length, 27);
  assert.equal(cat.poses.legacy.length, 9);
  assert.equal(cat.poses.library.length, 32);
  assert.equal(cat.views.views.length, 21);
  assert.equal(cat.scenes.items.length, 5);
  const meta = golden.projection_meta;
  for (const m of meta) {
    const p = cat.projections.find((x) => x.id === m.id);
    assert.ok(p, m.id);
    for (const k of ['name', 'cat', 'defaultFov', 'maxFov']) assert.equal(p[k], m[k], m.id + '.' + k);
    assert.equal(!!p.isParallel, !!m.isParallel, m.id + '.isParallel');
    assert.ok(p.cue && p.cue.length > 3, m.id + '.cue');
  }
  const v = Object.fromEntries(cat.views.views.map((x) => [x.id, x]));
  assert.deepEqual(v.rooftop170.patch, { projA: 'stereographic', fov: 170, yaw: 22, pitch: -48, roll: -6, camMode: 'free', blendEnabled: false, freeCamPos: { x: -1.4, z: -3.2 }, freeCamHeightM: 2.6 });
  assert.equal(v.rooftop170.name, '170° 五点高空天台');
  assert.equal(v.pannini_wide.name, '帕尼尼大广角建筑低机位');
  assert.equal(v.pannini_wide.toast, '已切换：帕尼尼大广角低机位建筑仰拍');
  assert.deepEqual(v['1pt'].patch, { projA: 'rect_1pt', fov: 75, yaw: 0, pitch: 0, roll: 0, blendEnabled: false });
  assert.deepEqual(v['4pt'].patch, { projA: 'cyl_h', fov: 155, yaw: 20, pitch: 0, blendEnabled: false });
  assert.deepEqual(v.iso.patch, { projA: 'axon_iso', fov: 80, yaw: 45, pitch: -35, roll: 0, blendEnabled: false });
  assert.equal(v.front.toast, '已切换视角：正面');
  assert.equal(v.canyon89.patch.freeCamHeightM, 0.25);
  assert.equal(v.ortho8mm.toast, '已切换：8mm 正交球面纯黑圆框机位');
  // scene preset integrity
  const hs = cat.scenes.items.find((s) => s.id === 'human_scale');
  assert.equal(hs.snapAllGround, true);
  assert.equal(hs.objects.length, 4);
  assert.equal(hs.objects[0].joints.lArmPitch, undefined);
  assert.equal(hs.objects[0].joints.lArm, 0);
});

test('all 27 projections match original golden samples', () => {
  const eng = Engine.create(catalog());
  for (const m of golden.projection_meta) {
    const expected = golden.projection_results[m.id];
    golden.projection_dirs.forEach((d, i) => {
      const got = eng.sampleProjection(m.id, d[0], d[1], d[2]);
      const exp = expected[i];
      if (exp === null) assert.equal(got, null, `${m.id}[${i}]`);
      else {
        assert.ok(got, `${m.id}[${i}] null`);
        close(got.u, exp.u, 1e-9, `${m.id}[${i}].u`);
        close(got.v, exp.v, 1e-9, `${m.id}[${i}].v`);
      }
    });
  }
  eng.registerProjection({ id: 'my_custom_proj', name: '自定义', cat: '测试', defaultFov: 90, maxFov: 120, project: (x, y, z) => ({ u: x / z, v: y / z }) });
  assert.ok(eng.listProjections().some((p) => p.id === 'my_custom_proj'));
  assert.deepEqual(eng.sampleProjection('my_custom_proj', 1, 2, 4), { u: 0.25, v: 0.5 });
});

test('engine compile and compileLayout match original golden exactly', () => {
  const eng = Engine.create(catalog());
  for (const sc of golden.scenarios) {
    eng.loadScene(sc.spec);
    close(eng.compile(sc.width, sc.height), sc.compiled, 1e-9, sc.name + '.compile');
    close(eng.compileLayout(sc.width, sc.height), sc.layout, 1e-9, sc.name + '.layout');
    assert.equal('moss_draft_skeleton' in eng.compileLayout(sc.width, sc.height), false);
    assert.equal('topology_warnings' in eng.compileLayout(sc.width, sc.height), false);
    const full = eng.compile(sc.width, sc.height);
    assert.ok('moss_draft_skeleton' in full && Array.isArray(full.topology_warnings));
  }
  // lib_sit text preserved in skeleton, not layout_boxes
  const s2 = golden.scenarios.find((s) => s.name === 'lib_sit_dual_fisheye');
  eng.loadScene(s2.spec);
  const c = eng.compile(s2.width, s2.height);
  const l = eng.compileLayout(s2.width, s2.height);
  assert.equal('text' in l.layout_boxes[0], false);
  assert.ok(c.moss_draft_skeleton.items.some((it) => it.label === 'text' && it.text === 'Title'));
  const s1 = golden.scenarios.find((s) => s.name === 'sample_spec');
  eng.loadScene(s1.spec);
  const c1 = eng.compile(s1.width, s1.height);
  assert.ok(c1.spatial_relations.some((r) => r.subject === 'Prop_On_Crate' && r.relation === 'rests_on' && r.target === 'Foreground_Crate'));
  assert.ok(c1.objects.some((o) => o.kind === 'mannequin' && o.limb_anchors));
});

test('defaults, reset, scenes, poses, stacking and object ids', () => {
  const eng = Engine.create(catalog());
  assert.equal(eng.state.yaw, 18);
  assert.equal(eng.state.pitch, -12);
  assert.equal(eng.state.scenePreset, 'nine');
  assert.equal(eng.state.mossRes, '1024x1536');
  eng.state.customPoses = [{ id: 'custom_x', name: 'x' }];
  eng.state.colors.x = '#111111';
  eng.state.sceneUndoStack.push('[{"id":"keep"}]');
  eng.state.sceneRedoStack.push('[{"id":"keep2"}]');
  eng.applyColorTheme('blueprint');
  eng.resetState();
  assert.equal(eng.state.sceneUndoStack.length, 1);
  assert.equal(eng.state.sceneRedoStack.length, 1);
  assert.equal(eng.state.yaw, 0);
  assert.equal(eng.state.pitch, 0);
  assert.equal(eng.state.scenePreset, 'nine');
  assert.equal(eng.state.show.x, true);
  assert.equal(eng.state.show.y, true);
  assert.equal(eng.state.show.z, true);
  assert.equal(eng.state.customPoses.length, 1);
  assert.equal(eng.state.paperBg, '#0c192c');
  eng.loadScenePreset('human_scale');
  assert.equal(eng.state.sceneObjects.length, 4);
  assert.equal(eng.state.selectedObjectId, eng.state.sceneObjects[0].id);
  assert.equal(eng.state.sceneObjects[0].joints.lArm, 0);
  assert.equal(eng.state.sceneObjects[0].pose, 'stand');
  // mixed explicit ids
  eng.loadScene({ objects: [{ type: 'box', name: 'A' }, { type: 'box', name: 'B', id: 'obj_1' }] });
  const ids = eng.state.sceneObjects.map((o) => o.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ids.includes('obj_1'));
  eng.state.selectedObjectId = ids[0];
  const dup = eng.duplicateObject(ids[0]);
  assert.ok(!ids.includes(dup.id));
  // stackOn missing x/z and implicit snap
  eng.loadScene({ objects: [
    { type: 'box', name: 'Base', x: 1, y: -1, z: 2, sx: 1, sy: 1, sz: 1 },
    { type: 'box', name: 'Top', stackOn: 'Base', sx: .4, sy: .4, sz: .4 },
    { type: 'human', name: 'H', pose: 'stand', rotY: 0 }
  ] });
  const top = eng.state.sceneObjects.find((o) => o.name === 'Top');
  const base = eng.state.sceneObjects.find((o) => o.name === 'Base');
  assert.equal(top.x, base.x);
  assert.equal(top.z, base.z);
  assert.ok(Math.abs(top.y - (base.y + 0.5 + 0.2)) < 1e-6);
  const h = eng.state.sceneObjects.find((o) => o.name === 'H');
  assert.ok(h.y < 0, 'human implicit snapGround');
  // pose alias / lib names / SIT normalization
  eng.loadScene({ objects: [{ type: 'human', name: 'H2', pose: 'SIT' }, { type: 'human', name: 'H3', pose: 'hips' }] });
  assert.equal(eng.state.sceneObjects[0].pose, 'sit');
  assert.ok(eng.state.sceneObjects[1].joints.lArmSpread === 44);
  // lib_sit materialized hipDropOverride
  eng.loadScene({ objects: [{ type: 'human', name: 'S', pose: 'lib_sit' }] });
  assert.equal(eng.state.sceneObjects[0].pose, 'stand');
  assert.ok(eng.state.sceneObjects[0].hipDropOverride < 0);
  assert.equal(eng.state.sceneObjects[0].poseLabel, '标准端坐');
});

test('loadScene vs loadProject/serialize roundtrip and light aliases', () => {
  const eng = Engine.create(catalog());
  eng.loadScene({ projA: 'rect_1pt', yaw: 0, pitch: 0, roll: 0, light: { clockDeg: 10, elevation_deg: 44, colorTemp: 'amber_dusk' }, lightElevDeg: 20 });
  assert.equal(eng.state.lightElevDeg, 44);
  assert.equal(eng.state.lightColorTemp, 'amber_dusk');
  assert.equal(eng.state.yaw, 0);
  eng.applyColorTheme('blueprint');
  eng.state.show.thirds = true;
  eng.loadScenePreset('human_scale');
  eng.state.selectedObjectId = eng.state.sceneObjects[0].id;
  eng.state.sceneObjects[0].joints.headYaw = 33;
  eng.state.layout2dBoxes.push({ id: 'l1', kind: 'text_title', layer: 'front', label: 'T', nx1: .1, ny1: .1, nx2: .5, ny2: .2, text: 'hello' });
  eng.state.refOpacity = 0.55; eng.state.poseStudioOpen = true;
  eng.state.selectedObjectId = eng.state.sceneObjects[1].id;
  eng.state.selectedObjectIds = [eng.state.sceneObjects[1].id, eng.state.sceneObjects[2].id];
  const proj = eng.serializeProject('测试');
  assert.equal(proj.schema_version, 4);
  assert.equal(proj.name, '测试');
  const eng2 = Engine.create(catalog());
  eng2.loadProject(proj);
  assert.equal(eng2.state.sceneObjects.length, 4);
  assert.equal(eng2.state.sceneObjects[0].joints.headYaw, 33);
  assert.equal(eng2.state.show.thirds, true);
  assert.equal(eng2.state.layout2dBoxes[0].text, 'hello');
  const transfer = eng2.compile(1024,1536,{includeSources:true}).moss_draft_skeleton.items;
  assert.equal(transfer.find(item => item.sourceId === 'l1').text, 'hello');
  assert.ok(transfer.some(item => item.number === 1 && item.sourceId));
  assert.ok(eng2.compile(1024,1536).moss_draft_skeleton.items.every(item => !('sourceId' in item)));
  assert.equal(eng2.state.refOpacity, 0.55);
  assert.equal(eng2.state.poseStudioOpen, true);
  assert.equal(eng2.state.selectedObjectId, eng.state.selectedObjectId);
  assert.deepEqual(eng2.state.selectedObjectIds, eng.state.selectedObjectIds);
  close(eng2.serializeScene(), eng.serializeScene(), 1e-9, 'roundtrip');
  // stackOn serialize uses public stackOn
  eng.loadScene({ objects: [{ type: 'box', name: 'B', x: 0, y: 0, z: 0 }, { type: 'box', name: 'T', stackOn: 'B' }] });
  const ser = eng.serializeScene();
  assert.equal(ser.objects[1].stackOn, 'B');
  assert.equal(eng.serializeScene().objects[0]._stackOn, undefined);
});

test('loadScene reset:false and 3D mode / view presets', () => {
  const eng = Engine.create(catalog());
  eng.loadScene({ yaw: 12, fov: 100 });
  eng.loadScene({ roll: 5, reset: false });
  assert.equal(eng.state.yaw, 12);
  assert.equal(eng.state.roll, 5);
  const cat = catalog();
  eng.loadScene({ projA: 'stereographic', fov: 150 });
  eng.setCanvasMode('3d');
  assert.equal(eng.state.projA, 'rect_3pt');
  assert.equal(eng.state.fov, 72);
  assert.equal(eng.state.yaw, 32);
  assert.equal(eng.state.pitch, -24);
  const v = cat.views.views.find((x) => x.id === 'rooftop170');
  eng.applyView({ patch: v.patch });
  assert.equal(eng.state.projA, 'stereographic');
  assert.equal(eng.state.pitch, -48);
  assert.equal(eng.state.camMode, 'free');
  assert.ok(Math.abs(eng.state.freeCamPos.y - (-1.45 + 2.6 / (1.70 / 2.12))) < 1e-6);
  assert.equal(eng.state.freeCamPos.x, -1.4);
  const v4 = cat.views.views.find((x) => x.id === '4pt');
  eng.state.roll = 17;
  eng.applyView({ patch: v4.patch });
  assert.equal(eng.state.roll, 17);
  // selectProjection side effects
  eng.selectProjection('rect_2pt');
  assert.equal(eng.state.yaw, 32);
  assert.equal(eng.state.pitch, 0);
  assert.equal(eng.state.roll, 0);
});

test('runtime API createFrustumApi / renderDataURL / runShot with fake canvas', () => {
  const eng = Engine.create(catalog());
  const api = Engine.createFrustumApi(eng, { makeCanvas: fakeCanvas });
  assert.equal(api.listProjections().length, 27);
  assert.equal(api.listPoses().legacy.length, 9);
  api.loadScene({ projA: 'rect_1pt', objects: [{ type: 'box', name: 'X', x: 0, y: 0, z: 1 }] });
  const comp = api.compile(640, 480);
  assert.ok(comp.moss_draft_skeleton);
  const layout = api.compileLayout(640, 480);
  assert.equal('moss_draft_skeleton' in layout, false);
  const url = api.renderDataURL({ width: 320, height: 240, renderMode: 'depth' });
  assert.ok(url.startsWith('data:image/png;base64,'));
  const shot = api.runShot({ projA: 'rect_1pt', objects: [{ type: 'box', name: 'X', x: 0, y: 0, z: 1 }] }, 640, 480, [{ renderMode: 'standard' }, { renderMode: 'depth' }]);
  assert.ok(shot.compiled && shot.renders.standard && shot.renders.depth);
  assert.ok(api.exportSVG({ width: 800, height: 600 }).includes('<svg'));
  assert.ok(api.buildAiCameraPrompt().includes('Camera & Perspective Reference'));
  const proj = api.serializeProject('x');
  api.loadProject(proj);
  assert.equal(api.getState().objectCount, 1);
  api.setCatalog(catalog());
  assert.ok(api.getCatalog().projections.length >= 27);
});
