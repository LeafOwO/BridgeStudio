"""Synthetic AstrBot events and a signed loopback peer; no installation or chat service."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import Mock, patch


TESTS = Path(__file__).resolve().parent
SOURCE = TESTS.parent / "companions" / "astrbot_plugin_studio_inbox"
KEY = secrets.token_bytes(32)
RUN = secrets.token_hex(16)
GROUP = "123456"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
B64 = base64.b64encode(PNG).decode()


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SOURCE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load("inbox_fixture.bridge", "bridge.py")


def plugin_fixture():
    # Verify the entry point against a tiny API double, not an AstrBot integration claim.
    modules = {name: ModuleType(name) for name in ("astrbot", "astrbot.api", "astrbot.api.event",
                                                    "astrbot.api.star", "inbox_fixture")}
    modules["inbox_fixture.bridge"] = bridge
    modules["astrbot.api"].AstrBotConfig = dict
    star = modules["astrbot.api.star"]
    star.Context = object
    star.Star = type("Star", (), {"__init__": lambda self, context: None})
    event = modules["astrbot.api.event"]
    event.AstrMessageEvent = object

    def decorate(rule):
        def add(fn):
            fn.rules = [*getattr(fn, "rules", ()), rule]
            return fn
        return add

    event.filter = NS(EventMessageType=NS(GROUP_MESSAGE="group"), PlatformAdapterType=NS(AIOCQHTTP="qq"),
                      event_message_type=decorate, platform_adapter_type=decorate)
    with patch.dict(sys.modules, modules):
        return load("inbox_fixture.main", "main.py").StudioInbox


def image(file="", url="", path=""):
    return NS(type="Image", file=file, url=url, path=path,
              convert_to_file_path=Mock(side_effect=AssertionError), convert_to_base64=Mock(side_effect=AssertionError))


def plain(text):
    return NS(type="Plain", text=text)


def message(*parts, group=GROUP, sender="20", own="10", number="301", kind="GROUP_MESSAGE", platform="aiocqhttp"):
    return NS(get_platform_name=lambda: platform, get_message_type=lambda: NS(name=kind),
              get_group_id=lambda: group, get_sender_id=lambda: sender, get_self_id=lambda: own,
              message_obj=NS(message_id=number), get_messages=Mock(return_value=list(parts)),
              get_message_str=Mock(side_effect=AssertionError), send=Mock(), stop_event=Mock())


def sign(direction, path, stamp, nonce, raw):
    body = (direction + "\n" + path + "\n" + stamp + "\n" + nonce + "\n").encode() + raw
    return hmac.new(KEY, body, hashlib.sha256).hexdigest()


class Peer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        peer = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        data = json.loads(raw)
        peer.calls.append((self.path, data, self.headers, raw))
        peer.arrived.set()
        peer.release.wait(4)
        try:
            if self.path == "/v1/event":
                self.send_response(409 if peer.mode == "reject" else 200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            mode = peer.mode
            payload = {**data, "run": RUN}
            if mode in ("group", "challenge", "run"):
                payload[mode] = "invalid"
            if mode == "extra":
                payload["other"] = 3
            body = json.dumps(payload, indent=1).encode()
            stamp = str(int(time.time()) + {"expired": -70, "future": 70}.get(mode, 0))
            nonce = peer.reused if mode == "repeat" else secrets.token_hex(16)
            if mode == "nonce":
                nonce = "A" * 32
            mac = sign("request" if mode == "direction" else "response", self.path, stamp, nonce, body)
            if mode == "tamper":
                body += b" "
            self.send_response(302 if mode == "redirect" else 200)
            if mode == "redirect":
                self.send_header("Location", "/unexpected")
            self.send_header("Content-Type", "text/plain" if mode == "mime" else "application/json")
            self.send_header("Content-Length", str(5000 if mode == "size" else len(body)))
            if mode == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Studio-Time", stamp)
            self.send_header("X-Studio-Nonce", nonce)
            if mode != "unsigned":
                self.send_header("X-Studio-Signature", mac)
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # a timed-out or cancelled client has already closed


async def drained(client):
    async def wait():
        while client.pending:
            await asyncio.sleep(0.005)
    await asyncio.wait_for(wait(), 5)


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        peer = self.peer = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        peer.calls, peer.mode, peer.reused = [], "ok", secrets.token_hex(16)
        peer.arrived, peer.release = threading.Event(), threading.Event()
        peer.release.set()
        thread = threading.Thread(target=peer.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(peer.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(peer.shutdown)
        self.addCleanup(peer.release.set)
        self.config = dict(allowed_groups=[GROUP], secret=KEY.hex(), port=peer.server_port)
        self.plugin = plugin_fixture()(object(), self.config)
        self.client = self.plugin.bridge
        self.addAsyncCleanup(self.plugin.terminate)

    async def test_filters_silent_split_and_wire_format(self):
        self.assertCountEqual(self.plugin.on_group.rules, ["group", "qq"])
        third = image("base64://" + B64)
        event = message(plain("红花"), NS(type="At", name="ignored"), image("base64://" + B64),
                        NS(type="Reply", chain=[plain("ignored"), image(PNG)]), plain("\n叶"),
                        image(url="data:image/png;base64," + B64), third, number="7" * 126)
        before = vars(event).copy()
        connect = socket.create_connection
        targets = []

        def local(address, timeout, *args, **kwargs):
            targets.append((address, timeout))
            if address != self.peer.server_address:
                raise AssertionError
            return connect(address, timeout, *args, **kwargs)

        with patch.object(socket, "create_connection", local), patch.object(
                bridge, "_image_packet", wraps=bridge._image_packet) as read:
            self.assertIsNone(await self.plugin.on_group(event))
            await drained(self.client)
            self.assertEqual(read.call_count, 2)
        self.assertEqual(targets, [(self.peer.server_address, t) for t in (1, 6, 6, 6)])
        self.assertEqual(vars(event), before)
        for fn in (event.send, event.stop_event, event.get_message_str):
            fn.assert_not_called()
        self.assertEqual([c[0] for c in self.peer.calls], ["/v1/permit"] + ["/v1/event"] * 3)
        permit = self.peer.calls[0][1]
        self.assertEqual(set(permit), {"group", "challenge"})
        self.assertEqual(permit["group"], GROUP)
        self.assertRegex(permit["challenge"], "^[0-9a-f]{32}$")
        nonces = set()
        for index, (path, data, headers, raw) in enumerate(self.peer.calls):
            stamp, nonce = headers["X-Studio-Time"], headers["X-Studio-Nonce"]
            self.assertRegex(stamp, "^[0-9]+$")
            self.assertLessEqual(abs(time.time() - int(stamp)), 60)
            self.assertRegex(nonce, "^[0-9a-f]{32}$")
            self.assertNotIn(nonce, nonces)
            nonces.add(nonce)
            self.assertEqual(headers["X-Studio-Signature"], sign("request", path, stamp, nonce, raw))
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertNotIn("Transfer-Encoding", headers)
            self.assertEqual(len(raw), int(headers["Content-Length"]))
            if index:
                packet = {"text": "红花\n叶"} if index == 1 else {"image_b64": B64}
                self.assertEqual(data, {"group": GROUP, "run": RUN, "sender": "20", "id": "7" * 126 + f":{index-1}", **packet})
        self.assertEqual(self.client.stats, {"sent": 3})

    async def test_skip_before_admission(self):
        for kw in (dict(sender=10), dict(own=""), dict(sender=""), dict(kind="FRIEND_MESSAGE"),
                   dict(platform="telegram"), dict(group="0" + GROUP), dict(group=""),
                   dict(number=None), dict(number="x" * 127), dict(number="x\n")):
            event = message(image(PNG), **kw)
            await self.plugin.on_group(event)
            event.get_messages.assert_not_called()
        self.assertFalse(self.client.submit(object()))
        self.assertEqual(self.client.pending, 0)
        self.assertEqual(self.peer.calls, [])

    async def test_schema_and_fail_closed(self):
        schema = json.loads((SOURCE / "_conf_schema.json").read_text(encoding="utf-8"))
        self.assertEqual({k: v["default"] for k, v in schema.items()},
                         dict(port=18796, secret="", allowed_groups=[], cache_root=""))
        self.assertTrue(schema["secret"]["secret"])
        self.assertIn("name: astrbot_plugin_studio_inbox", (SOURCE / "metadata.yaml").read_text(encoding="utf-8"))
        for key, bad in [("allowed_groups", [[], "*", ["*"], [GROUP, ""], ["１２３"], ["01"], [GROUP] * 65, GROUP]),
                         ("secret", ["", "g" * 64, "0" * 63, "A" * 64, " " + KEY.hex()]),
                         ("port", [80, 65536, True, "18796"])]:
            for value in bad:
                client = bridge.StudioBridge({**self.config, key: value})
                self.assertFalse(client.submit(message(plain("x"))))
                self.assertEqual(client.stats["invalid_config"], 1)
                await client.close()
        self.assertFalse(self.peer.calls)

    async def test_bad_permits_never_touch_content(self):
        with patch.object(bridge, "_image_packet") as read, patch.object(os, "scandir") as scan:
            for mode in ("group", "challenge", "run", "extra", "expired", "future", "nonce", "direction",
                         "tamper", "unsigned", "redirect", "mime", "size", "chunked"):
                with self.subTest(mode=mode):
                    self.peer.mode = mode
                    event = message(plain("hidden"), image(PNG))
                    self.assertTrue(self.client.submit(event))
                    await drained(self.client)
                    event.get_messages.assert_not_called()
            read.assert_not_called()
            scan.assert_not_called()
        self.assertEqual([c[0] for c in self.peer.calls], ["/v1/permit"] * 14)

    async def test_signed_nonce_reuse_and_non_200_event(self):
        self.peer.mode = "repeat"
        first, second = message(plain("a")), message(plain("b"))
        for event in (first, second):
            self.client.submit(event)
            await drained(self.client)
        first.get_messages.assert_called_once()
        second.get_messages.assert_not_called()
        self.peer.mode = "reject"
        self.client.submit(message(plain("c")))
        await drained(self.client)
        self.assertEqual(self.client.stats, {"sent": 1, "denied": 1, "rejected": 1})

    async def test_two_slots_no_waiting_and_cancel(self):
        self.peer.release.clear()
        events = [message(image(PNG), number=i) for i in range(8)]
        for event in events:
            await self.plugin.on_group(event)
        self.assertEqual(self.client.pending, 2)
        self.assertEqual(self.client.stats["dropped"], 6)
        self.assertTrue(await asyncio.to_thread(self.peer.arrived.wait, 1))
        await asyncio.wait_for(self.plugin.terminate(), 2)
        self.peer.release.set()
        self.assertEqual(self.client.pending, 0)
        self.assertFalse(self.client.submit(message(image(PNG))))
        self.assertLessEqual(len(self.peer.calls), 2)
        for event in events:
            event.get_messages.assert_not_called()
        self.assertFalse(any(t.name.startswith("studio-inbox") for t in threading.enumerate()))

    async def test_permit_timeout_offline_backoff(self):
        self.peer.release.clear()
        event = message(plain("not sent"))
        self.assertTrue(self.client.submit(event))
        await drained(self.client)
        self.peer.release.set()
        self.assertEqual(self.client.stats["offline"], 1)
        self.assertFalse(self.client.submit(event))
        self.assertEqual(self.client.stats["backoff"], 1)
        event.get_messages.assert_not_called()
        self.assertEqual(len(self.peer.calls), 1)
        self.client._retry_at = 0
        self.assertTrue(self.client.submit(event))
        await drained(self.client)
        self.assertEqual(self.client.stats["sent"], 1)

    async def test_unavailable_and_text_limits(self):
        remote = image("placeholder.jpg", "https://invalid.example/synthetic.png")
        with patch.object(bridge, "_open_single") as read:
            self.client.submit(message(plain("文" * 16384), remote, image("data:image/png;base64,!!")))
            await drained(self.client)
            self.client.submit(message(plain("a" * 16384), plain("b"), image(PNG)))
            await drained(self.client)
            read.assert_not_called()
        remote.convert_to_file_path.assert_not_called()
        remote.convert_to_base64.assert_not_called()
        packets = [c[1] for c in self.peer.calls if c[0] == "/v1/event"]
        self.assertEqual(len(packets), 4)
        self.assertEqual(len(packets[0]["text"]), 16384)
        for i in (1, 2):
            self.assertEqual(packets[i], dict(group=GROUP, run=RUN, sender="20", id=f"301:{i}", unavailable=True))
        self.assertEqual(packets[3]["image_b64"], B64)
        self.assertEqual(self.client.stats["unavailable"], 2)
        self.assertEqual(self.client.stats["oversize_text"], 1)

    async def test_cache_read_after_permit_only(self):
        with tempfile.TemporaryDirectory(dir=TESTS, prefix="inbox-") as tmp:
            path = Path(tmp) / "图 1.png"
            path.write_bytes(PNG)
            client = bridge.StudioBridge(dict(self.config, cache_root=tmp))
            self.addAsyncCleanup(client.close)
            self.peer.release.clear()
            event = message(image("hash", path.as_uri(), str(path)), image(path=str(path)))
            with patch.object(bridge, "_open_single", wraps=bridge._open_single) as read, \
                    patch.object(os, "scandir") as scan, patch.object(os, "listdir") as listing:
                client.submit(event)
                self.assertTrue(await asyncio.to_thread(self.peer.arrived.wait, 1))
                event.get_messages.assert_not_called()
                read.assert_not_called()
                self.peer.release.set()
                await drained(client)
                self.assertEqual(read.call_count, 2)
                scan.assert_not_called()
                listing.assert_not_called()
            self.assertEqual([c[1].get("image_b64") for c in self.peer.calls], [None, B64, B64])


class ReceiverTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_receiver_synthetic_input(self):
        receiver = load("receiver_fixture", TESTS.parent / "plugins" / "qqinbox" / "receiver.py")
        packets = []

        def collect(data):
            packets.append(data)
            return {"accepted": True}

        peer = receiver.Receiver(0, KEY.hex(), {GROUP}, RUN, collect)
        peer.start()
        self.addCleanup(peer.stop)
        client = bridge.StudioBridge(dict(allowed_groups=[GROUP, "100"], secret=KEY.hex(), port=peer.port))
        self.addAsyncCleanup(client.close)
        denied = message(image(PNG), group="100")
        self.assertTrue(client.submit(denied))
        await drained(client)
        denied.get_messages.assert_not_called()
        self.assertTrue(client.submit(message(plain("合成"), image(PNG), image("placeholder"))))
        await drained(client)
        self.assertEqual(packets, [dict(group=GROUP, run=RUN, sender="20", id="301:0", text="合成"),
                                   dict(group=GROUP, run=RUN, sender="20", id="301:1", image_b64=B64),
                                   dict(group=GROUP, run=RUN, sender="20", id="301:2", unavailable=True)])
        self.assertEqual(client.stats, {"denied": 1, "sent": 3, "unavailable": 1})
        self.assertEqual(peer.stats()["accepted"], 3)


class ImageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=TESTS, prefix="inbox-img-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "cache"
        self.root.mkdir()
        self.good = self.root / "photo.png"
        self.good.write_bytes(PNG)

    def test_paths_sources_and_no_probe_outside_root(self):
        outside = self.root.parent / "cache2" / "file.png"
        for field in ("file", "url", "path"):
            for value in (str(self.good), self.good.as_uri(), bytearray(PNG), PNG, "base64://" + B64):
                self.assertEqual(bridge._image_packet(image(**{field: value}), self.root), {"image_b64": B64})
        with patch.object(bridge, "_open_single") as read:
            for value in ("http://example.invalid/x", "file://server/share/x", "//server/share",
                          r"\\host\share\x", "relative.png", str(outside), outside.as_uri(), str(self.root),
                          str(self.root / ".." / "cache" / "photo.png"), self.root.as_uri() + "/%2e%2e/x",
                          self.good.as_uri() + "?query", self.good.as_uri() + "#part", str(self.good) + "\0"):
                self.assertIsNone(bridge._image_bytes(image(value), self.root))
            self.assertIsNone(bridge._image_bytes(image(str(self.good)), None))
            read.assert_not_called()

    def test_links_and_non_regular(self):
        self.assertIsNone(bridge._image_bytes(image(str(self.root / "missing")), self.root))
        folder = self.root / "nested"
        folder.mkdir()
        self.assertIsNone(bridge._image_bytes(image(str(folder)), self.root))
        hard = self.root / "hard.png"
        os.link(self.good, hard)
        self.assertIsNone(bridge._image_bytes(image(str(hard)), self.root))
        target = folder / "target.png"
        target.write_bytes(PNG)
        link = self.root / "linked"
        try:
            link.symlink_to(folder, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            # Non-developer Windows may deny symlink creation. Model an NT reparse directory.
            old = Path.lstat
            def lstat(p):
                if p == folder:
                    return NS(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return old(p)
            with patch.object(Path, "lstat", lstat):
                self.assertIsNone(bridge._image_bytes(image(str(target)), self.root))
        else:
            self.assertIsNone(bridge._image_bytes(image(str(link / target.name)), self.root))
            self.assertIsNone(bridge._image_bytes(image(str(link / target.name)), link))
            direct = self.root / "direct.png"
            direct.symlink_to(target)
            self.assertIsNone(bridge._image_bytes(image(str(direct)), self.root))

    def test_raw_and_encoded_limits(self):
        data = PNG.ljust(8 * 1024 * 1024, b"\0")
        self.assertEqual(len(bridge._image_bytes(image(data), None)), len(data))
        self.assertIsNone(bridge._image_bytes(image(data + b"x"), None))
        self.assertIsNone(bridge._image_bytes(image("base64://" + base64.b64encode(data + b"x").decode()), None))
        with self.good.open("r+b") as stream:
            stream.truncate(len(data) + 1)
        self.assertIsNone(bridge._image_bytes(image(str(self.good)), self.root))
        self.assertEqual(bridge._image_packet(image(b"not an image"), None), {"unavailable": True})


if __name__ == "__main__":
    unittest.main()
