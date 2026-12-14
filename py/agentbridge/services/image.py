"""图片素材：上传到 ComfyUI 的 `input` 目录。

存在的意义只有一个：让 img2img / inpaint / 参考图这类工作流能被命令行走通。
`run` 里 `type=image` 的字段会自动调这里，`image upload` 是手动入口
（先传好、拿到引用名，之后重复提交就不用再传）。

蒙版不用单独走 `/upload/mask`：那个接口是给前端蒙版编辑器用的，强制要求
`original_ref` 指向原图；inpaint 工作流里 `LoadImageMask` 直接读一张图的 alpha
就够了，普通上传即可。
"""

from __future__ import annotations

from pathlib import Path

from ..comfy import ComfyClient
from ..output import CliError, E_BAD_PARAM, E_NOT_FOUND, emit_ok

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def register(sub, root):
    p = sub.add_parser("image", help="图片素材：upload（传到 ComfyUI 的 input 目录）")
    sp = p.add_subparsers(dest="image_action", required=True)

    u = sp.add_parser("upload", help="把本地图片传到 ComfyUI 的 input 目录")
    u.add_argument("path", help="本地图片路径")
    u.add_argument("--subfolder", default="", help="input 下的子目录，默认根目录")
    u.add_argument("--keep", action="store_true", help="不覆盖同名文件（默认覆盖）")
    u.set_defaults(handler=run_upload)


def run_upload(args) -> int:
    fp = Path(args.path)
    if not fp.is_file():
        raise CliError(E_NOT_FOUND, f"图片不存在：{fp}")
    if fp.suffix.lower() not in IMAGE_SUFFIXES:
        raise CliError(
            E_BAD_PARAM,
            f"不像是图片文件：{fp.name}",
            hint="支持 png / jpg / jpeg / webp / bmp / gif / tif。",
        )

    res = ComfyClient().upload_image(fp, subfolder=args.subfolder, overwrite=not args.keep)
    emit_ok(
        res,
        human=f"已上传 → {res['ref']}\n这个字符串可以直接填进 LoadImage.image",
        as_json=not args.human,
    )
    return 0
