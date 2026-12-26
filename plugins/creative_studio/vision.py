"""Optional WD14 NHWC float32 tagger. Only read models in the private model directory."""
import base64
import csv
import io
import threading

from .assistant import data_image
from .workspace import require, ident

_gate = threading.Lock()


def models(base):
    root = base / 'models'
    root.mkdir(exist_ok=True, parents=True)
    return dict(items=[d.name for d in root.iterdir() if d.is_dir() and d.resolve().parent == root.resolve()
                       and (d/'model.onnx').is_file() and (d/'selected_tags.csv').is_file()][:100])


def inspect(base, p):
    from PIL import Image, ImageOps
    import PIL.PngImagePlugin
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
            for name in ('model.onnx','selected_tags.csv')))
    require(_gate.acquire(blocking=False), '打标模型正在使用中')
    try:
        runner = ort.InferenceSession(str(d/'model.onnx'), providers=['CPUExecutionProvider'])
        node = runner.get_inputs()[0]
        size = node.shape[1]
        require(type(size) is int and 32 <= size <= 2048 and node.shape[2:] == [size,3], '需要 NHWC 打标模型')
        pic = ImageOps.exif_transpose(image).convert('RGBA')
        canvas = Image.new('RGB', pic.size, 'white')
        canvas.paste(pic, mask=pic.getchannel('A'))
        tile = ImageOps.pad(canvas, (size,size), color='white')
        arr = np.ascontiguousarray(np.asarray(tile, dtype=np.float32)[None,:,:,::-1])
        scores = runner.run(None, {node.name:arr})[0][0]
        with (d/'selected_tags.csv').open(encoding='utf-8-sig') as f:
            rows = [dict(name=r['name'], score=float(v), character=r['category']=='4')
                    for r,v in zip(csv.DictReader(f), scores, strict=True) if r['category'] in ('0','4')]
        return dict(items=sorted(rows, key=lambda x:-x['score'])[:1600])
    finally:
        _gate.release()
