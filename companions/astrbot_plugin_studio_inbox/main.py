"""AstrBot 4.30.4 companion for the same-machine Studio Inbox."""
from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .bridge import StudioBridge


class StudioInbox(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.bridge = StudioBridge(config)

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    async def on_group(self, event: AstrMessageEvent):
        self.bridge.submit(event)

    async def terminate(self):
        await self.bridge.close()
