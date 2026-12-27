"""Optional local WD14 float32 tagger. Keep at most one model resident."""
import base64
import csv
import io
import json
import math
import threading

from .assistant import data_image
from .workspace import require, ident

_gate = threading.Lock()
_session = None
_expiry = None
_CPU = 'CPUExecutionProvider'
_GPU = {'cuda': 'CUDAExecutionProvider', 'dml': 'DmlExecutionProvider'}


def _expire():
    global _session, _expiry
    with _gate:
        if threading.current_thread() is _expiry:
            _session = _expiry = None


def _runner(ort, path, device):
    """Caller holds _gate. Replace the previous model before allocating another."""
    global _session
    require(device in ('auto', 'cpu', 'cuda', 'dml'), '未知推理设备')
    available = ort.get_available_providers()
    providers = [v for k, v in _GPU.items() if device in ('auto', k) and v in available] + [_CPU]
    stat = path.stat()
    key = (path.resolve(), stat.st_size, stat.st_mtime_ns, tuple(providers))
    if _session and _session[0] == key:
        return _session[1]
    _session = None
    for provider in providers:
        try:
            if provider == _CPU:
                runner = ort.InferenceSession(str(path), providers=[_CPU])
            else:
                opts = ort.SessionOptions()
                if provider == _GPU['dml']:
                    opts.enable_mem_pattern = False
                    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                runner = ort.InferenceSession(str(path), sess_options=opts, providers=[provider, _CPU])
            _session = (key, runner)
            return runner
        except Exception:
            if provider == _CPU:
                raise


def _profile(path):
    options = dict(background=[255, 255, 255], upscale=True, resample='bicubic',
                   channels='BGR', normalize=False, sigmoid='auto')
    if path.exists():
        require(path.is_file() and path.stat().st_size <= 4096, '请检查 profile.json 大小')
        custom = json.loads(path.read_text(encoding='utf-8-sig'))
        require(isinstance(custom, dict) and custom.keys() <= options.keys(), 'profile.json 存在未知选项')
        options.update(custom)
    bg = options['background']
    require(isinstance(bg, list) and len(bg) == 3 and all(type(v) is int and 0 <= v <= 255 for v in bg)
            and all(type(options[k]) is bool for k in ('upscale', 'normalize'))
            and options['resample'] in ('bilinear', 'bicubic', 'lanczos')
            and options['channels'] in ('BGR', 'RGB')
            and (options['sigmoid'] == 'auto' or type(options['sigmoid']) is bool),
            '请检查 profile.json 打标选项')
    return options


def _input_layout(node):
    shape = node.shape
    message = '需要 NHWC 或 NCHW 的单张方形 float32 打标模型'
    require(node.type == 'tensor(float)' and len(shape) == 4 and
            (not isinstance(shape[0], int) or shape[0] == 1), message)
    nchw = shape[1] == 3
    size = shape[2] if nchw else shape[1]
    require(type(size) is int and 32 <= size <= 2048 and
            list(shape[1:]) == ([3, size, size] if nchw else [size, size, 3]), message)
    return size, nchw


def _prepare(image, size, options):
    from PIL import Image, ImageOps
    pic = ImageOps.exif_transpose(image).convert('RGBA')
    alpha = pic.getchannel('A')
    bg = tuple(options['background'])
    canvas = Image.new('RGB', pic.size, bg)
    canvas.paste(pic, mask=alpha)
    method = Image.Resampling[options['resample'].upper()]
    if not options['upscale'] and max(pic.size) <= size:
        tile = Image.new('RGB', (size, size), bg)
        tile.paste(canvas, ((size-pic.width)//2, (size-pic.height)//2))
    else:
        tile = ImageOps.pad(canvas, (size, size), color=bg, method=method)
    return tile, alpha.getextrema()[0] < 250


def _scores(values, sigmoid):
    scores = [float(v) for v in values]
    require(all(map(math.isfinite, scores)), '打标模型返回了无效分数')
    if sigmoid is True or (sigmoid == 'auto' and any(v < 0 or v > 1 for v in scores)):
        return [1 / (1 + math.exp(-v)) if v >= 0 else math.exp(v) / (1 + math.exp(v)) for v in scores]
    return scores


def models(base):
    root = base / 'models'
    root.mkdir(exist_ok=True, parents=True)
    return dict(items=[d.name for d in root.iterdir() if d.is_dir() and d.resolve().parent == root.resolve()
                       and (d/'model.onnx').is_file() and (d/'selected_tags.csv').is_file()][:100])


def inspect(base, p):
    global _expiry
    from PIL import Image
    image = Image.open(io.BytesIO(base64.b64decode(data_image(p['image']).split(',')[1], validate=True)))
    require(image.width*image.height <= 24000000, '图片像素过多')
    if not p.get('model'):
        return dict(width=image.width, height=image.height, metadata={
            k:str(image.info[k])[:48000] for k in ('parameters','prompt','Comment','Description','workflow')
            if image.info.get(k)})
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError:
        require(False, '当前运行环境缺少可选的 numpy 和 onnxruntime')
    root = (base/'models').resolve()
    d = root / ident(p['model'])
    require(d.resolve().parent == root and all((d/name).resolve().parent == d.resolve()
            for name in ('model.onnx','selected_tags.csv','profile.json')))
    require(_gate.acquire(blocking=False), '打标模型正在使用中')
    try:
        options = _profile(d/'profile.json')
        runner = _runner(ort, d/'model.onnx', p.get('device', 'cpu'))
        node = runner.get_inputs()[0]
        size, nchw = _input_layout(node)
        tile, transparent = _prepare(image, size, options)
        arr = np.asarray(tile, dtype=np.float32)
        if options['channels'] == 'BGR':
            arr = arr[:, :, ::-1]
        if options['normalize']:
            arr = arr / 255
        if nchw:
            arr = arr.transpose(2, 0, 1)
        batch = np.ascontiguousarray(arr[None])
        scores = _scores(runner.run(None, {node.name: batch})[0][0], options['sigmoid'])
        with (d/'selected_tags.csv').open(encoding='utf-8-sig') as f:
            rows = [dict(name=r['name'], score=v, character=r['category']=='4', category=int(r['category']))
                    for r,v in zip(csv.DictReader(f), scores, strict=True) if r['category'] in ('0','4')]
        return dict(items=sorted(rows, key=lambda x:-x['score'])[:1600],
                    has_transparency=transparent, provider_used=runner.get_providers()[0])
    finally:
        try:
            if _session:
                if _expiry:
                    _expiry.cancel()
                _expiry = threading.Timer(600, _expire)
                _expiry.daemon = True
                _expiry.start()
        finally:
            _gate.release()
