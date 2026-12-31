/* 构图预演（previz）前端交互：Frustum 3D + 工程库/扩展库 + 外部姿势参考库（试验版） */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const api = (path, opts) => window.BridgeSDK.api(path, opts);
  const UNIT_TO_M = 1.70 / 2.12;
  const GROUND_Y = -1.45;
  const MIRROR_MAP = {
    lLegPitch: 'rLegPitch', rLegPitch: 'lLegPitch', lLegSpread: 'rLegSpread', rLegSpread: 'lLegSpread',
    lLegTwist: 'rLegTwist', rLegTwist: 'lLegTwist', lKnee: 'rKnee', rKnee: 'lKnee',
    lKneeSwing: 'rKneeSwing', rKneeSwing: 'lKneeSwing', lArmPitch: 'rArmPitch', rArmPitch: 'lArmPitch',
    lArmSpread: 'rArmSpread', rArmSpread: 'lArmSpread', lArmTwist: 'rArmTwist', rArmTwist: 'lArmTwist',
    lElbow: 'rElbow', rElbow: 'lElbow', lElbowSwing: 'rElbowSwing', rElbowSwing: 'lElbowSwing'
  };
  const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];

  let catalog = null;
  let engine = null;
  let frustumApi = null;
  let role = { admin: false, localAdmin: false, viewer: false };
  let currentProjectId = null;
  let currentProjectName = '';
  let poseLibCat = 'all';
  let modules = {};
  let strokeUndo = [];
  let strokeRedo = [];
  let canvasCtx = null;
  let toastTimer = 0;

  function h(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }
  function toast(msg) {
    const t = $('toast');
    t.textContent = String(msg);
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2400);
  }
  function notice(msg) {
    const n = $('pvNotice');
    if (!msg) { n.hidden = true; return; }
    n.textContent = String(msg);
    n.hidden = false;
  }
  function option(sel, value, label, selected) {
    const o = document.createElement('option');
    o.value = value; o.textContent = label;
    if (selected) o.selected = true;
    sel.appendChild(o);
    return o;
  }
  function downloadBlob(name, blob) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.download = name; a.href = url;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function downloadText(name, text, type) {
    downloadBlob(name, new Blob([text], { type: type || 'application/json;charset=utf-8' }));
  }
  function copyText(text, okMsg) {
    const done = () => { if (okMsg) toast(okMsg); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else fallbackCopy(text, done);
  }
  function fallbackCopy(text, done) {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); done(); } catch (_) { toast('复制失败，请手动复制'); }
    ta.remove();
  }
  function readFileText(file, limit) {
    return new Promise((resolve, reject) => {
      if (!file) return reject(new Error('未选择文件'));
      if (file.size > limit) return reject(new Error('文件超过大小上限'));
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('读取文件失败'));
      reader.readAsText(file, 'utf-8');
    });
  }
  function currentHuman() {
    return engine.state.sceneObjects.find((o) => o.id === engine.state.selectedObjectId && o.type === 'human') || null;
  }
  function selectedObject() {
    return engine.state.sceneObjects.find((o) => o.id === engine.state.selectedObjectId) || null;
  }
  function render() { engine.needsRender = true; }
  function stackSelected() {
    const s = engine.state;
    if (!s || s.selectedObjectIds.length < 2) {
      toast('请先按住 Shift 多选至少 2 个物体（例如底下的立方体/平面 + 上面的人偶）');
      return;
    }
    engine.pushSceneUndo();
    const res = engine.snapSelectedOntoBase();
    if (!res || !res.ok) { toast((res && res.message) || '吸附失败'); return; }
    syncSceneObjectUI(); render();
    toast(`已将 ${res.uppers.join('、')} 精准吸附到 ${res.base} 顶面！`);
  }
  function legacyNames() {
    const map = {};
    (catalog.poses.legacy || []).forEach((p) => { map[p.id] = p.name; });
    return map;
  }

  // ======================= catalog / modules =======================
  function refreshCatalogFromServer() {
    return api('/api/previz/v1/catalog').then((cat) => {
      catalog = cat;
      engine.setCatalog(cat);
      window.Previz.catalog = cat;
      populateStaticSelects();
      renderProjectionList($('projSearch').value);
      renderQuickProjections();
      renderAnglePresets();
      renderMossCamPresets();
      renderScenePresets();
      renderQuickPoses();
      renderPoseLibrary();
      renderCustomViews();
      updateHud();
      return cat;
    });
  }
  function populateStaticSelects() {
    const pb = $('projBSelect');
    clear(pb);
    catalog.projections.forEach((p) => option(pb, p.id, p.cat + ' · ' + p.name, p.id === engine.state.projB));
    const lo = catalog.render_modes.light_options;
    const ls = $('pvLightShape'); clear(ls); lo.shapes.forEach((s) => option(ls, s, s));
    const li = $('pvLightIntensity'); clear(li); lo.intensities.forEach((s) => option(li, s, s));
    const lh = $('pvLightHardness'); clear(lh); option(lh, '', '自动');
    ['crisp_edge', 'soft_penumbra', 'soft_wrap'].forEach((s) => option(lh, s, s));
    const lc = $('pvLightColorTemp'); clear(lc); lo.color_temps.forEach((s) => option(lc, s, s));
  }
  function renderModules() {
    const tabs = $('pvModuleTabs'); clear(tabs);
    (catalog.modules || []).forEach((m, idx) => {
      const b = h('button', 'mod-tab' + (idx === 0 ? ' active' : ''), m.name);
      b.type = 'button';
      b.addEventListener('click', () => openModule(m.id));
      tabs.appendChild(b);
    });
  }
  function openModule(id) {
    if (id === 'frustum3d' || !modules[id]) { toast(id === 'frustum3d' ? '当前模块：Frustum 3D' : '该模块尚未安装处理器'); return; }
    toast('模块已注册，但当前页面未提供渲染器');
  }

  // ======================= sync UI =======================
  function updateHud() {
    const s = engine.state;
    const pA = engine.state.projA;
    const proj = catalog.projections.find((p) => p.id === pA) || { name: pA };
    const pB = catalog.projections.find((p) => p.id === s.projB) || { name: s.projB };
    $('hudProjName').textContent = s.blendEnabled ? `${proj.name} ↔ ${pB.name}` : proj.name;
    const badge = $('hudBlendBadge');
    badge.hidden = !s.blendEnabled;
    if (s.blendEnabled) badge.textContent = `混合 ${Math.round(s.blendWeight * 100)}%`;
    const eqMm = s.fov >= 175 ? '鱼眼' : `${Math.max(6, Math.round(18 / Math.tan((s.fov * 0.5) * Math.PI / 180)))}mm`;
    $('hudFov').textContent = `FOV ${s.fov}° (${eqMm})`;
    $('hudAngles').textContent = `Y:${Math.round(s.yaw)}° P:${Math.round(s.pitch)}° R:${Math.round(s.roll)}°`;
    const count = s.canvasMode === '3d' ? s.strokes3D.length : s.sphereStrokes.length;
    $('hudStrokeCount').textContent = `${s.canvasMode === '3d' ? '3D笔触' : '球面笔触'}: ${count}`;
  }
  function syncCameraUI() {
    const s = engine.state;
    $('fovSlider').value = s.fov; $('fovVal').textContent = `${s.fov}°`;
    $('camDistSlider').value = s.camDist; $('camDistVal').textContent = `${(s.camDist * UNIT_TO_M).toFixed(2)}m`;
    $('yawSlider').value = Math.round(s.yaw); $('yawVal').textContent = `${Math.round(s.yaw)}°`;
    $('pitchSlider').value = Math.round(s.pitch); $('pitchVal').textContent = `${Math.round(s.pitch)}°`;
    $('rollSlider').value = Math.round(s.roll); $('rollVal').textContent = `${Math.round(s.roll)}°`;
    $('blendEnableChk').checked = s.blendEnabled;
    $('blendWeightSlider').value = s.blendWeight; $('blendWeightVal').textContent = `${Math.round(s.blendWeight * 100)}%`;
    $('blendControls').classList.toggle('dim', !s.blendEnabled);
    $('blendControls').style.pointerEvents = s.blendEnabled ? '' : 'none';
    $('projBSelect').value = s.projB;
    $('camModeOrbitBtn').classList.toggle('active', s.camMode !== 'free');
    $('camModeFreeBtn').classList.toggle('active', s.camMode === 'free');
    $('freeCamControls').hidden = s.camMode !== 'free';
    $('snapToggleBtn').classList.toggle('active', !!s.snapAxis);
    syncFreeCamUI();
    updateHud();
  }
  function syncFreeCamUI() {
    const s = engine.state;
    const hM = Math.max(0.05, (s.freeCamPos.y - GROUND_Y) * UNIT_TO_M);
    $('freeCamYSlider').value = hM.toFixed(2); $('freeCamYVal').textContent = `${hM.toFixed(2)}m`; $('freeCamHReadout').textContent = `${hM.toFixed(2)}m`;
    $('freeCamZSlider').value = s.freeCamPos.z.toFixed(1); $('freeCamZVal').textContent = s.freeCamPos.z.toFixed(1);
    $('freeCamXSlider').value = s.freeCamPos.x.toFixed(1); $('freeCamXVal').textContent = s.freeCamPos.x.toFixed(1);
    $('clampGroundChk').checked = !!s.clampAboveGround;
  }
  function syncLightUI() {
    const info = engine.getLightInfo();
    const s = engine.state;
    $('lightClockVal').textContent = `${info.clock} (${info.light_role})`;
    $('lightElevVal').textContent = `${info.elevation_deg}°`;
    $('lightSummaryBadge').textContent = `${info.clock} · ${info.elevation_deg}°`;
    $('lightClockSlider').value = s.lightClockDeg;
    $('lightElevSlider').value = s.lightElevDeg;
    $('pvLightShape').value = s.lightShape;
    $('pvLightIntensity').value = s.lightIntensity;
    $('pvLightHardness').value = s.lightHardness;
    $('pvLightColorTemp').value = s.lightColorTemp;
  }
  function syncThemeUI() {
    const s = engine.state;
    $('showXChk').checked = s.show.x; $('showYChk').checked = s.show.y; $('showZChk').checked = s.show.z;
    $('showHorizonChk').checked = s.show.horizon; $('showFovRingsChk').checked = s.show.fovRings;
    $('showDiagChk').checked = s.show.diag; $('showVPChk').checked = s.show.vp;
    $('colorXInput').value = s.colors.x; $('colorYInput').value = s.colors.y; $('colorZInput').value = s.colors.z;
    $('colorHorizonInput').value = s.colors.horizon; $('colorFovInput').value = s.colors.fov; $('colorDiagInput').value = s.colors.diag;
    $('showCubesChk').checked = s.show.cubes; $('cubeSolidChk').checked = s.show.cubeSolid;
    $('showGroundGridChk').checked = s.show.groundGrid; $('showShadowChk').checked = s.show.shadow;
    $('showThirdsChk').checked = s.show.thirds; $('showCenterCrossChk').checked = s.show.centerCross;
    $('showBboxOverlayChk').checked = !!s.showBboxOverlay;
    $('gridDensitySlider').value = s.gridDensity; $('gridDensityVal').textContent = `${s.gridDensity} 份`;
    $('gridOpacitySlider').value = s.gridOpacity; $('gridOpacityVal').textContent = `${Math.round(s.gridOpacity * 100)}%`;
    $('gridWidthSlider').value = s.gridWidth; $('gridWidthVal').textContent = `${Number(s.gridWidth).toFixed(1)}px`;
    $('cubeOpacitySlider').value = s.cubeOpacity; $('cubeOpacityVal').textContent = `${Math.round(s.cubeOpacity * 100)}%`;
    $('refOpacitySlider').value = s.refOpacity; $('refOpacityVal').textContent = `${Math.round(s.refOpacity * 100)}%`;
    $('brushSizeSlider').value = s.brushSize; $('brushSizeLabel').textContent = `${s.brushSize}px`;
    $('customStrokeColor').value = s.strokeColor;
    $('cropRatioSelect').value = s.cropRatio;
    $('mossResSelect').value = s.mossRes || '1024x1536'; $('topMossResSelect').value = s.mossRes || '1024x1536';
    $('layout2dTypeSelect').value = s.layout2dKind || 'text_title';
    $('layout2dLayerSelect').value = s.layout2dLayer || 'front';
  }
  function syncCanvasModeUI() {
    const s = engine.state;
    const is3D = s.canvasMode === '3d';
    $('modeSphereBtn').classList.toggle('active', !is3D);
    $('mode3DBtn').classList.toggle('active', is3D);
    $('planeControlBar').hidden = !is3D;
    for (const b of document.querySelectorAll('.plane-btn')) b.classList.toggle('active', b.dataset.plane === s.activePlane);
    $('planeOffsetSlider').value = s.planeOffset; $('planeOffsetVal').textContent = Number(s.planeOffset).toFixed(1);
  }
  function syncSceneObjectUI() {
    const s = engine.state;
    const listEl = $('sceneObjectList');
    $('sceneObjCount').textContent = `${s.sceneObjects.length} 个`;
    s.selectedObjectIds = s.selectedObjectIds.filter((id) => s.sceneObjects.some((o) => o.id === id));
    if (s.selectedObjectId && !s.selectedObjectIds.includes(s.selectedObjectId)) s.selectedObjectIds.push(s.selectedObjectId);
    if (s.selectedObjectId && !s.sceneObjects.some((o) => o.id === s.selectedObjectId)) s.selectedObjectId = null;
    clear(listEl);
    s.sceneObjects.forEach((obj) => {
      const row = h('div', 'list-row' + (obj.id === s.selectedObjectId ? ' active' : (s.selectedObjectIds.includes(obj.id) ? ' multi' : '')));
      const icon = obj.type === 'human' ? '🧍' : (obj.type === 'plane' ? '▭' : (obj.type === 'frame' ? '▣' : '🧊'));
      row.appendChild(h('span', 'grow truncate', `${icon} ${obj.name}`));
      const del = h('button', 'mini-del', '×'); del.type = 'button'; del.title = '删除';
      del.addEventListener('click', (ev) => { ev.stopPropagation(); engine.pushSceneUndo(); engine.deleteObject(obj.id); syncSceneObjectUI(); render(); });
      row.appendChild(del);
      row.addEventListener('click', (ev) => {
        if (ev.shiftKey) {
          if (s.selectedObjectIds.includes(obj.id)) {
            s.selectedObjectIds = s.selectedObjectIds.filter((x) => x !== obj.id);
            s.selectedObjectId = s.selectedObjectIds[s.selectedObjectIds.length - 1] || null;
          } else { s.selectedObjectIds.push(obj.id); s.selectedObjectId = obj.id; }
        } else { s.selectedObjectId = obj.id; s.selectedObjectIds = [obj.id]; }
        syncSceneObjectUI(); render();
      });
      listEl.appendChild(row);
    });
    const sel = selectedObject();
    const showFloat = !!sel && s.canvasMode !== '3d';
    $('objInspectorBox').hidden = !sel;
    $('objectControlBar').hidden = !showFloat;
    if (sel) {
      $('inspObjName').textContent = sel.name;
      const lbl = $('inspObjLabel');
      if (document.activeElement !== lbl) lbl.value = sel.name;
      $('selObjTitle').textContent = `${sel.type === 'human' ? '🧍 ' : (sel.type === 'plane' ? '▭ ' : '🧊 ')}${sel.name}${s.selectedObjectIds.length > 1 ? ` (+${s.selectedObjectIds.length - 1})` : ''}`;
      const canStack = s.selectedObjectIds.length >= 2;
      $('quickStackBtn').hidden = !canStack; $('inspStackBtn').hidden = !canStack;
      $('flipPlaneBtn').hidden = sel.type !== 'plane';
      $('inspObjX').value = Number(sel.x).toFixed(2); $('inspObjY').value = Number(sel.y).toFixed(2); $('inspObjZ').value = Number(sel.z).toFixed(2);
      $('inspRotSlider').value = sel.rotY || 0; $('inspRotVal').textContent = `${Math.round(sel.rotY || 0)}°`;
      $('inspRotXSlider').value = sel.rotX || 0; $('inspRotXVal').textContent = `${Math.round(sel.rotX || 0)}°`;
      $('inspRotZSlider').value = sel.rotZ || 0; $('inspRotZVal').textContent = `${Math.round(sel.rotZ || 0)}°`;
      $('inspScaleSlider').value = sel.scale || 1; $('inspScaleVal').textContent = `${Number(sel.scale || 1).toFixed(2)}x`;
      $('quickObjY').value = sel.y; $('quickObjRot').value = sel.rotY || 0; $('quickObjScale').value = sel.scale || 1;
      const isHuman = sel.type === 'human';
      $('inspBoxDimRow').hidden = isHuman; $('inspPoseRow').hidden = !isHuman;
      $('quickObjPose').hidden = !isHuman; $('openPoseLibBarBtn').hidden = !isHuman; $('togglePoseStudioBtn').hidden = !isHuman;
      if (!isHuman && s.poseStudioOpen) setPoseStudioOpen(false);
      if (!isHuman) {
        $('inspBoxW').value = Number(sel.sx || 1.15).toFixed(2); $('inspBoxH').value = Number(sel.sy || 1.15).toFixed(2); $('inspBoxD').value = Number(sel.sz || 1.15).toFixed(2);
      } else {
        $('quickObjPose').value = sel.pose || 'stand';
        const pn = legacyNames();
        for (const b of document.querySelectorAll('.pose-btn')) b.classList.toggle('active', b.dataset.pose === sel.pose);
        $('inspHeightCm').value = sel.height_cm || Math.round((sel.scale || 1) * 170);
        const j = sel.joints || {};
        $('jHeadYaw').value = j.headYaw || 0; $('jHeadPitch').value = j.headPitch || 0; $('jTorsoPitch').value = j.torsoPitch || 0;
        $('jLArm').value = j.lArmPitch ?? j.lArm ?? 0; $('jRArm').value = j.rArmPitch ?? j.rArm ?? 0;
        $('jLLeg').value = j.lLegPitch ?? j.lLeg ?? 0; $('jRLeg').value = j.rLegPitch ?? j.rLeg ?? 0;
        syncPoseStudioUI();
      }
    } else if (s.poseStudioOpen) setPoseStudioOpen(false);
    syncCanvasModeUI();
  }
  const POSE_CONTROLS = [
    ['pLLegPitch', 'lLegPitch'], ['pLLegSpread', 'lLegSpread'], ['pLLegTwist', 'lLegTwist'],
    ['pLKnee', 'lKnee'], ['pLKneeSwing', 'lKneeSwing'], ['pRLegPitch', 'rLegPitch'],
    ['pRLegSpread', 'rLegSpread'], ['pRLegTwist', 'rLegTwist'], ['pRKnee', 'rKnee'],
    ['pRKneeSwing', 'rKneeSwing'], ['pLArmPitch', 'lArmPitch'], ['pLArmSpread', 'lArmSpread'],
    ['pLArmTwist', 'lArmTwist'], ['pLElbow', 'lElbow'], ['pLElbowSwing', 'lElbowSwing'],
    ['pRArmPitch', 'rArmPitch'], ['pRArmSpread', 'rArmSpread'], ['pRArmTwist', 'rArmTwist'],
    ['pRElbow', 'rElbow'], ['pRElbowSwing', 'rElbowSwing'], ['pHeadYaw', 'headYaw'],
    ['pHeadPitch', 'headPitch'], ['pHeadRoll', 'headRoll'], ['pTorsoPitch', 'torsoPitch'],
    ['pTorsoRoll', 'torsoRoll'], ['pTorsoYaw', 'torsoYaw'],
  ];

  function syncPoseStudioUI() {
    const sel = currentHuman(); if (!sel) return;
    const j = sel.joints || engine.defaultJoints();
    for (const [id, key] of POSE_CONTROLS) {
      const value = Math.round(j[key] || 0);
      $(id).value = value;
      const label = $('val' + id.slice(1));
      if (label) label.textContent = value + '°';
    }
  }
  function syncLayout2DUI() {
    const el = $('layout2dList'); clear(el);
    const boxes = engine.state.layout2dBoxes;
    if (!boxes.length) { el.textContent = '暂无 2D 占位框，按 T 在画布拖拽添加'; return; }
    boxes.forEach((b) => {
      const row = h('div', 'list-row');
      row.appendChild(h('span', 'grow truncate mono', b.label));
      const tg = h('button', 'btn tiny', b.layer === 'behind' ? '后层' : '前层'); tg.type = 'button';
      tg.addEventListener('click', () => { b.layer = b.layer === 'behind' ? 'front' : 'behind'; syncLayout2DUI(); render(); });
      const del = h('button', 'mini-del', '×'); del.type = 'button';
      del.addEventListener('click', () => { engine.state.layout2dBoxes = boxes.filter((x) => x.id !== b.id); syncLayout2DUI(); render(); });
      row.appendChild(tg); row.appendChild(del); el.appendChild(row);
    });
  }
  function syncControlsFromState() {
    syncCameraUI(); syncLightUI(); syncThemeUI(); syncCanvasModeUI(); syncSceneObjectUI(); syncLayout2DUI();
  }
  function syncAll() { syncControlsFromState(); renderProjectionList($('projSearch').value); renderQuickProjections(); renderAnglePresets(); renderMossCamPresets(); renderScenePresets(); renderQuickPoses(); renderCustomViews(); renderPoseLibrary(); updateHud(); }

  // ======================= dynamic lists =======================
  function renderProjectionList(filter) {
    const container = $('projectionList'); clear(container);
    const q = String(filter || '').trim().toLowerCase();
    const cats = [...new Set(catalog.projections.map((p) => p.cat))];
    cats.forEach((cat) => {
      const items = catalog.projections.filter((p) => p.cat === cat && (!q || p.name.toLowerCase().includes(q) || cat.toLowerCase().includes(q) || p.id.includes(q)));
      if (!items.length) return;
      const group = h('div', 'proj-group');
      group.appendChild(h('div', 'group-title', `${cat} (${items.length})`));
      items.forEach((p) => {
        const b = h('button', 'proj-btn' + (p.id === engine.state.projA ? ' active' : ''));
        b.type = 'button';
        b.appendChild(h('span', '', p.name));
        b.appendChild(h('span', 'mono muted', `${p.maxFov}°`));
        b.addEventListener('click', () => {
          engine.selectProjection(p.id);
          syncCameraUI(); renderProjectionList($('projSearch').value); render();
        });
        group.appendChild(b);
      });
      container.appendChild(group);
    });
  }
  function viewsByCat(cat) { return (catalog.views.items || []).filter((v) => v.cat === cat); }
  function renderQuickProjections() {
    const wrap = $('pvQuickProjections'); clear(wrap);
    viewsByCat('quick_projection').forEach((v) => {
      const b = h('button', 'quick-btn', v.name); b.type = 'button'; b.dataset.quick = v.id;
      b.addEventListener('click', () => {
        engine.state.blendEnabled = false; engine.state.blendWeight = 0;
        window.Previz.applyView(v);
        syncCameraUI(); renderProjectionList($('projSearch').value); render();
      });
      wrap.appendChild(b);
    });
  }
  function renderAnglePresets() {
    const wrap = $('pvAnglePresets'); clear(wrap);
    viewsByCat('camera_angle').forEach((v) => {
      const b = h('button', 'angle-btn', v.name); b.type = 'button'; b.dataset.angle = v.id;
      b.addEventListener('click', () => { window.Previz.applyView(v); syncCameraUI(); render(); });
      wrap.appendChild(b);
    });
  }
  function renderMossCamPresets() {
    const wrap = $('pvMossCamPresets'); clear(wrap);
    viewsByCat('moss_camera').forEach((v) => {
      const b = h('button', 'moss-cam-btn', v.name); b.type = 'button'; b.dataset.mossCam = v.id;
      b.addEventListener('click', () => {
        window.Previz.applyView(v);
        engine.state.camMode = (v.patch && v.patch.camMode) || engine.state.camMode;
        syncCameraUI(); renderProjectionList($('projSearch').value); render();
        if (v.toast) toast(v.toast);
      });
      wrap.appendChild(b);
    });
  }
  function renderPosePreviewViews() {
    const wrap = $('pvPosePreviewViews'); clear(wrap);
    wrap.appendChild(h('span', 'muted', '5视角:'));
    viewsByCat('pose_preview').forEach((v) => {
      const b = h('button', 'pview-btn', v.name.replace(/^斜前45°$/, '斜前45°')); b.type = 'button'; b.dataset.pview = v.id;
      b.addEventListener('click', () => { window.Previz.applyView(v); syncCameraUI(); render(); if (v.toast) toast(v.toast); });
      wrap.appendChild(b);
    });
  }
  function renderScenePresets() {
    const wrap = $('pvScenePresets'); clear(wrap);
    (catalog.scenes.items || []).forEach((sc) => {
      const b = h('button', 'scene-btn' + (sc.id === engine.state.scenePreset ? ' active' : ''), sc.name); b.type = 'button'; b.dataset.scene = sc.id;
      b.addEventListener('click', () => {
        engine.loadScenePreset(sc.id);
        syncSceneObjectUI(); renderScenePresets(); render();
        toast(`已切换场景：${sc.name}`);
      });
      wrap.appendChild(b);
    });
  }
  function renderQuickPoses() {
    const wrap = $('pvQuickPoses'); clear(wrap);
    const sel = $('quickObjPose'); clear(sel);
    (catalog.poses.legacy || []).forEach((p) => {
      const b = h('button', 'pose-btn', p.name); b.type = 'button'; b.dataset.pose = p.id;
      b.addEventListener('click', () => {
        const s = selectedObject(); if (!s || s.type !== 'human') return;
        engine.pushSceneUndo();
        s.pose = p.id; s.poseLabel = p.name; s.hipDropOverride = undefined;
        syncSceneObjectUI(); render();
      });
      wrap.appendChild(b);
      option(sel, p.id, p.name);
    });
  }
  function renderCustomViews() {
    const wrap = $('pvCustomViews'); clear(wrap);
    const custom = (catalog.views.custom || []);
    if (!custom.length) { wrap.appendChild(h('span', 'muted', '暂无收藏视角')); return; }
    custom.forEach((v) => {
      const b = h('button', 'btn small', v.name); b.type = 'button';
      b.addEventListener('click', () => { window.Previz.applyView(v); syncCameraUI(); render(); if (v.toast) toast(v.toast); });
      wrap.appendChild(b);
      if (role.admin) {
        const del = h('button', 'mini-del', '×'); del.type = 'button'; del.title = '删除自定义视角';
        del.addEventListener('click', async () => { try { await api('/api/previz/v1/library/delete', { method: 'POST', body: JSON.stringify({ kind: 'view', id: v.id }) }); await refreshCatalogFromServer(); toast('已删除自定义视角'); } catch (e) { toast(e.message); } });
        wrap.appendChild(del);
      }
    });
  }
  function renderPoseLibrary() {
    const grid = $('poseLibGrid'); clear(grid);
    const tabs = $('poseLibCatTabs'); clear(tabs);
    const allPoses = [...(catalog.poses.library || []), ...(engine.state.customPoses || [])];
    $('poseLibCountBadge').textContent = `${allPoses.length} 套`;
    const cats = [{ id: 'all', name: '全部' }, ...(catalog.poses.categories || []).filter((c) => c.id !== 'custom')];
    cats.forEach((c) => {
      const b = h('button', 'pcat-btn' + (poseLibCat === c.id ? ' active' : ''), c.name); b.type = 'button'; b.dataset.pcat = c.id;
      b.addEventListener('click', () => { poseLibCat = c.id; renderPoseLibrary(); });
      tabs.appendChild(b);
    });
    const q = String($('poseLibSearch').value || '').trim().toLowerCase();
    const filtered = allPoses.filter((p) => {
      const catOk = poseLibCat === 'all' || p.cat === poseLibCat;
      const qOk = !q || p.name.toLowerCase().includes(q) || String(p.tag || '').toLowerCase().includes(q);
      return catOk && qOk;
    });
    if (!filtered.length) { grid.appendChild(h('div', 'empty', '没有匹配的姿势')); return; }
    const catNames = Object.fromEntries((catalog.poses.categories || []).map((c) => [c.id, c.name]));
    filtered.forEach((item) => {
      const card = h('div', 'pose-card');
      const head = h('div', 'pose-head');
      head.appendChild(h('strong', '', item.name));
      head.appendChild(h('span', 'pill', catNames[item.cat] || '姿势'));
      card.appendChild(head);
      card.appendChild(h('div', 'muted small', item.tag || '360° 球关节可微调'));
      card.addEventListener('click', () => applyPosePreset(item));
      if (item.custom && role.admin) {
        const del = h('button', 'mini-del', '×'); del.type = 'button'; del.title = '删除自定义姿势';
        del.addEventListener('click', (ev) => {
          ev.stopPropagation();
          api('/api/previz/v1/library/delete', { method: 'POST', body: JSON.stringify({ kind: 'pose', id: item.id }) })
            .then(() => refreshCatalogFromServer()).then(() => toast('已删除自定义姿势')).catch((e) => toast(e.message));
        });
        card.appendChild(del);
      }
      grid.appendChild(card);
    });
  }
  function applyPosePreset(item) {
    let sel = currentHuman();
    if (!sel) { sel = engine.state.sceneObjects.find((o) => o.type === 'human'); }
    if (!sel) {
      sel = engine.createSceneObject('human', { x: 0, y: -0.35, z: 0, pose: 'stand' });
      engine.state.sceneObjects.push(sel);
    }
    engine.pushSceneUndo();
    engine.state.selectedObjectId = sel.id; engine.state.selectedObjectIds = [sel.id];
    sel.pose = 'stand'; sel.poseLabel = item.name;
    sel.hipDropOverride = typeof item.hipDrop === 'number' ? item.hipDrop : 0;
    sel.joints = { ...engine.defaultJoints(), ...(item.j || {}) };
    if (sel.hipDropOverride <= 0.05) engine.snapObjectToGround(sel);
    syncSceneObjectUI(); render(); toast(`已应用姿势：${item.name}`);
  }

  // ======================= pointer interactions =======================
  let pointerDown = false, isOrbiting = false, isPanning = false, isDollying = false, spacePressed = false;
  let lastPt = null, activeStroke = null, lineStartWorld = null;
  let draggingObj = null, dragStartObjPos = null, dragStartPlaneHit = null, activeLayout2D = null;
  let activeGizmoAxis = null, activeJointHandle = null, activeJointRing = null;
  let canvas = null;

  function canvasPos(ev) {
    const rect = canvas.getBoundingClientRect();
    return { x: ev.clientX - rect.left, y: ev.clientY - rect.top, w: rect.width, h: rect.height };
  }
  function jointCfgFor(key) { return engine.JOINT_CONFIG[key] || null; }
  function hitTestGizmo(x, y) {
    const g = engine.ui.lastGizmoGeometry;
    if (!g) return null;
    const o = g.origin;
    if (Math.hypot(x - o.x, y - o.y) <= 11) return 'center';
    if (g.mode === 'rotate') {
      for (const p of g.ringPts) if (Math.hypot(x - p.x, y - p.y) <= 12) return 'rotY';
      return null;
    }
    let best = null, bestD = 12;
    g.axes.forEach((a) => {
      const dx = a.tipX - o.x, dy = a.tipY - o.y;
      const len2 = dx * dx + dy * dy || 1;
      const t = Math.max(0.12, Math.min(1.15, ((x - o.x) * dx + (y - o.y) * dy) / len2));
      const px = o.x + dx * t, py = o.y + dy * t;
      const d = Math.hypot(x - px, y - py);
      if (d < bestD) { bestD = d; best = a.axis; }
    });
    return best;
  }
  function hitJointPill(x, y) {
    const jg = engine.ui.lastJointGizmo;
    if (!jg) return null;
    for (const pill of jg.pills) if (x >= pill.x && x <= pill.x + pill.w && y >= pill.y && y <= pill.y + pill.h) return pill.axis;
    return null;
  }
  function hitJointHandle(x, y) {
    const hs = engine.ui.lastJointHandles || [];
    return hs.find((p) => p.isPrimary && Math.hypot(p.x - x, p.y - y) <= 16) || hs.find((p) => Math.hypot(p.x - x, p.y - y) <= 16) || null;
  }
  function applyJointKey(sel, cfg, key, delta, sign, dx, dy) {
    if (!key) return 0;
    const j = sel.joints;
    const w180 = (v) => ((v + 180) % 360 + 360) % 360 - 180;
    j[key] = w180((j[key] || 0) + delta * sign);
    if (engine.state.mirrorPose && cfg.mirror && MIRROR_MAP[key]) j[MIRROR_MAP[key]] = j[key];
    return Math.round(j[key]);
  }
  function onPointerDown(ev) {
    if (ev.button === 1) ev.preventDefault();
    try { canvas.setPointerCapture(ev.pointerId); } catch (_) {}
    const pos = canvasPos(ev);
    pointerDown = true; lastPt = pos;
    const s = engine.state;
    if (ev.button === 0 && (engine.ui.lastCompassHits || []).length) {
      const hitC = engine.ui.lastCompassHits.find((c) => Math.hypot(c.x - pos.x, c.y - pos.y) <= 10);
      if (hitC) {
        s.yaw = hitC.yaw; s.pitch = hitC.pitch; s.roll = 0;
        syncCameraUI(); render(); pointerDown = false; toast(`视角已对齐 ${hitC.label} 轴视图`); return;
      }
    }
    if (ev.button === 0 && !spacePressed && s.poseStudioOpen) {
      const sel = currentHuman();
      if (sel) {
        const pill = hitJointPill(pos.x, pos.y);
        if (pill) {
          engine.pushSceneUndo(); activeJointRing = pill; activeJointHandle = s.selectedJointKey; engine.ui.jointDeltaLabel = '';
          isOrbiting = false; canvas.style.cursor = 'ew-resize'; render(); return;
        }
        const hnd = hitJointHandle(pos.x, pos.y);
        if (hnd) {
          engine.pushSceneUndo(); s.selectedJointKey = hnd.key; activeJointHandle = hnd.key; activeJointRing = 'free'; engine.ui.jointDeltaLabel = '';
          isOrbiting = false; canvas.style.cursor = 'grabbing';
          const cfg = jointCfgFor(hnd.key);
          if (cfg) { const tb = document.querySelector(`.limb-tab-btn[data-limb-tab="${cfg.tab}"]`); if (tb) tb.click(); }
          render(); return;
        }
      }
    }
    if (ev.button === 0 && !spacePressed && !s.poseStudioOpen && s.tool === 'select' && engine.ui.lastGizmoGeometry) {
      const gh = hitTestGizmo(pos.x, pos.y);
      if (gh) {
        const obj = selectedObject();
        if (obj) {
          engine.pushSceneUndo(); activeGizmoAxis = gh; engine.ui.activeGizmoAxis = gh; draggingObj = obj;
          dragStartObjPos = { x: obj.x, y: obj.y, z: obj.z, rotY: obj.rotY || 0, scale: obj.scale || 1, sx: obj.sx, sy: obj.sy, sz: obj.sz };
          const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
          const frame = engine.getActiveFrameRect(pos.w, pos.h, false);
          const scale = engine.getScaleFactor(frame.fw, frame.fh);
          dragStartPlaneHit = engine.intersectScreenAtY(pos.x, pos.y, obj.y, basis, frame.fx + frame.fw / 2, frame.fy + frame.fh / 2, scale);
          engine.ui.gizmoDeltaLabel = ''; isOrbiting = false; canvas.style.cursor = 'grabbing'; render(); return;
        }
      }
    }
    if (ev.button === 1 || ev.button === 2 || (ev.button === 0 && (ev.altKey || spacePressed)) || s.tool === 'orbit') {
      if (ev.shiftKey && (ev.button === 1 || ev.button === 2 || spacePressed)) { isPanning = true; isOrbiting = false; isDollying = false; canvas.style.cursor = 'move'; }
      else if (ev.ctrlKey && ev.button === 1) { isDollying = true; isOrbiting = false; isPanning = false; canvas.style.cursor = 'ns-resize'; }
      else { isOrbiting = true; isPanning = false; isDollying = false; canvas.style.cursor = 'grabbing'; }
      return;
    }
    isOrbiting = false;
    const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
    const frame = engine.getActiveFrameRect(pos.w, pos.h, false);
    const scale = engine.getScaleFactor(frame.fw, frame.fh);
    const cx0 = frame.fx + frame.fw / 2, cy0 = frame.fy + frame.fh / 2;
    if (s.tool === 'layout2d') {
      const kind = $('layout2dTypeSelect').value, layer = $('layout2dLayerSelect').value;
      const nx = Math.max(0, Math.min(1, (pos.x - frame.fx) / frame.fw));
      const ny = Math.max(0, Math.min(1, (pos.y - frame.fy) / frame.fh));
      const count = s.layout2dBoxes.filter((b) => b.kind === kind).length + 1;
      const box = { id: `l2d_${Date.now()}`, kind, layer, label: count > 1 ? `${kind}_${count}` : kind, sx: nx, sy: ny, nx1: nx, ny1: ny, nx2: nx, ny2: ny };
      s.layout2dBoxes.push(box); activeLayout2D = box; syncLayout2DUI(); render(); return;
    }
    if (s.tool === 'select') {
      const hitId = engine.hitTestSceneObject(pos.x, pos.y);
      if (hitId) {
        if (ev.shiftKey) {
          if (s.selectedObjectIds.includes(hitId)) {
            s.selectedObjectIds = s.selectedObjectIds.filter((id) => id !== hitId);
            s.selectedObjectId = s.selectedObjectIds[s.selectedObjectIds.length - 1] || null;
          } else { s.selectedObjectIds.push(hitId); s.selectedObjectId = hitId; }
          syncSceneObjectUI(); render(); return;
        }
        if (!s.selectedObjectIds.includes(hitId)) s.selectedObjectIds = [hitId];
        s.selectedObjectId = hitId; syncSceneObjectUI();
        const obj = s.sceneObjects.find((o) => o.id === hitId);
        if (obj) {
          engine.pushSceneUndo(); draggingObj = obj;
          dragStartObjPos = { x: obj.x, y: obj.y, z: obj.z, rotY: obj.rotY || 0, scale: obj.scale || 1, sx: obj.sx, sy: obj.sy, sz: obj.sz };
          dragStartPlaneHit = engine.intersectScreenAtY(pos.x, pos.y, obj.y, basis, cx0, cy0, scale);
          canvas.style.cursor = 'move';
        }
        render(); return;
      }
      isOrbiting = true; canvas.style.cursor = 'grabbing'; return;
    }
    if (s.tool === 'eraser') { engine.eraseNear(pos.x, pos.y, pos.w, pos.h); return; }
    let worldPt = null;
    if (s.canvasMode === '3d') worldPt = engine.screenTo3DPlanePoint(pos.x, pos.y, basis, cx0, cy0, scale);
    else {
      const cd = engine.unprojectScreenToCamDir(pos.x, pos.y, cx0, cy0, scale);
      if (cd) worldPt = engine.normalize3(engine.camToWorld(cd, basis));
    }
    if (!worldPt) return;
    strokeRedo = [];
    activeStroke = { color: s.strokeColor, width: s.brushSize, plane: s.activePlane, points: [worldPt] };
    lineStartWorld = worldPt;
    if (s.canvasMode === '3d') s.strokes3D.push(activeStroke); else s.sphereStrokes.push(activeStroke);
    updateHud(); render();
  }
  function onPointerMove(ev) {
    const pos = canvasPos(ev);
    const s = engine.state;
    if (!pointerDown) {
      if ((engine.ui.lastCompassHits || []).some((c) => Math.hypot(c.x - pos.x, c.y - pos.y) <= 10)) { canvas.style.cursor = 'pointer'; return; }
      if (s.poseStudioOpen) {
        const rh = hitJointPill(pos.x, pos.y);
        if (rh !== engine.ui.hoveredJointRing) { engine.ui.hoveredJointRing = rh; render(); }
        if (rh) { canvas.style.cursor = 'grab'; return; }
        if ((engine.ui.lastJointHandles || []).some((p) => Math.hypot(p.x - pos.x, p.y - pos.y) <= 13)) { canvas.style.cursor = 'pointer'; return; }
      }
      if (!s.poseStudioOpen && s.tool === 'select' && engine.ui.lastGizmoGeometry) {
        const gh = hitTestGizmo(pos.x, pos.y);
        if (gh !== engine.ui.hoveredGizmoAxis) { engine.ui.hoveredGizmoAxis = gh; render(); }
        if (gh) { canvas.style.cursor = gh === 'rotY' ? 'ew-resize' : 'move'; return; }
      }
      updateCursor(); return;
    }
    if (activeGizmoAxis && draggingObj && engine.ui.lastGizmoGeometry) {
      const dx = pos.x - lastPt.x, dy = pos.y - lastPt.y;
      const o = engine.ui.lastGizmoGeometry.origin;
      if (activeGizmoAxis === 'rotY') {
        const a1 = Math.atan2(lastPt.y - o.y, lastPt.x - o.x), a2 = Math.atan2(pos.y - o.y, pos.x - o.x);
        let d = (a2 - a1) * 180 / Math.PI;
        if (d > 180) d -= 360; if (d < -180) d += 360;
        draggingObj.rotY = ((draggingObj.rotY || 0) - d + 180) % 360 - 180;
        lastPt = pos; engine.ui.gizmoDeltaLabel = `RotY ${Math.round(draggingObj.rotY)}°`;
      } else if (activeGizmoAxis === 'center') {
        const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
        const frame = engine.getActiveFrameRect(pos.w, pos.h, false);
        const scale = engine.getScaleFactor(frame.fw, frame.fh);
        const cur = engine.intersectScreenAtY(pos.x, pos.y, dragStartObjPos.y, basis, frame.fx + frame.fw / 2, frame.fy + frame.fh / 2, scale);
        if (cur && dragStartPlaneHit) {
          draggingObj.x = Math.max(-12, Math.min(12, Math.round((dragStartObjPos.x + cur.x - dragStartPlaneHit.x) * 20) / 20));
          draggingObj.z = Math.max(-12, Math.min(12, Math.round((dragStartObjPos.z + cur.z - dragStartPlaneHit.z) * 20) / 20));
          engine.ui.gizmoDeltaLabel = `X:${draggingObj.x.toFixed(1)} Z:${draggingObj.z.toFixed(1)}`;
        }
      } else {
        const ax = engine.ui.lastGizmoGeometry.axes.find((a) => a.axis === activeGizmoAxis);
        if (ax) {
          const projPx = dx * ax.ux + dy * ax.uy;
          lastPt = pos;
          if (s.gizmoMode === 'scale') {
            const ds = projPx * 0.012;
            if (draggingObj.type === 'box' || draggingObj.type === 'plane') {
              const key = activeGizmoAxis === 'x' ? 'sx' : (activeGizmoAxis === 'y' ? 'sy' : 'sz');
              draggingObj[key] = Math.max(0.04, Math.min(24, Math.round((draggingObj[key] + ds) * 20) / 20));
              engine.ui.gizmoDeltaLabel = `${activeGizmoAxis.toUpperCase()} ${draggingObj[key].toFixed(2)}`;
            } else {
              draggingObj.scale = Math.max(0.4, Math.min(2.5, Math.round((draggingObj.scale + ds) * 40) / 40));
              draggingObj.height_cm = Math.round(draggingObj.scale * 170);
              engine.ui.gizmoDeltaLabel = `身高 ${draggingObj.height_cm}cm`;
            }
          } else {
            const delta = projPx * 0.022;
            const prev = draggingObj[activeGizmoAxis];
            const next = Math.max(-12, Math.min(12, Math.round((prev + delta) * 20) / 20));
            const actual = next - prev;
            const ids = s.selectedObjectIds.length > 1 ? s.selectedObjectIds : [draggingObj.id];
            ids.forEach((id) => { const t = s.sceneObjects.find((o) => o.id === id); if (t) t[activeGizmoAxis] = Math.max(-12, Math.min(12, Number((t[activeGizmoAxis] + actual).toFixed(3)))); });
            const diff = draggingObj[activeGizmoAxis] - dragStartObjPos[activeGizmoAxis];
            engine.ui.gizmoDeltaLabel = `Δ${activeGizmoAxis.toUpperCase()} ${diff >= 0 ? '+' : ''}${(diff * UNIT_TO_M).toFixed(2)}m`;
          }
        }
      }
      syncSceneObjectUI(); render(); return;
    }
    if (activeJointHandle && activeJointRing) {
      const sel = currentHuman(); const cfg = jointCfgFor(activeJointHandle);
      if (sel && cfg) {
        if (!sel.joints) sel.joints = engine.defaultJoints();
        const dx = pos.x - lastPt.x, dy = pos.y - lastPt.y; lastPt = pos;
        const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
        const ry = (sel.rotY || 0) * Math.PI / 180;
        const facingSign = (Math.cos(ry) * basis.right.x - Math.sin(ry) * basis.right.z) >= 0 ? 1 : -1;
        const sens = 0.85;
        if (activeJointRing === 'x' && cfg.x) {
          const v = applyJointKey(sel, cfg, cfg.x, (dx + dy) * sens, cfg.pitchSign || 1);
          engine.ui.jointDeltaLabel = `${cfg.name} X屈伸: ${v}°`;
        } else if (activeJointRing === 'y' && cfg.y) {
          const v = applyJointKey(sel, cfg, cfg.y, dx * sens);
          engine.ui.jointDeltaLabel = `${cfg.name} Y扭转: ${v}°`;
        } else if (activeJointRing === 'z' && cfg.z) {
          const v = applyJointKey(sel, cfg, cfg.z, dx * sens * facingSign, cfg.signZ || 1);
          engine.ui.jointDeltaLabel = `${cfg.name} Z侧摆: ${v}°`;
        } else if (activeJointRing === 'free') {
          if (activeJointHandle === 'head') {
            const vy = applyJointKey(sel, cfg, 'headYaw', dx * sens);
            const vx = applyJointKey(sel, cfg, 'headPitch', dy * sens);
            engine.ui.jointDeltaLabel = `头部 偏航:${vy}° 仰俯:${vx}°`;
          } else {
            const vx = applyJointKey(sel, cfg, cfg.x, dy * sens, cfg.pitchSign || 1);
            const vz = applyJointKey(sel, cfg, cfg.z, dx * sens * facingSign, cfg.signZ || 1);
            engine.ui.jointDeltaLabel = `${cfg.name} 屈伸:${vx}° 外展:${vz}°`;
          }
        }
        syncPoseStudioUI(); render(); return;
      }
    }
    if (isPanning) {
      const dx = pos.x - lastPt.x, dy = pos.y - lastPt.y; lastPt = pos;
      const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
      const k = 0.012 * (s.camDist / 6.5);
      const sx = (-dx * basis.right.x + dy * basis.up.x) * k;
      const sy = (-dx * basis.right.y + dy * basis.up.y) * k;
      const sz = (-dx * basis.right.z + dy * basis.up.z) * k;
      if (s.camMode === 'free') {
        s.freeCamPos.x = Math.max(-15, Math.min(15, s.freeCamPos.x + sx));
        s.freeCamPos.y = Math.max(s.clampAboveGround ? GROUND_Y + 0.06 : -8, Math.min(12, s.freeCamPos.y + sy));
        s.freeCamPos.z = Math.max(-15, Math.min(15, s.freeCamPos.z + sz));
        syncFreeCamUI();
      } else {
        s.orbitTarget.x = Math.max(-12, Math.min(12, s.orbitTarget.x + sx));
        s.orbitTarget.y = Math.max(-6, Math.min(8, s.orbitTarget.y + sy));
        s.orbitTarget.z = Math.max(-12, Math.min(12, s.orbitTarget.z + sz));
      }
      render(); return;
    }
    if (isDollying) {
      const dy = pos.y - lastPt.y; lastPt = pos;
      if (s.camMode === 'free') {
        const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
        const step = -dy * 0.03;
        s.freeCamPos.x = Math.max(-15, Math.min(15, s.freeCamPos.x + basis.fwd.x * step));
        s.freeCamPos.y = Math.max(s.clampAboveGround ? GROUND_Y + 0.06 : -8, Math.min(12, s.freeCamPos.y + basis.fwd.y * step));
        s.freeCamPos.z = Math.max(-15, Math.min(15, s.freeCamPos.z + basis.fwd.z * step));
        syncFreeCamUI();
      } else {
        s.camDist = Math.max(0.25, Math.min(20, s.camDist + dy * Math.max(0.005, s.camDist * 0.008)));
        syncCameraUI();
      }
      render(); return;
    }
    if (isOrbiting) {
      const dx = pos.x - lastPt.x, dy = pos.y - lastPt.y; lastPt = pos;
      const sens = Math.max(0.12, s.fov / 360 * 0.45);
      s.yaw = ((s.yaw - dx * sens + 540) % 360) - 180;
      s.pitch = Math.max(-89, Math.min(89, s.pitch + dy * sens));
      syncCameraUI(); render(); return;
    }
    const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
    const frame = engine.getActiveFrameRect(pos.w, pos.h, false);
    const scale = engine.getScaleFactor(frame.fw, frame.fh);
    const cx0 = frame.fx + frame.fw / 2, cy0 = frame.fy + frame.fh / 2;
    if (s.tool === 'layout2d' && activeLayout2D) {
      const nx = Math.max(0, Math.min(1, (pos.x - frame.fx) / frame.fw));
      const ny = Math.max(0, Math.min(1, (pos.y - frame.fy) / frame.fh));
      activeLayout2D.nx1 = Math.min(activeLayout2D.sx, nx); activeLayout2D.ny1 = Math.min(activeLayout2D.sy, ny);
      activeLayout2D.nx2 = Math.max(activeLayout2D.sx, nx); activeLayout2D.ny2 = Math.max(activeLayout2D.sy, ny);
      render(); return;
    }
    if (s.tool === 'select' && draggingObj) {
      if (ev.shiftKey) {
        const dy = -(pos.y - lastPt.y) * 0.02; lastPt = pos;
        draggingObj.y = Math.max(-6, Math.min(6, Math.round((draggingObj.y + dy) * 20) / 20));
      } else {
        const cur = engine.intersectScreenAtY(pos.x, pos.y, dragStartObjPos.y, basis, cx0, cy0, scale);
        if (cur && dragStartPlaneHit) {
          draggingObj.x = Math.max(-12, Math.min(12, Math.round((dragStartObjPos.x + cur.x - dragStartPlaneHit.x) * 20) / 20));
          draggingObj.z = Math.max(-12, Math.min(12, Math.round((dragStartObjPos.z + cur.z - dragStartPlaneHit.z) * 20) / 20));
        }
      }
      syncSceneObjectUI(); render(); return;
    }
    if (s.tool === 'eraser') { engine.eraseNear(pos.x, pos.y, pos.w, pos.h); return; }
    if (!activeStroke) return;
    let worldPt = null;
    if (s.canvasMode === '3d') worldPt = engine.screenTo3DPlanePoint(pos.x, pos.y, basis, cx0, cy0, scale);
    else {
      const cd = engine.unprojectScreenToCamDir(pos.x, pos.y, cx0, cy0, scale);
      if (cd) worldPt = engine.normalize3(engine.camToWorld(cd, basis));
    }
    if (!worldPt) return;
    if (s.tool === 'line') {
      const snapped = engine.snapPoint(lineStartWorld, worldPt, s.canvasMode === '3d');
      activeStroke.points = s.canvasMode === '3d' ? engine.build3DLine(lineStartWorld, snapped) : engine.buildSphereGeodesic(lineStartWorld, snapped);
    } else {
      const prev = activeStroke.points[activeStroke.points.length - 1];
      const pt = s.snapAxis ? engine.snapPoint(lineStartWorld, worldPt, s.canvasMode === '3d') : worldPt;
      if (Math.hypot(pt.x - prev.x, pt.y - prev.y, pt.z - prev.z) > 0.004) activeStroke.points.push(pt);
    }
    render();
  }
  function onPointerUp() {
    pointerDown = false; isOrbiting = false; isPanning = false; isDollying = false; activeStroke = null; lineStartWorld = null;
    if (activeLayout2D) {
      if (Math.abs(activeLayout2D.nx2 - activeLayout2D.nx1) < 0.015 || Math.abs(activeLayout2D.ny2 - activeLayout2D.ny1) < 0.015) engine.state.layout2dBoxes.pop();
      activeLayout2D = null; syncLayout2DUI(); render();
    }
    activeJointHandle = null; activeJointRing = null; engine.ui.jointDeltaLabel = '';
    activeGizmoAxis = null; engine.ui.activeGizmoAxis = null; engine.ui.gizmoDeltaLabel = '';
    draggingObj = null; dragStartObjPos = null; dragStartPlaneHit = null;
    updateCursor();
  }
  function onWheel(ev) {
    ev.preventDefault();
    const s = engine.state;
    if (ev.altKey) {
      const p = catalog.projections.find((x) => x.id === s.projA);
      const maxF = (p && p.maxFov) || 360;
      s.fov = Math.max(15, Math.min(maxF, Math.round(s.fov + (ev.deltaY > 0 ? 5 : -5))));
      syncCameraUI(); render(); return;
    }
    const dir = ev.deltaY > 0 ? 1 : -1;
    if (s.camMode === 'free') {
      const basis = engine.getCameraBasis(s.yaw, s.pitch, s.roll);
      const step = -dir * 0.35;
      s.freeCamPos.x = Math.max(-15, Math.min(15, s.freeCamPos.x + basis.fwd.x * step));
      s.freeCamPos.y = Math.max(s.clampAboveGround ? GROUND_Y + 0.06 : -8, Math.min(12, s.freeCamPos.y + basis.fwd.y * step));
      s.freeCamPos.z = Math.max(-15, Math.min(15, s.freeCamPos.z + basis.fwd.z * step));
      syncFreeCamUI();
    } else {
      s.camDist = Math.max(0.25, Math.min(20, Number((s.camDist * (dir > 0 ? 1.12 : 1 / 1.12)).toFixed(3))));
      syncCameraUI();
    }
    render();
  }

  // ======================= UI bindings =======================
  function updateCursor() {
    const s = engine.state;
    if (!canvas) return;
    if (s.tool === 'orbit' || spacePressed) canvas.style.cursor = 'grab';
    else if (s.tool === 'select') canvas.style.cursor = 'pointer';
    else if (s.tool === 'eraser') canvas.style.cursor = 'cell';
    else canvas.style.cursor = 'crosshair';
  }
  function setTool(tool) {
    engine.setTool(tool);
    document.querySelectorAll('.tool-btn[data-tool]').forEach((b) => b.classList.toggle('active', b.dataset.tool === tool));
    updateCursor();
  }
  function setCanvasMode(mode) {
    engine.setCanvasMode(mode);
    syncCanvasModeUI(); syncCameraUI(); renderProjectionList($('projSearch').value); renderSceneObjectUIOnly(); render();
  }
  function renderSceneObjectUIOnly() { syncSceneObjectUI(); }
  function setCamMode(mode) {
    engine.state.camMode = mode;
    syncCameraUI(); render();
  }
  function setGizmoMode(mode) {
    engine.state.gizmoMode = mode;
    document.querySelectorAll('.gizmo-btn').forEach((b) => b.classList.toggle('active', b.dataset.gizmo === mode));
    render();
  }
  function setPoseStudioOpen(open) {
    engine.state.poseStudioOpen = !!open;
    $('poseStudioPanel').hidden = !open;
    $('togglePoseStudioBtn').classList.toggle('active', !!open);
    if (open) syncPoseStudioUI();
    render();
  }
  function openPoseLibrary() { $('poseLibraryModal').hidden = false; renderPoseLibrary(); }
  function closeModal(id) { $(id).hidden = true; }

  function bindEvents() {
    // canvas & tools
    canvas.addEventListener('contextmenu', (e) => e.preventDefault());
    canvas.addEventListener('mousedown', (e) => { if (e.button === 1) e.preventDefault(); });
    canvas.addEventListener('auxclick', (e) => { if (e.button === 1) e.preventDefault(); });
    canvas.addEventListener('pointerdown', onPointerDown);
    canvas.addEventListener('pointermove', onPointerMove);
    canvas.addEventListener('pointerup', onPointerUp);
    canvas.addEventListener('pointercancel', onPointerUp);
    canvas.addEventListener('wheel', onWheel, { passive: false });
    canvas.addEventListener('dblclick', (ev) => {
      const pos = canvasPos(ev);
      const hit = engine.hitTestSceneObject(pos.x, pos.y);
      if (hit) { engine.state.selectedObjectId = hit; engine.state.selectedObjectIds = [hit]; setTool('select'); syncSceneObjectUI(); render(); }
    });
    document.querySelectorAll('.tool-btn[data-tool]').forEach((b) => b.addEventListener('click', () => setTool(b.dataset.tool)));
    $('modeSphereBtn').addEventListener('click', () => setCanvasMode('sphere'));
    $('mode3DBtn').addEventListener('click', () => setCanvasMode('3d'));
    $('snapToggleBtn').addEventListener('click', () => { engine.state.snapAxis = !engine.state.snapAxis; syncCameraUI(); render(); });
    document.querySelectorAll('.swatch').forEach((b) => b.addEventListener('click', () => {
      engine.state.strokeColor = b.dataset.color; $('customStrokeColor').value = b.dataset.color;
    }));
    $('customStrokeColor').addEventListener('input', (e) => { engine.state.strokeColor = e.target.value; });
    $('brushSizeSlider').addEventListener('input', (e) => { engine.state.brushSize = Number(e.target.value); $('brushSizeLabel').textContent = `${e.target.value}px`; });
    $('clearStrokesBtn').addEventListener('click', () => {
      const s = engine.state;
      strokeUndo.push(JSON.stringify(s.canvasMode === '3d' ? s.strokes3D : s.sphereStrokes)); if (strokeUndo.length > 40) strokeUndo.shift(); strokeRedo = [];
      if (s.canvasMode === '3d') s.strokes3D = []; else s.sphereStrokes = [];
      updateHud(); render();
    });
    $('undoBtn').addEventListener('click', () => {
      const s = engine.state; const arr = s.canvasMode === '3d' ? s.strokes3D : s.sphereStrokes;
      if (strokeUndo.length) {
        strokeRedo.push(JSON.stringify(arr)); const snap = strokeUndo.pop();
        if (s.canvasMode === '3d') s.strokes3D = JSON.parse(snap); else s.sphereStrokes = JSON.parse(snap);
        updateHud(); render(); return;
      }
      if (engine.undoScene()) { syncSceneObjectUI(); render(); }
    });
    $('redoBtn').addEventListener('click', () => {
      const s = engine.state; const arr = s.canvasMode === '3d' ? s.strokes3D : s.sphereStrokes;
      if (strokeRedo.length) {
        strokeUndo.push(JSON.stringify(arr)); const snap = strokeRedo.pop();
        if (s.canvasMode === '3d') s.strokes3D = JSON.parse(snap); else s.sphereStrokes = JSON.parse(snap);
        updateHud(); render(); return;
      }
      if (engine.redoScene()) { syncSceneObjectUI(); render(); }
    });
    // topbar
    $('togglePaperBtn').addEventListener('click', () => { engine.applyColorTheme(engine.state.isDark ? 'paper' : 'blueprint'); syncThemeUI(); render(); });
    $('toggleSidebarBtn').addEventListener('click', () => $('inspectorSidebar').classList.toggle('open'));
    $('topMossResSelect').addEventListener('change', (e) => syncMossRes(e.target.value));
    $('mossResSelect').addEventListener('change', (e) => syncMossRes(e.target.value));
    $('openMossBtn').addEventListener('click', () => { $('exportModal').hidden = false; switchExportTab('moss'); });
    $('openExportBtn').addEventListener('click', () => { $('exportModal').hidden = false; switchExportTab('image'); });
    // tabs
    document.querySelectorAll('#inspectorSidebar .tab-btn').forEach((b) => b.addEventListener('click', () => {
      document.querySelectorAll('#inspectorSidebar .tab-btn').forEach((x) => x.classList.toggle('active', x === b));
      for (const t of ['proj', 'lines', 'scene']) $('tab-' + t).hidden = t !== b.dataset.tab;
    }));
    // plane bar
    document.querySelectorAll('.plane-btn').forEach((b) => b.addEventListener('click', () => {
      engine.state.activePlane = b.dataset.plane; syncCanvasModeUI(); render();
    }));
    $('planeOffsetSlider').addEventListener('input', (e) => { engine.state.planeOffset = parseFloat(e.target.value); $('planeOffsetVal').textContent = Number(e.target.value).toFixed(1); render(); });
    // camera
    $('fovSlider').addEventListener('input', (e) => { engine.state.fov = Number(e.target.value); syncCameraUI(); render(); });
    $('camDistSlider').addEventListener('input', (e) => { engine.state.camDist = parseFloat(e.target.value); syncCameraUI(); render(); });
    $('yawSlider').addEventListener('input', (e) => { engine.state.yaw = Number(e.target.value); syncCameraUI(); render(); });
    $('pitchSlider').addEventListener('input', (e) => { engine.state.pitch = Number(e.target.value); syncCameraUI(); render(); });
    $('rollSlider').addEventListener('input', (e) => { engine.state.roll = Number(e.target.value); syncCameraUI(); render(); });
    $('resetCamBtn').addEventListener('click', () => {
      const s = engine.state, p = catalog.projections.find((x) => x.id === s.projA) || { defaultFov: 150 };
      s.yaw = 0; s.pitch = 0; s.roll = 0; s.camDist = 6.5; s.orbitTarget = { x: 0, y: 0, z: 0 }; s.fov = p.defaultFov;
      syncCameraUI(); render();
    });
    $('blendEnableChk').addEventListener('change', (e) => { engine.state.blendEnabled = e.target.checked; syncCameraUI(); render(); });
    $('blendWeightSlider').addEventListener('input', (e) => { engine.state.blendWeight = parseFloat(e.target.value); syncCameraUI(); render(); });
    $('projBSelect').addEventListener('change', (e) => { engine.state.projB = e.target.value; updateHud(); render(); });
    $('morphPlayBtn').addEventListener('click', () => {
      const s = engine.state;
      if (!s.blendEnabled) { s.blendEnabled = true; $('blendEnableChk').checked = true; }
      s.morphPlaying = !s.morphPlaying; $('morphPlayBtn').textContent = s.morphPlaying ? '暂停' : '演示'; syncCameraUI();
    });
    $('camModeOrbitBtn').addEventListener('click', () => setCamMode('orbit'));
    $('camModeFreeBtn').addEventListener('click', () => setCamMode('free'));
    $('clampGroundChk').addEventListener('change', (e) => { engine.state.clampAboveGround = e.target.checked; if (e.target.checked) engine.state.freeCamPos.y = Math.max(GROUND_Y + 0.06, engine.state.freeCamPos.y); syncFreeCamUI(); render(); });
    $('freeCamYSlider').addEventListener('input', (e) => { engine.state.freeCamPos.y = GROUND_Y + parseFloat(e.target.value) / UNIT_TO_M; syncFreeCamUI(); render(); });
    $('freeCamZSlider').addEventListener('input', (e) => { engine.state.freeCamPos.z = parseFloat(e.target.value); syncFreeCamUI(); render(); });
    $('freeCamXSlider').addEventListener('input', (e) => { engine.state.freeCamPos.x = parseFloat(e.target.value); syncFreeCamUI(); render(); });
    $('projSearch').addEventListener('input', (e) => renderProjectionList(e.target.value));
    // lines/theme
    $('pvThemes').querySelectorAll('.theme-btn').forEach((b) => b.addEventListener('click', () => { engine.applyColorTheme(b.dataset.theme); syncThemeUI(); render(); }));
    const bindToggle = (id, key, extra) => { const el = $(id); if (el) el.addEventListener('change', (e) => { engine.state.show[key] = e.target.checked; if (extra) extra(); render(); }); };
    bindToggle('showXChk', 'x');
    $('colorXInput').addEventListener('input', (e) => { engine.state.colors.x = e.target.value; render(); });
    bindToggle('showYChk', 'y'); $('colorYInput').addEventListener('input', (e) => { engine.state.colors.y = e.target.value; render(); });
    bindToggle('showZChk', 'z'); $('colorZInput').addEventListener('input', (e) => { engine.state.colors.z = e.target.value; render(); });
    bindToggle('showHorizonChk', 'horizon'); $('colorHorizonInput').addEventListener('input', (e) => { engine.state.colors.horizon = e.target.value; render(); });
    bindToggle('showFovRingsChk', 'fovRings'); $('colorFovInput').addEventListener('input', (e) => { engine.state.colors.fov = e.target.value; render(); });
    bindToggle('showDiagChk', 'diag'); $('colorDiagInput').addEventListener('input', (e) => { engine.state.colors.diag = e.target.value; render(); });
    bindToggle('showVPChk', 'vp');
    bindToggle('showCubesChk', 'cubes'); bindToggle('cubeSolidChk', 'cubeSolid'); bindToggle('showGroundGridChk', 'groundGrid');
    bindToggle('showShadowChk', 'shadow'); bindToggle('showThirdsChk', 'thirds'); bindToggle('showCenterCrossChk', 'centerCross');
    $('showBboxOverlayChk').addEventListener('change', (e) => { engine.state.showBboxOverlay = e.target.checked; render(); });
    $('gridDensitySlider').addEventListener('input', (e) => { engine.state.gridDensity = Number(e.target.value); $('gridDensityVal').textContent = `${e.target.value} 份`; render(); });
    $('gridOpacitySlider').addEventListener('input', (e) => { engine.state.gridOpacity = parseFloat(e.target.value); $('gridOpacityVal').textContent = `${Math.round(engine.state.gridOpacity * 100)}%`; render(); });
    $('gridWidthSlider').addEventListener('input', (e) => { engine.state.gridWidth = parseFloat(e.target.value); $('gridWidthVal').textContent = `${Number(e.target.value).toFixed(1)}px`; render(); });
    $('cubeOpacitySlider').addEventListener('input', (e) => { engine.state.cubeOpacity = parseFloat(e.target.value); $('cubeOpacityVal').textContent = `${Math.round(engine.state.cubeOpacity * 100)}%`; render(); });
    // scene
    $('addHumanBtn').addEventListener('click', () => {
      engine.state.show.cubes = true; $('showCubesChk').checked = true; engine.pushSceneUndo();
      const off = (engine.state.sceneObjects.filter((o) => o.type === 'human').length % 4) * 0.85;
      const obj = engine.createSceneObject('human', { x: -0.6 + off, y: -0.35, z: 0.2, rotY: 15, pose: 'stand' });
      engine.state.sceneObjects.push(obj); engine.state.selectedObjectId = obj.id; engine.state.selectedObjectIds = [obj.id]; setTool('select'); syncSceneObjectUI(); render(); toast('已添加人偶');
    });
    $('addBoxBtn').addEventListener('click', () => {
      engine.state.show.cubes = true; $('showCubesChk').checked = true; engine.pushSceneUndo();
      const obj = engine.createSceneObject('box', { x: 0, y: 0, z: 0.4, sx: 1.15, sy: 1.15, sz: 1.15 });
      engine.state.sceneObjects.push(obj); engine.state.selectedObjectId = obj.id; engine.state.selectedObjectIds = [obj.id]; setTool('select'); syncSceneObjectUI(); render(); toast('已添加立方体');
    });
    $('addPlaneBtn').addEventListener('click', () => {
      engine.state.show.cubes = true; $('showCubesChk').checked = true; engine.pushSceneUndo();
      const obj = engine.createSceneObject('plane', { x: 0, y: GROUND_Y + 0.04, z: 0.4, sx: 3.2, sy: 0.08, sz: 3.2 });
      engine.state.sceneObjects.push(obj); engine.state.selectedObjectId = obj.id; engine.state.selectedObjectIds = [obj.id]; setTool('select'); syncSceneObjectUI(); render(); toast('已添加 3D 平面');
    });
    const editSel = (fn) => { const s = selectedObject(); if (!s) return; fn(s); syncSceneObjectUI(); render(); };
    ['inspObjX', 'inspObjY', 'inspObjZ'].forEach((id, i) => { const key = ['x', 'y', 'z'][i]; $(id).addEventListener('input', (e) => { const v = parseFloat(e.target.value); if (Number.isFinite(v)) editSel((s) => { s[key] = v; }); }); });
    $('inspObjLabel').addEventListener('input', (e) => editSel((s) => { s.name = e.target.value.trim() || s.id; }));
    $('inspRotSlider').addEventListener('input', (e) => editSel((s) => { s.rotY = Number(e.target.value); }));
    $('inspRotXSlider').addEventListener('input', (e) => editSel((s) => { s.rotX = Number(e.target.value); }));
    $('inspRotZSlider').addEventListener('input', (e) => editSel((s) => { s.rotZ = Number(e.target.value); }));
    $('inspScaleSlider').addEventListener('input', (e) => editSel((s) => { s.scale = parseFloat(e.target.value); if (s.type === 'human') s.height_cm = Math.round(s.scale * 170); }));
    [['inspBoxW', 'sx'], ['inspBoxH', 'sy'], ['inspBoxD', 'sz']].forEach(([id, key]) => $(id).addEventListener('input', (e) => { const v = parseFloat(e.target.value); if (Number.isFinite(v) && v >= 0.04) editSel((s) => { s[key] = v; }); }));
    $('flipPlaneBtn').addEventListener('click', () => { const s = selectedObject(); if (!s || s.type !== 'plane') return; engine.pushSceneUndo(); const tmp = s.sy; s.sy = s.sz; s.sz = tmp; engine.snapObjectToGround(s); syncSceneObjectUI(); render(); toast(s.sy > s.sz ? '平面已立起当墙面' : '平面已放平当台面'); });
    $('quickStackBtn').addEventListener('click', () => stackSelected());
    $('inspStackBtn').addEventListener('click', () => stackSelected());
    const groundSel = () => { const s = selectedObject(); if (!s) return; engine.pushSceneUndo(); engine.snapObjectToGround(s); syncSceneObjectUI(); render(); toast('已贴地'); };
    $('quickGroundBtn').addEventListener('click', groundSel); $('inspGroundBtn').addEventListener('click', groundSel);
    $('quickDupBtn').addEventListener('click', () => { if (!selectedObject()) return; engine.pushSceneUndo(); const c = engine.duplicateObject(); syncSceneObjectUI(); render(); if (c) toast(`已复制 ${c.name}`); });
    $('quickDelBtn').addEventListener('click', () => { if (!selectedObject()) return; engine.pushSceneUndo(); engine.deleteObject(); syncSceneObjectUI(); render(); });
    $('inspFocusSelectBtn').addEventListener('click', () => setTool('select'));
    $('quickObjY').addEventListener('input', (e) => { const v = parseFloat(e.target.value); if (Number.isFinite(v)) editSel((s) => { s.y = v; }); });
    $('quickObjRot').addEventListener('input', (e) => editSel((s) => { s.rotY = Number(e.target.value); }));
    $('quickObjScale').addEventListener('input', (e) => editSel((s) => { s.scale = parseFloat(e.target.value); if (s.type === 'human') s.height_cm = Math.round(s.scale * 170); }));
    $('quickObjPose').addEventListener('change', (e) => { const s = selectedObject(); if (!s || s.type !== 'human') return; engine.pushSceneUndo(); s.pose = e.target.value; s.poseLabel = legacyNames()[e.target.value] || e.target.value; s.hipDropOverride = undefined; syncSceneObjectUI(); render(); });
    $('inspHeightCm').addEventListener('input', (e) => { const v = parseFloat(e.target.value); if (Number.isFinite(v) && v >= 90) editSel((s) => { if (s.type === 'human') { s.height_cm = Math.max(90, Math.min(230, Math.round(v))); s.scale = s.height_cm / 170; } }); });
    document.querySelectorAll('.hcm-btn').forEach((b) => b.addEventListener('click', () => editSel((s) => { if (s.type === 'human') { s.height_cm = Number(b.dataset.hcm); s.scale = s.height_cm / 170; } })));
    [['jHeadYaw', 'headYaw'], ['jHeadPitch', 'headPitch'], ['jTorsoPitch', 'torsoPitch'], ['jLArm', 'lArmPitch'], ['jRArm', 'rArmPitch'], ['jLLeg', 'lLegPitch'], ['jRLeg', 'rLegPitch']].forEach(([id, key]) => $(id).addEventListener('input', (e) => {
      const s = selectedObject(); if (!s || s.type !== 'human') return;
      if (!s.joints) s.joints = engine.defaultJoints();
      s.joints[key] = Number(e.target.value); syncPoseStudioUI(); render();
    }));
    const resetJoints = () => { const s = selectedObject(); if (!s || s.type !== 'human') return; engine.pushSceneUndo(); s.joints = engine.defaultJoints(); syncSceneObjectUI(); render(); };
    $('resetJointsBtn').addEventListener('click', resetJoints); $('poseResetQuickBtn').addEventListener('click', resetJoints);
    $('openPoseLibBarBtn').addEventListener('click', openPoseLibrary); $('openPoseLibDrawerBtn').addEventListener('click', openPoseLibrary);
    $('pvPoseOpenRefsBtn').addEventListener('click', () => { $('poseLibraryModal').hidden = true; openRefs(); });
    $('closePoseLibBtn').addEventListener('click', () => closeModal('poseLibraryModal'));
    $('poseLibraryModal').addEventListener('click', (e) => { if (e.target === $('poseLibraryModal')) closeModal('poseLibraryModal'); });
    $('poseLibSearch').addEventListener('input', renderPoseLibrary);
    $('togglePoseStudioBtn').addEventListener('click', () => setPoseStudioOpen(!engine.state.poseStudioOpen));
    $('closePosePanelBtn').addEventListener('click', () => setPoseStudioOpen(false));
    $('mirrorPoseChk').addEventListener('change', (e) => { engine.state.mirrorPose = e.target.checked; });
    document.querySelectorAll('.limb-tab-btn').forEach((b) => b.addEventListener('click', () => {
      document.querySelectorAll('.limb-tab-btn').forEach((x) => x.classList.toggle('active', x === b));
      for (const t of ['legs', 'arms', 'torso']) $('limbTab-' + t).hidden = t !== b.dataset.limbTab;
    }));
    POSE_CONTROLS.forEach(([id, key]) => $(id).addEventListener('input', (e) => {
      const sel = currentHuman(); if (!sel) return;
      if (!sel.joints) sel.joints = engine.defaultJoints();
      sel.joints[key] = Number(e.target.value);
      if (engine.state.mirrorPose && MIRROR_MAP[key]) sel.joints[MIRROR_MAP[key]] = sel.joints[key];
      syncSceneObjectUI(); render();
    }));
    $('saveCustomPoseBtn').addEventListener('click', saveCustomPose);
    // light
    $('lightClockSlider').addEventListener('input', (e) => { engine.state.lightClockDeg = Number(e.target.value); syncLightUI(); render(); });
    $('lightElevSlider').addEventListener('input', (e) => { engine.state.lightElevDeg = Number(e.target.value); syncLightUI(); render(); });
    $('pvLightShape').addEventListener('change', (e) => { engine.state.lightShape = e.target.value; syncLightUI(); render(); });
    $('pvLightIntensity').addEventListener('change', (e) => { engine.state.lightIntensity = e.target.value; syncLightUI(); render(); });
    $('pvLightHardness').addEventListener('change', (e) => { engine.state.lightHardness = e.target.value; syncLightUI(); render(); });
    $('pvLightColorTemp').addEventListener('change', (e) => { engine.state.lightColorTemp = e.target.value; syncLightUI(); render(); });
    // layout2d
    $('activateLayout2dBtn').addEventListener('click', () => { setTool('layout2d'); toast('已切换 2D 排版拉框工具 (T)'); });
    $('layout2dTypeSelect').addEventListener('change', (e) => { engine.state.layout2dKind = e.target.value; });
    $('layout2dLayerSelect').addEventListener('change', (e) => { engine.state.layout2dLayer = e.target.value; });
    // crop / ref image
    $('cropRatioSelect').addEventListener('change', (e) => { engine.state.cropRatio = e.target.value; render(); });
    $('refImgInput').addEventListener('change', (e) => {
      const file = e.target.files[0]; if (!file) return;
      if (file.size > 8 * 1024 * 1024) { toast('参考底图不能超过 8 MiB'); e.target.value = ''; return; }
      if (!IMAGE_TYPES.includes(file.type)) { toast('参考底图仅支持 PNG/JPEG/WebP/GIF'); e.target.value = ''; return; }
      const reader = new FileReader();
      reader.onload = (ev) => {
        const img = new Image();
        img.onload = () => { engine.state.refImg = img; render(); toast('已加载参考底图'); };
        img.onerror = () => toast('图片解析失败');
        img.src = ev.target.result;
      };
      reader.onerror = () => toast('读取参考底图失败');
      reader.readAsDataURL(file);
    });
    $('clearRefImgBtn').addEventListener('click', () => { engine.state.refImg = null; $('refImgInput').value = ''; render(); });
    $('refOpacitySlider').addEventListener('input', (e) => { engine.state.refOpacity = parseFloat(e.target.value); $('refOpacityVal').textContent = `${Math.round(engine.state.refOpacity * 100)}%`; render(); });
    // export modal
    $('closeExportBtn').addEventListener('click', () => closeModal('exportModal'));
    $('exportModal').addEventListener('click', (e) => { if (e.target === $('exportModal')) closeModal('exportModal'); });
    $('expTabImageBtn').addEventListener('click', () => switchExportTab('image'));
    $('expTabMossBtn').addEventListener('click', () => switchExportTab('moss'));
    ['exportModeSelect', 'exportResSelect', 'expTransparentChk', 'expGridChk', 'expFovChk', 'expCubesChk', 'expStrokesChk', 'expBboxOverlayChk'].forEach((id) => $(id).addEventListener('change', updateExportPreview));
    $('downloadPngBtn').addEventListener('click', downloadHighResPng);
    $('downloadSvgBtn').addEventListener('click', downloadVectorSvg);
    $('copyAiPromptBtn').addEventListener('click', () => copyText(engine.buildAiCameraPrompt(), '已复制 AI 镜头与构图提示词！'));
    $('copyMossJsonBtn').addEventListener('click', () => copyText($('mossJsonOutput').textContent, '已复制 MOSS Layout JSON！'));
    $('downloadMossJsonBtn').addEventListener('click', () => downloadText(`moss_layout_${engine.state.projA}_${Date.now()}.json`, $('mossJsonOutput').textContent, 'application/json;charset=utf-8'));
    $('downloadMossPngBtn').addEventListener('click', downloadMossPng);
    // project modal / local
    $('pvProjectBtn').addEventListener('click', openProjectModal);
    $('pvProjectClose').addEventListener('click', () => closeModal('pvProjectModal'));
    $('pvProjectModal').addEventListener('click', (e) => { if (e.target === $('pvProjectModal')) closeModal('pvProjectModal'); });
    $('pvProjectSave').addEventListener('click', saveServerProject);
    $('pvProjectNew').addEventListener('click', newProject);
    $('pvProjectSample').addEventListener('click', loadSample);
    $('pvProjectExport').addEventListener('click', exportProjectJson);
    $('pvProjectImport').addEventListener('change', importProjectFile);
    $('saveProjectBtn').addEventListener('click', exportProjectJson);
    $('loadProjectInput').addEventListener('change', importProjectFile);
    // library modal
    $('pvLibraryBtn').addEventListener('click', openLibraryModal);
    $('pvLibraryClose').addEventListener('click', () => closeModal('pvLibraryModal'));
    $('pvLibraryModal').addEventListener('click', (e) => { if (e.target === $('pvLibraryModal')) closeModal('pvLibraryModal'); });
    $('pvLibraryDryRun').addEventListener('click', () => importPack(true));
    $('pvLibraryImport').addEventListener('click', () => importPack(false));
    $('pvLibraryExport').addEventListener('click', exportLibrary);
    $('pvLibraryFile').addEventListener('change', async (e) => {
      try { const txt = await readFileText(e.target.files[0], 2 * 1024 * 1024); $('pvLibraryText').value = txt; $('pvLibraryStatus').textContent = '已读取文件，请点击预演。'; }
      catch (err) { $('pvLibraryStatus').textContent = err.message; }
      e.target.value = '';
    });
    $('pvSaveCurrentView').addEventListener('click', saveCustomView);
    // refs modal
    $('pvRefsBtn').addEventListener('click', openRefs);
    $('pvRefsClose').addEventListener('click', () => closeModal('pvRefsModal'));
    $('pvRefsModal').addEventListener('click', (e) => { if (e.target === $('pvRefsModal')) closeModal('pvRefsModal'); });
    $('pvRefsRegister').addEventListener('click', registerRefs);
    $('pvRefsRemove').addEventListener('click', removeRefs);
    $('pvRefsGallery').addEventListener('change', (e) => { refs.current = e.target.value; refs.lightbox = null; loadRefsFilters(); loadRefsGroups(true); });
    ['pvRefsQuery', 'pvRefsSystem', 'pvRefsCategory', 'pvRefsAngle'].forEach((id, i) => {
      const hnd = () => { if (i === 0) clearTimeout(hnd.t); hnd.t = setTimeout(() => loadRefsGroups(true), i === 0 ? 220 : 0); };
      $(id).addEventListener(i === 0 ? 'input' : 'change', hnd);
    });
    $('pvRefsReset').addEventListener('click', () => { $('pvRefsQuery').value = ''; for (const id of ['pvRefsSystem', 'pvRefsCategory', 'pvRefsAngle']) $(id).value = ''; loadRefsGroups(true); });
    $('pvRefsMore').addEventListener('click', () => loadRefsGroups(false));
    $('pvRefLightClose').addEventListener('click', () => closeModal('pvRefLightbox'));
    $('pvRefLightbox').addEventListener('click', (e) => { if (e.target === $('pvRefLightbox')) closeModal('pvRefLightbox'); });
    $('pvRefSetBg').addEventListener('click', setRefAsBg);
    $('pvRefCopy').addEventListener('click', copyRefInfo);
    $('pvRefPrev').addEventListener('click', () => moveRefGroup(-1));
    $('pvRefNext').addEventListener('click', () => moveRefGroup(1));
    // keyboard
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', (e) => { if (e.code === 'Space') { spacePressed = false; updateCursor(); } });
    window.addEventListener('resize', () => { engine.needsRender = true; });
  }

  function onKeyDown(e) {
    const s = engine.state;
    if (e.key === 'Escape') {
      if (activeGizmoAxis && draggingObj && dragStartObjPos) { Object.assign(draggingObj, dragStartObjPos); activeGizmoAxis = null; engine.ui.activeGizmoAxis = null; draggingObj = null; pointerDown = false; syncSceneObjectUI(); render(); }
      else if (!$('pvRefLightbox').hidden) closeModal('pvRefLightbox');
      else if (!$('pvRefsModal').hidden) closeModal('pvRefsModal');
      else if (!$('pvLibraryModal').hidden) closeModal('pvLibraryModal');
      else if (!$('pvProjectModal').hidden) closeModal('pvProjectModal');
      else if (!$('poseLibraryModal').hidden) closeModal('poseLibraryModal');
      else if (!$('exportModal').hidden) closeModal('exportModal');
      else if (s.poseStudioOpen) setPoseStudioOpen(false);
      return;
    }
    if (e.target && /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.code === 'Space') { spacePressed = true; updateCursor(); }
    else if (e.key === 'h' || e.key === 'H') setTool('orbit');
    else if (e.key === 'v' || e.key === 'V') setTool('select');
    else if (e.key === 'b' || e.key === 'B') setTool('brush');
    else if ((e.key === 'Delete' || e.key === 'Backspace') && s.selectedObjectId && s.tool === 'select') { e.preventDefault(); engine.pushSceneUndo(); engine.deleteObject(); syncSceneObjectUI(); render(); }
    else if (e.key === 'l' || e.key === 'L') setTool('line');
    else if (e.key === 'e' || e.key === 'E') setTool('eraser');
    else if (e.key === 't' || e.key === 'T') setTool('layout2d');
    else if (e.key === 'p' || e.key === 'P' || e.key === 'Tab') {
      const sel = selectedObject();
      if (sel && sel.type === 'human') { if (e.key === 'Tab') e.preventDefault(); setPoseStudioOpen(!s.poseStudioOpen); }
    } else if (e.key === 'f' || e.key === 'F') { if (s.selectedObjectIds.length >= 2) { stackSelected(); } }
    else if (e.key === 'g' || e.key === 'G') { if (s.selectedObjectId) { setTool('select'); setGizmoMode('move'); toast('三轴移动手柄 (G)'); } }
    else if (e.key === 'r' || e.key === 'R') { if (s.selectedObjectId) { setTool('select'); setGizmoMode('rotate'); toast('旋转环手柄 (R)'); } }
    else if (e.shiftKey && (e.key === 'd' || e.key === 'D')) { if (s.selectedObjectId) { e.preventDefault(); engine.pushSceneUndo(); engine.duplicateObject(); syncSceneObjectUI(); render(); } }
    else if (e.key === 's' || e.key === 'S') {
      if (s.tool === 'select' && s.selectedObjectId) { setGizmoMode('scale'); toast('三轴缩放手柄 (S)'); }
      else { s.snapAxis = !s.snapAxis; syncCameraUI(); }
    } else if (e.key === '1' || e.code === 'Numpad1') { s.yaw = 0; s.pitch = 0; s.roll = 0; syncCameraUI(); render(); toast('正视图 (1)'); }
    else if (e.key === '3' || e.code === 'Numpad3') { s.yaw = -90; s.pitch = 0; s.roll = 0; syncCameraUI(); render(); toast('右侧视图 (3)'); }
    else if (e.key === '7' || e.code === 'Numpad7') { s.yaw = 0; s.pitch = -86; s.roll = 0; syncCameraUI(); render(); toast('顶视图 (7)'); }
    else if (e.key === '0' || e.code === 'Numpad0' || e.key === 'Home') { $('resetCamBtn').click(); toast('视角已复位 (0)'); }
    else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'z') { e.preventDefault(); $('redoBtn').click(); }
    else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); $('undoBtn').click(); }
    else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') { e.preventDefault(); $('redoBtn').click(); }
  }

  // ======================= export / MOSS =======================
  function getExportOptions() {
    const [w, h] = $('exportResSelect').value.split('x').map(Number);
    return {
      width: w, height: h, renderMode: $('exportModeSelect').value,
      transparent: $('expTransparentChk').checked, grid: $('expGridChk').checked, fov: $('expFovChk').checked,
      cubes: $('expCubesChk').checked, strokes: $('expStrokesChk').checked, bboxOverlay: $('expBboxOverlayChk').checked,
      isExport: true
    };
  }
  function updateExportPreview() {
    const opts = getExportOptions();
    const off = document.createElement('canvas');
    const pw = 640, ph = Math.max(1, Math.round(opts.height / opts.width * pw));
    off.width = pw; off.height = ph;
    engine.render(off.getContext('2d'), pw, ph, opts);
    $('exportPreviewImg').src = off.toDataURL('image/png');
    const names = { standard: '标准透视图', depth: 'AI 深度图 (Depth)', lineart: 'AI 线稿图 (Lineart)', normal: 'AI 法线图 (Normal)' };
    $('exportMetaInfo').textContent = `${opts.width} × ${opts.height} · ${names[opts.renderMode] || 'PNG'}${opts.transparent ? '（透明）' : ''}`;
  }
  function exportCanvas(renderer, opts) {
    const off = document.createElement('canvas'); off.width = opts.width; off.height = opts.height;
    renderer.render(off.getContext('2d'), opts.width, opts.height, opts);
    return off;
  }
  function downloadHighResPng() {
    const opts = getExportOptions();
    const off = exportCanvas(engine, opts);
    const a = document.createElement('a'); a.download = `perspective_${opts.renderMode}_${engine.state.projA}_fov${engine.state.fov}_${opts.width}x${opts.height}.png`;
    a.href = off.toDataURL('image/png'); a.click();
    toast(`已导出 ${opts.width}×${opts.height} ${opts.renderMode.toUpperCase()} 高清图`);
  }
  function downloadVectorSvg() {
    const opts = getExportOptions();
    const svg = engine.exportSVG(opts);
    downloadText(`perspective_${engine.state.projA}_fov${engine.state.fov}.svg`, svg, 'image/svg+xml;charset=utf-8');
    toast('已导出无损矢量 SVG 透视线文件');
  }
  function switchExportTab(tab) {
    const isMoss = tab === 'moss';
    $('expPanelImage').hidden = isMoss; $('expPanelMoss').hidden = !isMoss;
    $('expTabImageBtn').classList.toggle('active', !isMoss); $('expTabMossBtn').classList.toggle('active', isMoss);
    if (isMoss) updateMossPreview(); else updateExportPreview();
  }
  function updateMossPreview() {
    const [W, H] = $('mossResSelect').value.split('x').map(Number);
    const compiled = engine.compileLayout(W, H);
    $('mossJsonOutput').textContent = JSON.stringify(compiled, null, 2);
    const off = document.createElement('canvas');
    const maxPreview = 560, ratio = W / H;
    off.width = ratio >= 1 ? maxPreview : Math.round(maxPreview * ratio);
    off.height = ratio >= 1 ? Math.round(maxPreview / ratio) : maxPreview;
    engine.render(off.getContext('2d'), off.width, off.height, { renderMode: 'standard', transparent: false, grid: true, fov: true, cubes: true, strokes: true, bboxOverlay: true, isExport: true });
    $('mossPreviewImg').src = off.toDataURL('image/png');
  }
  function downloadMossPng() {
    const [W, H] = $('mossResSelect').value.split('x').map(Number);
    const off = document.createElement('canvas'); off.width = W; off.height = H;
    engine.render(off.getContext('2d'), W, H, { renderMode: 'standard', transparent: false, grid: true, fov: true, cubes: true, strokes: true, bboxOverlay: true, isExport: true });
    const a = document.createElement('a'); a.download = `moss_bbox_${engine.state.projA}_${W}x${H}.png`; a.href = off.toDataURL('image/png'); a.click();
    toast(`已下载 ${W}×${H} 带编号 BBox 视口截图`);
  }
  function syncMossRes(val) {
    engine.state.mossRes = val; engine.state.cropRatio = 'moss';
    $('mossResSelect').value = val; $('topMossResSelect').value = val; $('cropRatioSelect').value = 'moss';
    if (!$('exportModal').hidden && !$('expPanelMoss').hidden) updateMossPreview();
    render();
  }

  // ======================= project library =======================
  async function openProjectModal() {
    $('pvProjectModal').hidden = false;
    $('pvProjectName').value = currentProjectName || '';
    await loadProjectList();
  }
  async function loadProjectList() {
    const list = $('pvProjectList'); clear(list);
    try {
      const data = await api('/api/previz/v1/projects');
      const rows = data.projects || [];
      if (!rows.length) { list.appendChild(h('div', 'muted', '还没有已保存工程')); return; }
      rows.forEach((p) => {
        const row = h('div', 'list-row');
        const info = h('span', 'grow truncate', `${p.name} · ${p.object_count} 对象 · ${String(p.updated_at || '').replace('T', ' ')}`);
        row.appendChild(info);
        const load = h('button', 'btn tiny', '载入'); load.type = 'button';
        load.addEventListener('click', async () => {
          try {
            const proj = await api('/api/previz/v1/projects/get?id=' + encodeURIComponent(p.id));
            engine.loadProject(proj); currentProjectId = p.id; currentProjectName = proj.name || p.name || '';
            if (!$('exportModal').hidden) updateMossPreview();
            syncAll(); closeModal('pvProjectModal'); toast(`已载入工程：${currentProjectName}`);
          } catch (e) { toast(e.message); }
        });
        row.appendChild(load);
        if (role.admin) {
          const del = h('button', 'btn tiny danger', '删除'); del.type = 'button';
          del.addEventListener('click', async () => {
            if (!confirm(`确认删除工程「${p.name}」？`)) return;
            try { await api('/api/previz/v1/projects/delete', { method: 'POST', body: JSON.stringify({ id: p.id }) }); if (currentProjectId === p.id) { currentProjectId = null; currentProjectName = ''; } await loadProjectList(); toast('已删除工程'); }
            catch (e) { toast(e.message); }
          });
          row.appendChild(del);
        }
        list.appendChild(row);
      });
    } catch (e) { list.appendChild(h('div', 'notice', e.message)); }
  }
  async function saveServerProject() {
    if (!role.admin) { toast('只读会话不能保存工程'); return; }
    const name = ($('pvProjectName').value || '').trim();
    if (!name) { toast('请填写工程名称'); return; }
    try {
      const body = { name, scene: engine.serializeScene() };
      if (currentProjectId) body.id = currentProjectId;
      const res = await api('/api/previz/v1/projects/save', { method: 'POST', body: JSON.stringify(body) });
      currentProjectId = res.id; currentProjectName = name;
      await loadProjectList(); toast('工程已保存');
    } catch (e) { toast(e.message); }
  }
  async function newProject() {
    currentProjectId = null; currentProjectName = '';
    $('pvProjectName').value = '';
    strokeUndo = []; strokeRedo = [];
    engine.state.sphereStrokes = []; engine.state.strokes3D = [];
    engine.state.layout2dBoxes = []; engine.state.customPoses = [];
    engine.resetState();
    engine.loadScenePreset('human_scale');
    engine.setTool('select'); setTool('select'); engine.applyColorTheme('blueprint');
    engine.state.sceneUndoStack = []; engine.state.sceneRedoStack = [];
    syncAll(); syncThemeUI(); render();
    toast('已新建空白工程（human_scale 起始场景）');
  }
  async function loadSample() {
    engine.loadScene(catalog.sample_spec || {});
    syncAll(); render(); toast('已载入示例场景（sample_spec）');
  }
  function exportProjectJson() {
    const name = currentProjectName || ($('pvProjectName') && $('pvProjectName').value.trim()) || '未命名工程';
    downloadText(`previz_${name.replace(/[\\/:*?"<>|]/g, '_')}.json`, JSON.stringify(engine.serializeProject(name), null, 2), 'application/json;charset=utf-8');
    toast('已导出工程 JSON');
  }
  async function importProjectFile(ev) {
    const file = ev.target.files && ev.target.files[0]; ev.target.value = '';
    if (!file) return;
    if (!role.admin) { toast('只读会话不能导入本地工程'); return; }
    try {
      const text = await readFileText(file, 2 * 1024 * 1024);
      let data;
      try { data = JSON.parse(text); } catch (_) { throw new Error('JSON 格式无效'); }
      const kind = data && data.scene && typeof data.scene === 'object' ? 'project' : 'project';
      if (data && !data.name && !data.scene && file.name) data.name = file.name.replace(/\.[^.]+$/, '').slice(0, 80);
      const res = await api('/api/previz/v1/validate', { method: 'POST', body: JSON.stringify({ kind, data }) });
      engine.loadProject(res.normalized); currentProjectId = null; currentProjectName = res.normalized.name || '';
      syncAll(); render(); if (!$('pvProjectModal').hidden) closeModal('pvProjectModal');
      toast('已载入本地工程');
    } catch (err) { toast(err.message); }
  }

  // ======================= extension library =======================
  async function openLibraryModal() {
    $('pvLibraryModal').hidden = false;
    $('pvLibraryStatus').textContent = '';
    renderLibraryList();
  }
  function renderLibraryList() {
    const list = $('pvLibraryList'); clear(list);
    const cats = { poses: '姿势', views: '视角', scenes: '场景' };
    const add = (kind, label, items) => {
      const head = h('div', 'group-title', `${label}（${items.length}）`);
      list.appendChild(head);
      if (!items.length) { list.appendChild(h('div', 'muted small', '暂无自定义条目')); return; }
      items.forEach((it) => {
        const row = h('div', 'list-row');
        row.appendChild(h('span', 'grow truncate', `${it.name}（${it.id}）`));
        if (role.admin) {
          const del = h('button', 'btn tiny danger', '删除'); del.type = 'button';
          del.addEventListener('click', async () => {
            try { await api('/api/previz/v1/library/delete', { method: 'POST', body: JSON.stringify({ kind: kind.slice(0, -1), id: it.id }) }); await refreshCatalogFromServer(); renderLibraryList(); renderScenePresets(); toast('已删除'); }
            catch (e) { toast(e.message); }
          });
          row.appendChild(del);
        }
        list.appendChild(row);
      });
    };
    add('poses', cats.poses, catalog.poses.custom || []);
    add('views', cats.views, catalog.views.custom || []);
    add('scenes', cats.scenes, catalog.scenes.custom || []);
  }
  async function importPack(dryRun) {
    if (!role.admin) { toast('只读会话不能导入扩展包'); return; }
    let pack;
    try { pack = JSON.parse($('pvLibraryText').value || ''); } catch (_) { $('pvLibraryStatus').textContent = 'JSON 格式无效'; return; }
    try {
      const res = await api('/api/previz/v1/library/import', { method: 'POST', body: JSON.stringify({ pack, dry_run: dryRun, replace_existing: false }) });
      const fmt = (o) => Object.entries(o || {}).filter(([, v]) => v && v.length).map(([k, v]) => `${k}:${v.length}`).join(' ') || '无';
      $('pvLibraryStatus').textContent = `${dryRun ? '预演' : '已导入'} · 新增 ${fmt(res.added)} · 替换 ${fmt(res.replaced)} · 分类 +${res.categories_added || 0}${dryRun ? '（尚未写入）' : ''}`;
      if (!dryRun) {
        await refreshCatalogFromServer(); renderLibraryList(); renderScenePresets(); toast('扩展包已导入');
      }
    } catch (e) { $('pvLibraryStatus').textContent = '失败：' + e.message; }
  }
  async function exportLibrary() {
    try {
      const pack = await api('/api/previz/v1/library/export');
      downloadText('previz-pack.json', JSON.stringify(pack, null, 2), 'application/json;charset=utf-8');
      toast('已导出用户扩展包');
    } catch (e) { toast(e.message); }
  }
  function randomId(prefix) {
    const bytes = new Uint8Array(4);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(bytes);
    else for (let i = 0; i < 4; i++) bytes[i] = Math.floor(Math.random() * 256);
    return prefix + Array.from(bytes).map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  async function saveCustomPose() {
    if (!role.admin) { toast('只读会话不能收藏姿势'); return; }
    const sel = currentHuman(); if (!sel) { toast('请先选中一个人偶'); return; }
    const idx = (catalog.poses.custom || []).length + 1;
    for (let attempt = 0; attempt < 3; attempt++) {
      const id = randomId('custom_');
      const item = { id, name: `自定义姿势 #${idx}`, cat: 'custom', tag: '用户收藏 · 360°球关节', hipDrop: typeof sel.hipDropOverride === 'number' ? sel.hipDropOverride : 0, j: { ...engine.defaultJoints(), ...(sel.joints || {}) } };
      try {
        await api('/api/previz/v1/library/save', { method: 'POST', body: JSON.stringify({ kind: 'pose', item, update: false }) });
        await refreshCatalogFromServer(); renderPoseLibrary(); toast(`已收藏为「${item.name}」`);
        return;
      } catch (e) {
        if (e.code === 'conflict') continue;
        toast(e.message); return;
      }
    }
    toast('自定义姿势 ID 冲突，请重试');
  }
  async function saveCustomView() {
    if (!role.admin) { toast('只读会话不能收藏视角'); return; }
    const s = engine.state;
    const patch = {
      projA: s.projA, projB: s.projB, blendEnabled: s.blendEnabled, blendWeight: s.blendWeight,
      fov: s.fov, yaw: s.yaw, pitch: s.pitch, roll: s.roll, camMode: s.camMode, camDist: s.camDist,
      orbitTarget: { ...s.orbitTarget }, freeCamPos: { ...s.freeCamPos }, clampAboveGround: s.clampAboveGround
    };
    const idx = (catalog.views.custom || []).length + 1;
    for (let attempt = 0; attempt < 3; attempt++) {
      const item = { id: randomId('custom_'), name: `我的视角 #${idx}`, cat: 'custom', patch };
      try {
        await api('/api/previz/v1/library/save', { method: 'POST', body: JSON.stringify({ kind: 'view', item, update: false }) });
        await refreshCatalogFromServer(); toast('已收藏当前视角'); return;
      } catch (e) {
        if (e.code === 'conflict') continue;
        toast(e.message); return;
      }
    }
    toast('自定义视角 ID 冲突，请重试');
  }

  // ======================= external reference pose gallery =======================
  const refs = { galleries: [], current: '', total: 0, offset: 0, groups: [], cardImage: new Map(), lightbox: null, seq: 0 };
  async function openRefs() {
    $('pvRefsModal').hidden = false;
    $('pvRefsStatus').textContent = '读取中…';
    $('pvRefsNotice').textContent = '';
    try {
      const data = await api('/api/previz/v1/refs/galleries');
      refs.galleries = data.galleries || [];
      renderRefsGalleries();
      if (refs.galleries.length) {
        const keep = refs.galleries.find((g) => g.id === refs.current);
        $('pvRefsGallery').value = keep ? keep.id : refs.galleries[0].id;
        refs.current = $('pvRefsGallery').value;
        loadRefsFilters(); await loadRefsGroups(true);
      } else {
        clear($('pvRefsGrid')); $('pvRefsMore').hidden = true; $('pvRefsEmpty').hidden = false;
        $('pvRefsEmpty').textContent = '未登记外部姿势参考库。本插件不附带任何素材：可安装 ComfyUI 姿势库节点（如 Goohai 加载图库）或从上游下载 ai-pose-gallery-zh 后，在下方登记其本地目录（需本机管理员，填绝对路径）。';
        $('pvRefsStatus').textContent = '未登记参考库（需要用户自行下载/安装，插件不随包分发素材）。';
      }
    } catch (e) { $('pvRefsStatus').textContent = '读取失败：' + e.message; }
  }
  function renderRefsGalleries() {
    const sel = $('pvRefsGallery'); clear(sel);
    refs.galleries.forEach((g) => option(sel, g.id, `${g.title}${g.available ? `（${g.count} 条/${g.groups} 组）` : '（不可用）'}`, g.id === refs.current));
    const attr = (refs.galleries[0] && refs.galleries[0].attribution) || (catalog && catalog.attribution);
    const n = $('pvRefsNotice'); clear(n);
    if (attr) {
      n.appendChild(h('div', '', `${attr.title} — ${attr.author}`));
      n.appendChild(h('div', '', attr.license));
      const links = h('div', 'row wrap');
      (attr.upstream || []).forEach((u) => {
        if (!/^https?:\/\//.test(u)) return;
        const a = document.createElement('a'); a.href = u; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.textContent = u;
        links.appendChild(a);
      });
      n.appendChild(links);
    }
  }
  function loadRefsFilters() {
    const g = refs.galleries.find((x) => x.id === refs.current);
    const fill = (id, label, items) => {
      const sel = $(id); clear(sel); option(sel, '', `全部${label}`, true);
      (items || []).forEach((it) => option(sel, it.name, `${it.name} (${it.count})`));
    };
    fill('pvRefsSystem', '体系', g && g.systems); fill('pvRefsCategory', '分类', g && g.categories); fill('pvRefsAngle', '角度', g && g.angles);
    if (g && !g.available) $('pvRefsStatus').textContent = `参考库不可用：${g.warning || '源目录缺失'}（移除登记后重新登记即可）`;
    else if (g) $('pvRefsStatus').textContent = `${g.title} · ${g.count} 条 / ${g.groups} 组 · 仅本地浏览`;
  }
  function refsQuery() {
    const p = new URLSearchParams();
    p.set('gallery', refs.current);
    const q = $('pvRefsQuery').value.trim(); if (q) p.set('q', q);
    for (const [id, key] of [['pvRefsSystem', 'system'], ['pvRefsCategory', 'category'], ['pvRefsAngle', 'angle']]) {
      const v = $(id).value; if (v) p.set(key, v);
    }
    p.set('limit', '24');
    return p;
  }
  async function loadRefsGroups(reset) {
    if (!refs.current) return;
    const seq = ++refs.seq;
    if (reset) { refs.offset = 0; refs.groups = []; refs.cardImage.clear(); clear($('pvRefsGrid')); }
    const p = refsQuery(); p.set('offset', String(refs.offset));
    try {
      const data = await api('/api/previz/v1/refs/groups?' + p.toString());
      if (seq !== refs.seq) return;
      refs.total = data.total; refs.groups = reset ? data.items : refs.groups.concat(data.items);
      refs.offset = refs.groups.length;
      $('pvRefsEmpty').hidden = data.items.length > 0 || refs.total > 0;
      if (!refs.total) { $('pvRefsEmpty').hidden = false; $('pvRefsEmpty').textContent = '没有匹配的参考姿势'; }
      data.items.forEach((g) => renderRefGroupCard(g));
      $('pvRefsMore').hidden = refs.offset >= refs.total;
    } catch (e) { if (seq === refs.seq) $('pvRefsStatus').textContent = '加载失败：' + e.message; }
  }
  function renderRefGroupCard(group) {
    const card = h('div', 'pose-card ref-card');
    const img = document.createElement('img');
    img.loading = 'lazy'; img.alt = `${group.name} ${group.angles[0] ? group.angles[0].angle : ''}`;
    img.onerror = () => { img.onerror = null; img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="400"><rect width="300" height="400" fill="#131d31"/><text x="150" y="200" fill="#93a6c4" font-size="16" text-anchor="middle">无缩略图</text></svg>'); };
    img.src = group.angles[0] ? group.angles[0].thumb_url : '';
    refs.cardImage.set(group.group_id, img);
    card.appendChild(img);
    const head = h('div', 'pose-head'); head.appendChild(h('strong', '', group.name)); head.appendChild(h('span', 'pill', group.number)); card.appendChild(head);
    card.appendChild(h('div', 'muted small', `${group.system} · ${group.category}`));
    const angles = h('div', 'row wrap angle-row');
    group.angles.forEach((a, idx) => {
      const b = h('button', 'btn tiny', a.angle); b.type = 'button';
      b.addEventListener('click', (ev) => {
        ev.stopPropagation();
        img.src = a.thumb_url;
        refs.lightbox = { groupIndex: refs.groups.findIndex((x) => x.group_id === group.group_id), angleIndex: idx };
        openLightbox();
      });
      angles.appendChild(b);
    });
    card.appendChild(angles);
    card.addEventListener('click', () => { refs.lightbox = { groupIndex: refs.groups.findIndex((x) => x.group_id === group.group_id), angleIndex: 0 }; openLightbox(); });
    $('pvRefsGrid').appendChild(card);
  }
  function openLightbox() {
    const lb = refs.lightbox; if (!lb) return;
    const group = refs.groups[lb.groupIndex]; if (!group) return;
    const angle = group.angles[lb.angleIndex] || group.angles[0];
    if (!angle) { toast('该参考姿势没有可用角度'); return; }
    $('pvRefImage').src = angle.image_url;
    $('pvRefMeta').textContent = '';
    [['姿势编号', group.number], ['姿势名称', group.name], ['角度', angle.angle], ['体系', group.system], ['分类', group.category], ['检索', angle['检索']]].forEach(([k, v]) => {
      const row = h('div', 'meta-row'); row.appendChild(h('span', 'muted', k)); row.appendChild(h('span', '', v)); $('pvRefMeta').appendChild(row);
    });
    const wrap = $('pvRefAngles'); clear(wrap);
    group.angles.forEach((a, idx) => {
      const b = h('button', 'btn tiny' + (idx === lb.angleIndex ? ' active' : ''), a.angle); b.type = 'button';
      b.addEventListener('click', () => { refs.lightbox.angleIndex = idx; openLightbox(); });
      wrap.appendChild(b);
    });
    $('pvRefPrev').disabled = lb.groupIndex <= 0; $('pvRefNext').disabled = lb.groupIndex >= refs.groups.length - 1;
    $('pvRefLightbox').hidden = false;
  }
  function moveRefGroup(delta) {
    if (!refs.lightbox) return;
    const idx = refs.lightbox.groupIndex + delta;
    if (idx < 0 || idx >= refs.groups.length) return;
    refs.lightbox.groupIndex = idx; refs.lightbox.angleIndex = 0; openLightbox();
  }
  function setRefAsBg() {
    if (!refs.lightbox) return;
    const group = refs.groups[refs.lightbox.groupIndex]; const a = group && group.angles[refs.lightbox.angleIndex];
    if (!a) return;
    loadReference(a.image_url);
  }
  function loadReference(url) {
    const img = new Image();
    img.onload = () => {
      engine.state.refImg = img; engine.state.refOpacity = parseFloat($('refOpacitySlider').value) || 0.4;
      render(); closeModal('pvRefLightbox'); closeModal('pvRefsModal'); toast('已设为 3D 参考底图（仅当前会话）');
    };
    img.onerror = () => toast('参考图加载失败');
    img.src = url;
  }
  function copyRefInfo() {
    if (!refs.lightbox) return;
    const group = refs.groups[refs.lightbox.groupIndex]; const a = group && group.angles[refs.lightbox.angleIndex]; if (!a) return;
    copyText(`${group.number}｜${group.name}｜${a.angle}｜${group.system}｜${group.category}`, '已复制参考信息');
  }
  async function registerRefs() {
    if (!role.localAdmin) { toast('仅本机管理员可登记参考库'); return; }
    const path = $('pvRefsPath').value.trim(); if (!path) { toast('请输入绝对路径'); return; }
    try {
      const res = await api('/api/previz/v1/refs/register', { method: 'POST', body: JSON.stringify({ path, title: $('pvRefsTitle').value.trim() || undefined }) });
      toast(`参考库已${res.created ? '登记' : '更新'}：${res.count} 条 / ${res.groups} 组`);
      $('pvRefsPath').value = ''; $('pvRefsTitle').value = ''; refs.current = res.id; await openRefs();
    } catch (e) { toast(e.message); }
  }
  async function removeRefs() {
    if (!role.localAdmin) { toast('仅本机管理员可移除登记'); return; }
    if (!refs.current) return;
    if (!confirm('仅移除参考库登记，不会删除源目录文件。确认？')) return;
    try {
      await api('/api/previz/v1/refs/remove', { method: 'POST', body: JSON.stringify({ id: refs.current }) });
      refs.current = ''; toast('已移除参考库登记'); await openRefs();
    } catch (e) { toast(e.message); }
  }

  // ======================= role / init =======================
  function applyRole() {
    $('pvReadonlyBadge').hidden = role.admin;
    const disable = (id, hide) => { const el = $(id); if (!el) return; el.disabled = !role.admin; if (hide) el.hidden = !role.admin; };
    disable('loadProjectInput'); disable('pvProjectSave'); disable('pvProjectNew'); disable('pvProjectImport');
    disable('saveCustomPoseBtn'); disable('pvSaveCurrentView');
    disable('pvLibraryImport'); disable('pvLibraryDryRun'); disable('pvLibraryFile'); disable('pvLibraryText');
    const localOnly = (id, hide) => { const el = $(id); if (!el) return; el.disabled = !role.localAdmin; if (hide) el.hidden = !role.localAdmin; };
    localOnly('pvRefsRegister', true); localOnly('pvRefsRemove', true); localOnly('pvRefsPath', true); localOnly('pvRefsTitle', true);
  }
  let renderLoopActive = true;
  window.addEventListener('pagehide', () => { renderLoopActive = false; });
  window.addEventListener('pageshow', () => { renderLoopActive = true; });
  function startRenderLoop() {
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    function tick() {
      if (!renderLoopActive) return;
      if (engine.needsRender && canvas) {
        const rect = canvas.parentElement.getBoundingClientRect();
        const w = Math.max(1, Math.floor(rect.width)), hh = Math.max(1, Math.floor(rect.height));
        const pw = Math.floor(w * dpr), ph = Math.floor(hh * dpr);
        if (canvas.width !== pw || canvas.height !== ph) { canvas.width = pw; canvas.height = ph; }
        canvasCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
        engine.render(canvasCtx, w, hh, {});
        engine.needsRender = false;
      }
      if (engine.state.morphPlaying && engine.state.blendEnabled) {
        const s = engine.state;
        s.blendWeight += 0.008 * (window._morphDir || 1);
        if (s.blendWeight >= 1) { s.blendWeight = 1; window._morphDir = -1; }
        if (s.blendWeight <= 0) { s.blendWeight = 0; window._morphDir = 1; }
        syncCameraUI(); engine.needsRender = true;
      }
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }
  let pendingMaterial;
  window.receivePanelData = data => {
    if (!window.Previz) { pendingMaterial = data; return; }
    if (!role.localAdmin) return toast('仅本机管理员可接收素材');
    if (data?.target === 'references') return openRefs();
    if (data?.target === 'library') return openLibraryModal();
    if (data?.target !== 'previz' || !Array.isArray(data.items)) return;
    const find = key => data.items.find(item => item[key])?.[key];
    const pose = catalog.poses.library.find(item => item.id === find('poseId'));
    const view = catalog.views.items.find(item => item.id === find('viewId'));
    const scene = catalog.scenes.items.find(item => item.id === find('sceneId'));
    if ((find('poseId') && !pose) || (find('viewId') && !view) || (find('sceneId') && !scene)) {
      return toast('预设已变化，请刷新素材中心后重新选择');
    }
    if (scene) engine.loadScenePreset(scene.id);
    if (pose) applyPosePreset(pose);
    if (view) engine.applyView(view);
    syncAll();
    render();
    const ref = find('reference');
    if (ref) loadReference('/api/previz/v1/refs/image?' + new URLSearchParams({gallery:ref.gallery,item:ref.item,size:'full'}));
  };
  async function init() {
    canvas = $('mainCanvas');
    canvasCtx = canvas.getContext('2d');
    // 先绑定界面事件：角色/目录请求失败或延迟时，顶栏、侧栏与弹窗仍可关闭/操作。
    bindEvents();
    try {
      const me = await api('/api/me');
      role.admin = me.role === 'admin'; role.localAdmin = me.local_admin === true; role.viewer = me.viewer === true;
    } catch (_) { /* 页面要求已登录；角色探测失败按只读处理 */ }
    applyRole();
    try {
      catalog = await api('/api/previz/v1/catalog');
    } catch (e) {
      notice('读取 previz 目录失败：' + e.message);
      return;
    }
    engine = window.PrevizEngine.create(catalog);
    frustumApi = window.PrevizEngine.createFrustumApi(engine, {});
    window.FRUSTUM_API = frustumApi;
    window.Previz = {
      version: '1.0.0',
      get engine() { return engine; },
      get catalog() { return catalog; },
      set catalog(v) { catalog = v; },
      registerModule(def) { if (def && def.id) modules[def.id] = def; renderModules(); },
      registerProjection(def) { return engine.registerProjection(def); },
      applyCatalog(cat) { catalog = cat; engine.setCatalog(cat); window.Previz.catalog = cat; syncAll(); },
      openModule,
      applyView(view) { engine.applyView(view); return engine.state; }
    };
    modules.frustum3d = { id: 'frustum3d', mount() {} };
    if (window.BridgeSDK && typeof window.BridgeSDK.onUnauthorized === 'function') {
      window.BridgeSDK.onUnauthorized(() => {
        role = { admin: false, localAdmin: false, viewer: true };
        applyRole();
        notice('会话已过期或登录失效：写操作已禁用，请重新登录。');
      });
    }
    populateStaticSelects();
    if (window.parent !== window) document.body.classList.add('embedded');
    renderModules();
    renderPosePreviewViews();
    engine.loadScenePreset('human_scale');
    engine.setTool('select');
    engine.applyColorTheme('blueprint');
    setTool('select');
    syncAll();
    syncThemeUI();
    startRenderLoop();
    renderSceneObjectUIOnly();
    installCreativeBridge();
    installWorkflowSend();
    if (pendingMaterial) {
      window.receivePanelData(pendingMaterial);
      pendingMaterial = null;
    }
  }

  function workflowScene(output) {
    const options = getExportOptions();
    const scene = window.PrevizEngine.create(catalog);
    scene.loadProject(structuredClone(engine.serializeProject('构图')));
    const state = engine.state;
    let [width,height] = state.mossRes.split('x').map(Number);
    if ((output && output !== 'layout') || (!output && state.cropRatio === 'none')) {
      ({width,height} = options);
    } else if (!output && state.cropRatio !== 'moss') {
      const [w,h] = state.cropRatio.split(':').map(Number);
      // Keep integer aspect presets exact on the 16 px grid used by MOSS.
      const ideal = Math.sqrt(width * height / (w * h));
      const scale = Number.isInteger(w) ? Math.round(ideal / 16) * 16 : ideal;
      width = Math.round(w * scale / 16) * 16;
      height = Math.round(h * scale / 16) * 16;
    }
    const layout = scene.compile(width,height,{includeSources:true}).moss_draft_skeleton;
    function channel(mode, scale = 1) {
      return exportCanvas(scene, {...options, renderMode:mode === 'bbox' ? 'standard' : mode,
        width:Math.round(width*scale), height:Math.round(height*scale), bboxOverlay:mode === 'bbox' || options.bboxOverlay});
    }
    return {
      output, layout, camera:scene.buildAiCameraPrompt(),
      preview(mode) {
        const scale = Math.min(1, 360 / Math.max(width,height));
        return channel(mode,scale).toDataURL();
      },
      async file(mode) {
        const canvas = channel(mode);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
        if (!blob) throw Error('无法渲染构图，请降低分辨率重试');
        return new File([blob], 'previz_' + mode + '_' + crypto.randomUUID() + '.png', {type:blob.type});
      }
    };
  }

  function installWorkflowSend() {
    if (!role.localAdmin || window.parent === window) return;
    const inline = window.parent.ToolflowAdapter;
    const host = window.parent.agentBridgePanels || window.parent.parent.agentBridgePanels;
    if (!inline && !host?.list().some(panel => panel.id === 'toolflow')) return;
    function connect(id, output) {
      const button = $(id);
      button.hidden = id === 'repeatWorkflowBtn';
      button.onclick = async () => {
        button.disabled = true;
        try {
          const scene = workflowScene(output());
          if (inline) {
            await inline.openScene(document, scene, id === 'repeatWorkflowBtn');
          } else if (!host.openScene(document, scene)) throw Error('请先启用工作流工具台');
          $('exportModal').hidden = true;
        } catch (error) { toast(error.message); }
        finally { button.disabled = false; }
      };
    }
    connect('sendWorkflowBtn', () => '');
    connect('sendImageBtn', () => $('exportModeSelect').value);
    connect('sendLayoutBtn', () => 'layout');
    if (inline) {
      let lastOutput = '';
      connect('repeatWorkflowBtn', () => lastOutput);
      window.workflowSent = (message, output) => {
        lastOutput = output;
        $('repeatWorkflowBtn').hidden = false;
        toast(message);
      };
    }
  }

  function installCreativeBridge(){
    const ticket = new URLSearchParams(location.search).get('creative');
    if (!role.localAdmin || !/^[a-f0-9]{32}$/.test(ticket || '') || window.parent === window) return;
    const emit = (type, payload = {}) => window.parent.postMessage({type,ticket,...payload},location.origin);
    const initial = structuredClone(engine.serializeProject('构图'));
    let active = '', restoring = false, last = '';
    const snapshot = () => engine.serializeProject('构图');
    function push(force) {
      if(!active || restoring) return;
      const project = snapshot(), data = JSON.stringify(project);
      if(data !== last || force) {
        last = data;
        emit('scene.save',{page:active,project});
      }
    }
    window.addEventListener('message', async ev => {
      const m=ev.data;
      if(ev.source!==window.parent || ev.origin!==location.origin || m?.ticket!==ticket) return;
      if(m.type==='scene.load' && !restoring) {
        push(true);restoring=true;
        try{
          const project=m.project ? (await api('/api/previz/v1/validate',{
            method:'POST',body:JSON.stringify({kind:'project',data:m.project})
          })).normalized : structuredClone(initial);
          engine.loadProject(project);currentProjectId=null;currentProjectName='';
          active=m.page;syncAll();render();last=JSON.stringify(snapshot());
          emit('scene.loaded',{page:active});
        } catch(_){active='';emit('scene.error',{page:m.page});}
        finally{restoring=false;}
      } else if(m.page===active && !restoring){
        if(m.type==='scene.capture') {
          push(true);
          try{
            const W=Math.min(8192,Math.max(64,m.width|0)),H=Math.min(8192,Math.max(64,m.height|0));
            const data=engine.compile(W,H);
            emit('scene.layout',{page:active,layout:data.moss_draft_skeleton,caption:engine.buildAiCameraPrompt()});
          }catch(_){emit('scene.error',{page:active});}
        } else if(m.type==='scene.flush')push(true);
      }
    });
    window.setInterval(()=>push(false),1100);
    emit('scene.ready');
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
