"""image: upload local files into ComfyUI's input dir (img2img / inpaint / reference).

Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import image as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability
    from agentbridge.comfy import ComfyClient

    add("image.upload", lambda p=None: ComfyClient().upload_image(
        str((p or {}).get("path") or ""),
        subfolder=str((p or {}).get("subfolder") or ""),
        overwrite=not bool((p or {}).get("keep"))),
        title="上传图片", kind="action", scope="local", admin_only=True,
        path_keys=("path",))
