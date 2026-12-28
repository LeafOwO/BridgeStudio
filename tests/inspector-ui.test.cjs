// Image Meta Inspector 前端粘贴/拖入与图片类型白名单的离线检查（PR #9 审计修复）。
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const root = join(__dirname, '..');
const source = readFileSync(join(root, 'companions/ComfyUI-Image-Meta-Inspector/web/image_meta_inspector.js'), 'utf8');

class FakeFormData {
  constructor() {
    this.entries = [];
  }
  append(...args) {
    this.entries.push(args);
  }
}

function loadRuntime({nodes = []} = {}) {
  const uploads = [];
  const api = {
    addEventListener() {},
    fetchApi(path, init) {
      uploads.push({path, init});
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({name: 'uploaded.png', subfolder: ''}),
      });
    },
  };
  const app = {
    graph: {_nodes: nodes},
    canvas: {},
    registerExtension() {},
    workflowManager: {},
  };
  const context = {
    console,
    api,
    app,
    setTimeout: () => 0,
    clearTimeout: () => {},
    URL,
    URLSearchParams,
    TextEncoder,
    FormData: FakeFormData,
    document: {
      getElementById: () => null,
      createElement: () => ({style: {}, appendChild() {}, addEventListener() {}}),
      head: {appendChild() {}},
    },
  };
  context.window = context;
  context.globalThis = context;
  context.addEventListener = () => {};
  context.open = () => {};
  context.HTMLElement = class HTMLElement {};
  context.HTMLInputElement = class HTMLInputElement extends context.HTMLElement {};
  context.HTMLTextAreaElement = class HTMLTextAreaElement extends context.HTMLElement {};
  vm.createContext(context);
  // 浏览器端是 ES module；离线测试只剥掉两个 import 并用上面的 app/api 桩。
  const code = source
    .replace(/^import .*$/gm, '')
    .replace(/import\.meta\.url/g, '"https://example.invalid/imi.js"')
    .replace(/await import\(url\.href\);?/g, 'await Promise.resolve();');
  vm.runInContext(code, context);
  const runtime = context.__imiRuntime;
  assert.ok(runtime, 'runtime mounted');
  return {context, runtime, app, api, uploads};
}

function makeNode(id, type = 'ImageMetaInspector') {
  const calls = [];
  const widget = {
    name: 'image',
    value: '',
    options: {values: []},
    callback(path) {
      calls.push(path);
    },
  };
  const node = {
    id,
    type,
    widgets: [widget],
    isUploading: false,
    onWidgetChanged(...args) {
      calls.push(args);
    },
    __calls: calls,
    widget,
  };
  return node;
}

function fileEntry(file) {
  return {
    clipboardData: {
      items: [{kind: 'file', getAsFile: () => file}],
      files: [],
      getData: () => '',
    },
  };
}

async function flush() {
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
}

test('isImageFile only accepts well-known bitmap types and extensions', () => {
  const {runtime} = loadRuntime();
  for (const [name, type] of [
    ['a.png', 'image/png'], ['a.jpg', 'image/jpeg'], ['a.jpeg', 'image/jpeg'],
    ['a.webp', 'image/webp'], ['a.gif', 'image/gif'], ['a.bmp', 'image/bmp'],
  ]) {
    assert.equal(runtime.isImageFile({name, type}), true, `${name} ${type}`);
  }
  assert.equal(runtime.isImageFile({name: 'a.svg', type: 'image/svg+xml'}), false);
  assert.equal(runtime.isImageFile({name: 'a.png', type: 'image/svg+xml'}), false);
  assert.equal(runtime.isImageFile({name: 'a.txt', type: 'text/plain'}), false);
  assert.equal(runtime.isImageFile({name: 'a.svg', type: ''}), false);
  assert.equal(runtime.isImageFile({name: 'no-type.bmp', type: ''}), true);
  assert.equal(runtime.isImageFile(null), false);
});

test('pasteTargetNode follows current > hovered > selected priority and never steals other image nodes', () => {
  const a = makeNode('1');
  const b = makeNode('2');
  const other = {id: '3', type: 'LoadImage', imgs: ['x.png']};
  const {runtime, app, context} = loadRuntime({nodes: [a, b, other]});

  app.canvas = {current_node: other, selected_nodes: {1: a, 2: b}};
  assert.equal(runtime.pasteTargetNode(), null);

  app.canvas = {current_node: a, selected_nodes: {2: b}};
  assert.equal(runtime.pasteTargetNode(), a);

  app.canvas = {current_node: null, selected_nodes: {1: a, 2: b}};
  assert.equal(runtime.pasteTargetNode(), b);

  // 通过节点表面 pointerenter 设置悬停优先级
  const listeners = {};
  a.__imiWrap = {
    addEventListener(type, fn) {
      listeners[type] = fn;
    },
  };
  runtime.bindNodeSurface(a);
  listeners.pointerenter();
  app.canvas = {current_node: null, selected_nodes: {2: b}};
  assert.equal(runtime.pasteTargetNode(), a);
  listeners.pointerleave();
  assert.equal(runtime.pasteTargetNode(), b);
  // 确认绑定只在 canvas 等全局对象上，不需要 document 也可工作
  assert.ok(context.HTMLInputElement);
});

test('handlePaste uploads the clipboard image with ComfyUI input form fields', async () => {
  const node = makeNode('1');
  const {runtime, app, uploads, context, api} = loadRuntime({nodes: [node]});
  app.canvas = {current_node: node, selected_nodes: {}};
  const file = {name: 'shot.png', type: 'image/png'};
  const event = Object.assign(fileEntry(file), {
    defaultPrevented: false,
    target: null,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopImmediatePropagation() {},
  });
  runtime.handlePaste(event);
  await flush();
  assert.equal(event.defaultPrevented, true);
  assert.equal(event.__imiHandled, true);
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].path, '/upload/image');
  assert.equal(uploads[0].init.method, 'POST');
  assert.ok(uploads[0].init.body instanceof FakeFormData);
  const fields = uploads[0].init.body.entries;
  assert.deepEqual(fields[0], ['image', file, 'shot.png']);
  assert.deepEqual(fields[1], ['type', 'input']);
  assert.equal(node.widget.value, 'uploaded.png');
  assert.deepEqual(node.widget.options.values, ['uploaded.png']);
  assert.ok(node.__calls.includes('uploaded.png'));
  assert.ok(api);
  assert.ok(context);
});

test('handlePaste yields to editable inputs containing text and ignores SVG images', async () => {
  const node = makeNode('1');
  const {runtime, app, uploads, context} = loadRuntime({nodes: [node]});
  app.canvas = {current_node: node, selected_nodes: {}};
  const input = Object.assign(new context.HTMLInputElement(), {type: 'text', isContentEditable: false});
  const file = {name: 'shot.png', type: 'image/png'};
  const textEvent = Object.assign(fileEntry(file), {
    defaultPrevented: false,
    target: input,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopImmediatePropagation() {},
  });
  textEvent.clipboardData.getData = (kind) => (kind === 'text/plain' ? 'hello' : '');
  runtime.handlePaste(textEvent);
  await flush();
  assert.equal(textEvent.defaultPrevented, false);
  assert.equal(uploads.length, 0);

  // 剪贴板里只有 SVG：不是支持的位图，完全不接管
  const svgEvent = Object.assign(fileEntry({name: 'x.svg', type: 'image/svg+xml'}), {
    defaultPrevented: false,
    target: null,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopImmediatePropagation() {},
  });
  runtime.handlePaste(svgEvent);
  await flush();
  assert.equal(svgEvent.defaultPrevented, false);
  assert.equal(uploads.length, 0);

  // 可编辑控件但没有纯文本时仍允许粘贴图片
  const emptyTextEvent = Object.assign(fileEntry(file), {
    defaultPrevented: false,
    target: input,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopImmediatePropagation() {},
  });
  runtime.handlePaste(emptyTextEvent);
  await flush();
  assert.equal(emptyTextEvent.defaultPrevented, true);
  assert.equal(uploads.length, 1);
});

test('a late image upload never overwrites a newer selection or a replaced graph', async () => {
  for (const action of ['selection', 'graph', 'widget']) {
    const node = makeNode('1');
    const {runtime, app, api} = loadRuntime({nodes: [node]});
    app.canvas.current_node = node;
    let finish, captures = 0;
    app.workflowManager.activeWorkflow = {changeTracker: {captureCanvasState() { captures++; }}};
    api.fetchApi = () => new Promise(resolve => { finish = resolve; });
    runtime.handlePaste({...fileEntry({name: 'old.png', type: 'image/png'}), preventDefault() {}});
    assert.equal(node.isUploading, true);
    if (action === 'selection') node.widget.value = 'new.png';
    if (action === 'graph') app.graph = {_nodes: [makeNode('1')]};
    if (action === 'widget') node.widgets = [makeNode('2').widget];
    finish({ok: true, json: async () => ({name: 'old.png'})});
    await flush();
    assert.equal(node.widget.value, action === 'selection' ? 'new.png' : '', action);
    assert.deepEqual(node.widget.options.values, []);
    assert.equal(node.__calls.length, 0);
    assert.equal(captures, 0);
    assert.equal(node.isUploading, false);
  }
});

test('node drop handler accepts bitmap files and rejects SVG', async () => {
  const node = makeNode('1');
  const {runtime, uploads} = loadRuntime({nodes: [node]});
  const listeners = {};
  node.__imiWrap = {
    addEventListener(type, fn) {
      listeners[type] = fn;
    },
  };
  runtime.bindNodeSurface(node);
  const svgDrop = {
    dataTransfer: {files: [{name: 'x.svg', type: 'image/svg+xml'}], types: ['Files']},
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {},
  };
  listeners.drop(svgDrop);
  await flush();
  assert.equal(svgDrop.defaultPrevented, undefined);
  assert.equal(uploads.length, 0);

  const pngDrop = {
    dataTransfer: {files: [{name: 'pic.png', type: 'image/png'}], types: ['Files']},
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {},
  };
  listeners.drop(pngDrop);
  await flush();
  assert.equal(pngDrop.defaultPrevented, true);
  assert.equal(uploads.length, 1);
  assert.equal(node.widget.value, 'uploaded.png');
});
