// Route unclaimed file drops after the destination's own handlers have run.
(() => {
  'use strict';
  const image = file => file.type?.startsWith('image/') || /\.(png|jpe?g|webp)$/i.test(file.name);
  const hasImage = transfer => Array.from(transfer.files || []).some(image) ||
    Array.from(transfer.items || []).some(item => item.kind === 'file' && image(item));
  const hasLoRA = transfer => Array.from(transfer.files || []).some(file => /\.safetensors$/i.test(file.name));
  const installed = new WeakSet();

  function gallery(files) {
    const panels = window.agentBridgePanels;
    if (!window.openGalleryFiles) return toast('图库暂不可用，请刷新后重试');
    if (!document.getElementById('tab-gal').classList.contains('active') || panels.current()) {
      if (!panels.openTab('gal')) return toast('无法打开图库');
    }
    window.openGalleryFiles(files);
  }

  function inspect(files) {
    const frame = document.getElementById('panelFrame');
    const target = frame.contentDocument;
    if (target?.documentElement.dataset.bridgePanel !== 'toolflow' ||
        new URL(target.URL).pathname !== frame.dataset.panelUrl) {
      toast('工作流工具台加载中，请稍后再拖入');
      return;
    }
    frame.contentWindow.postMessage({type:'bridge.workflow.images', files}, location.origin);
  }

  async function embeddedWorkflow(file) {
    if (file.size > 8 * 1024 * 1024) throw Error('工作流反查支持 8 MiB 以内的 PNG');
    const data = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = () => reject(Error('图片读取失败'));
      reader.readAsDataURL(file);
    });
    const result = await post('/api/intake/scan', {workflow_only:true, data_b64:data});
    const name = file.name.replace(/\.png$/i, '') + '.json';
    return window.importStudioWorkflow(new File([result.text], name, {type:'application/json'}));
  }

  function choose(file, toolflow) {
    const box = document.createElement('dialog');
    box.className = 'imageTargets';
    box.setAttribute('aria-label', '选择导入方式');
    const title = document.createElement('strong');
    title.textContent = file.name;
    box.append(title);
    function action(label, run) {
      const button = document.createElement('button');
      button.textContent = label;
      button.onclick = async () => {
        box.close();
        try { await run(); } catch (error) { toast(error.message); }
      };
      box.append(button);
    }
    if (toolflow) action('反查并填入工作流', () => inspect([file]));
    for (const [target, label] of [['prompt','导入提示词库'], ['style','导入画风库']]) {
      action(label, () => sendToPanel('intake', 'dropzone', {type:'bridge.material', file, target}));
    }
    if (file.type === 'image/png' || /\.png$/i.test(file.name)) {
      action('导入图片内的工作流', () => embeddedWorkflow(file));
    }
    action('在图库临时查看', () => gallery([file]));
    action('取消', () => {});
    box.onclose = () => box.remove();
    document.body.append(box);
    box.showModal();
  }

  function receive(event, doc) {
    if (event.defaultPrevented || event.target.closest?.('input[type=file]')) return;
    const files = Array.from(event.dataTransfer?.files || []);
    const images = files.filter(image);
    const workflows = files.filter(file => /\.json$/i.test(file.name));
    const lora = hasLoRA(event.dataTransfer);
    if (!lora && !images.length && !workflows.length) return;
    const panels = window.agentBridgePanels;
    if (doc !== document && (!panels.current() || doc.defaultView?.top !== window)) return;
    if (lora) {
      event.preventDefault();
      if (files.length !== 1) return toast('请一次拖入一个 LoRA 文件');
      if (!panels.localAdmin?.()) return toast('请在本机管理员会话中安装 LoRA');
      return sendToPanel('lora_hub', 'installDialog', {type:'bridge.lora.install', file:files[0]});
    }
    const toolflow = panels.current() === 'toolflow';
    if (workflows.length) {
      if (!window.importStudioWorkflow) return;
      event.preventDefault();
      if (files.length !== 1) return toast('请一次拖入一个工作流 JSON');
      return window.importStudioWorkflow(workflows[0]);
    }
    event.preventDefault();
    if (images.length === 1 && panels.localAdmin?.() && panels.list().some(p => p.id === 'intake')) {
      choose(images[0], toolflow);
    } else if (toolflow) inspect(images);
    else gallery(images);
  }

  function installPanel(frame) {
    const doc = frame?.contentDocument;
    if (!doc || new URL(doc.URL).origin !== location.origin) return;
    install(doc);
  }

  function install(doc) {
    if (installed.has(doc)) return;
    installed.add(doc);
    const view = doc.defaultView;
    view.addEventListener('dragover', event => {
      if (event.defaultPrevented || !event.dataTransfer?.types.includes('Files')) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
    });
    view.addEventListener('drop', event => receive(event, doc));
    if (doc === document) return;
    // Some panels embed another same-origin picker. A navigation gets a new Document.
    doc.addEventListener('load', event => {
      if (event.target.tagName === 'IFRAME') installPanel(event.target);
    }, true);
    doc.querySelectorAll('iframe').forEach(installPanel);
  }

  window.StudioImageDrop = {installPanel, hasImage, hasLoRA};
  install(document);
})();
