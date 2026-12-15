/* extractor 前端 · 从画师与图鉴选择标签（同源 iframe picker + postMessage 回填） */
'use strict';

var pickerState = { active: false, ticket: '', frame: null };
var pickerListenersBound = false;

function randomPickerTicket() {
  try {
    if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
      var bytes = new Uint8Array(16);
      window.crypto.getRandomValues(bytes);
      var out = '';
      for (var i = 0; i < bytes.length; i++) out += ('0' + bytes[i].toString(16)).slice(-2);
      return out;
    }
  } catch (e) { /* fall through */ }
  var fallback = '';
  for (var j = 0; j < 32; j++) fallback += Math.floor(Math.random() * 16).toString(16);
  return fallback;
}

function tagPickerDialog() { return $('#tagPickerBox'); }

function openTagPicker() {
  if (!S || S.mode !== 'plugin' || !S.canWrite) return;
  var dialog = tagPickerDialog();
  var frame = $('#tagPickerFrame');
  if (!dialog || !frame) return;
  var composer = $('#composer');
  if (composer) composer.hidden = false;
  var ticket = randomPickerTicket();
  pickerState.active = true;
  pickerState.ticket = ticket;
  pickerState.frame = frame;
  frame.src = '/plugin/tag_library/?picker=extractor&ticket=' + encodeURIComponent(ticket);
  if (typeof dialog.showModal === 'function') {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute('open', 'open');
  }
  if (typeof syncScrollLock === 'function') syncScrollLock();
}

function closeTagPicker() {
  var wasActive = pickerState.active;
  pickerState.active = false;
  pickerState.ticket = '';
  pickerState.frame = null;
  var dialog = tagPickerDialog();
  var frame = $('#tagPickerFrame');
  if (frame) frame.src = 'about:blank';
  if (dialog) {
    if (dialog.open && typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
  }
  if (typeof syncScrollLock === 'function') syncScrollLock();
  return wasActive;
}

function onTagPickerMessage(ev) {
  if (!pickerState.active) return;
  var dialog = tagPickerDialog();
  var frame = $('#tagPickerFrame');
  var result = C.validateTagPickerMessage(
    ev.data, pickerState.ticket, ev.source, ev.origin, pickerState, !!(dialog && dialog.open)
  );
  if (!result.ok) return;
  closeTagPicker();
  var textEl = $('#composeText');
  if (!textEl) return;
  var nextText = C.appendTagText(textEl.value, result.tags);
  textEl.value = nextText;
  var composer = $('#composer');
  if (composer) composer.hidden = false;
  if (typeof toast === 'function') toast('已加入 ' + result.tags.length + ' 个标签到编辑框');
  if (typeof setText === 'function') setText($('#composeCount'), nextText.length + ' 字');
  try { textEl.focus(); } catch (e) { /* ignore */ }
}

function bindTagPickerEvents() {
  if (pickerListenersBound) return;
  pickerListenersBound = true;
  var dialog = tagPickerDialog();
  if (dialog) {
    dialog.addEventListener('cancel', function (ev) {
      if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
      closeTagPicker();
    });
    dialog.addEventListener('close', function () {
      if (pickerState.active) closeTagPicker();
    });
    dialog.addEventListener('click', function (ev) {
      if (ev.target === dialog) closeTagPicker();
    });
  }
  window.addEventListener('message', onTagPickerMessage);
}

async function initTagPicker() {
  var btn = $('#btnTagPicker');
  if (!btn) return;
  bindTagPickerEvents();
  btn.hidden = true;
  if (!S || S.mode !== 'plugin' || !S.canWrite) return;
  try {
    var api = (window.BridgeSDK && typeof window.BridgeSDK.api === 'function')
      ? window.BridgeSDK.api('/api/plugins', { timeout: 5000 })
      : null;
    if (!api) return;
    var data = await api;
    var panels = (data && Array.isArray(data.panels)) ? data.panels : [];
    if (panels.some(function (panel) { return panel && panel.plugin_id === 'tag_library'; })) {
      btn.hidden = false;
    }
  } catch (e) {
    /* 未安装或未登录时不显示入口 */
  }
}
