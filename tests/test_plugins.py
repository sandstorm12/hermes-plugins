"""Offline smoke tests for both plugins (hermes_sdk.testing.TestHost).

Run with Hermes's own Python, e.g.:

    python -c "import hermes_bootstrap, runpy; runpy.run_path('tests/test_plugins.py', run_name='__main__')"
"""
import importlib.util
import json as _json
import sys
import time
from pathlib import Path

from hermes_sdk.services import HttpResponse, SessionOrigin
from hermes_sdk.testing import FakeServices, FakeSession, TestHost
from hermes_sdk.hooks import gateway, turn, stream, session as session_hooks, tool as tool_hooks
from hermes_sdk.messaging import Admitted, PlatformEvent, LoopStopped
from hermes_sdk.snapshots import TurnInput, TurnEnded, ToolStarted, StreamDelta, SessionClosing

ROOT = Path(__file__).resolve().parent.parent


class FakeHttp:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.calls.append({"method": method, "url": url, "json": json})
        return HttpResponse(200, {}, _json.dumps({"ok": True, "result": {"message_id": 77}}).encode())


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / name / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.plugin


ORIGIN = SessionOrigin(platform="telegram", chat_id="555", chat_type="dm", thread_id="", user_id="9", user_name="u")
ORIGIN_B = SessionOrigin(platform="telegram", chat_id="777", chat_type="dm", thread_id="", user_id="9", user_name="u")
ORIGIN_TOPIC_A = SessionOrigin(platform="telegram", chat_id="900", chat_type="group", thread_id="42", user_id="9", user_name="u")
ORIGIN_TOPIC_B = SessionOrigin(platform="telegram", chat_id="900", chat_type="group", thread_id="43", user_id="9", user_name="u")


def turn_in(session_id):
    return TurnInput(
        session_id=session_id, platform="telegram", user_message="hi",
        conversation_history=[], is_first_turn=False)


def test_reactions():
    plugin = load("telegram-reactions")
    http = FakeHttp()
    fs = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        session=FakeSession("s1", key="k1", origin=ORIGIN),
        http=http,
    )
    with TestHost(plugin, services=fs) as host:
        host.fire_hook(gateway.admitted, Admitted(
            session_key="k1", platform="telegram",
            source_view={"chat_id": "555"}, message_id="1001", text="hello there"))
        host.fire_hook(gateway.platform_event, PlatformEvent(
            platform="telegram", event_type="reaction",
            payload_view={"chat_id": "555", "message_id": "1002", "emojis": ["❤️"]}))
        out = host.fire_hook(turn.before_start, TurnInput(
            session_id="s1", platform="telegram", user_message="hi",
            conversation_history=[], is_first_turn=False))
        print("context:", out)
        assert out and "❤️" in out[0]["context"] and "hello there" in out[0]["context"]
        out2 = host.fire_hook(turn.before_start, TurnInput(
            session_id="s1", platform="telegram", user_message="hi",
            conversation_history=[], is_first_turn=False))
        assert out2 == [None], out2
        res = host.call_tool("react_message", {"emoji": "👍"})
        print("tool:", res)
        assert res["ok"] and res["message_id"] == 1001
        print("http:", [(c["url"].rsplit("/", 1)[-1], c["json"]) for c in http.calls])
        assert http.calls[0]["url"].endswith("/setMessageReaction")
        assert http.calls[0]["json"]["chat_id"] == 555
        assert http.calls[0]["json"]["message_id"] == 1001
        res2 = host.call_tool("react_message", {"emoji": "👍", "back": 5})
        print("tool back=5:", res2)


def test_two_chats():
    plugin = load("telegram-reactions")
    http = FakeHttp()
    fs = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        session=FakeSession("s1", key="k1", origin=ORIGIN),
        http=http,
    )
    with TestHost(plugin, services=fs) as host_a:
        host_a.fire_hook(gateway.admitted, Admitted(
            session_key="k1", platform="telegram",
            source_view={"chat_id": "555"}, message_id="1001", text="hello there"))
        host_a.fire_hook(gateway.platform_event, PlatformEvent(
            platform="telegram", event_type="reaction",
            payload_view={"chat_id": "555", "message_id": "1002", "emojis": ["❤️"]}))
        fs.session = FakeSession("s2", key="k2", origin=ORIGIN_B)
        with TestHost(plugin, services=fs) as host_b:
            host_b.fire_hook(gateway.admitted, Admitted(
                session_key="k2", platform="telegram",
                source_view={"chat_id": "777"}, message_id="2001", text="other secret"))
            host_b.fire_hook(gateway.platform_event, PlatformEvent(
                platform="telegram", event_type="reaction",
                payload_view={"chat_id": "777", "message_id": "2002", "emojis": ["👍"]}))
            out_b = host_b.fire_hook(turn.before_start, turn_in("s2"))
            print("chat B:", out_b)
            assert out_b and "👍" in out_b[0]["context"] and "other secret" in out_b[0]["context"]
            assert "❤️" not in out_b[0]["context"] and "hello there" not in out_b[0]["context"]
            out_a = host_a.fire_hook(turn.before_start, turn_in("s1"))
            print("chat A:", out_a)
            assert out_a and "❤️" in out_a[0]["context"] and "hello there" in out_a[0]["context"]
            assert "👍" not in out_a[0]["context"] and "other secret" not in out_a[0]["context"]
            assert host_a.fire_hook(turn.before_start, turn_in("s1")) == [None]
            assert host_b.fire_hook(turn.before_start, turn_in("s2")) == [None]


def test_reaction_limit():
    plugin = load("telegram-reactions")
    http = FakeHttp()
    fs = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        settings={"max_context_rows": 1},
        session=FakeSession("s1", key="k1", origin=ORIGIN),
        http=http,
    )
    with TestHost(plugin, services=fs) as host:
        host.fire_hook(gateway.admitted, Admitted(
            session_key="k1", platform="telegram",
            source_view={"chat_id": "555"}, message_id="1001", text="hello there"))
        for mid, emoji in (("1002", "❤️"), ("1003", "😂")):
            host.fire_hook(gateway.platform_event, PlatformEvent(
                platform="telegram", event_type="reaction",
                payload_view={"chat_id": "555", "message_id": mid, "emojis": [emoji]}))
        out1 = host.fire_hook(turn.before_start, turn_in("s1"))
        print("limit 1:", out1)
        assert out1 and "❤️" in out1[0]["context"] and "😂" not in out1[0]["context"]
        out2 = host.fire_hook(turn.before_start, turn_in("s1"))
        print("limit 2:", out2)
        assert out2 and "😂" in out2[0]["context"] and "❤️" not in out2[0]["context"]
        assert host.fire_hook(turn.before_start, turn_in("s1")) == [None]


def test_reaction_topics():
    plugin = load("telegram-reactions")
    http = FakeHttp()
    fs = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        session=FakeSession("s1", key="k1", origin=ORIGIN_TOPIC_A),
        http=http,
    )
    with TestHost(plugin, services=fs) as host_a:
        host_a.fire_hook(gateway.admitted, Admitted(
            session_key="k1", platform="telegram",
            source_view={"chat_id": "900", "thread_id": "42"}, message_id="3001", text="in topic 42"))
        host_a.fire_hook(gateway.platform_event, PlatformEvent(
            platform="telegram", event_type="reaction",
            payload_view={"chat_id": "900", "message_id": "3002", "thread_id": None, "emojis": ["❤️"]}))
        fs.session = FakeSession("s2", key="k2", origin=ORIGIN_TOPIC_B)
        with TestHost(plugin, services=fs) as host_b:
            host_b.fire_hook(gateway.admitted, Admitted(
                session_key="k2", platform="telegram",
                source_view={"chat_id": "900", "thread_id": "43"}, message_id="3101", text="in topic 43"))
            host_b.fire_hook(gateway.platform_event, PlatformEvent(
                platform="telegram", event_type="reaction",
                payload_view={"chat_id": "900", "message_id": "3102", "thread_id": None, "emojis": ["👍"]}))
            out_b = host_b.fire_hook(turn.before_start, turn_in("s2"))
            print("topic B:", out_b)
            assert out_b and "👍" in out_b[0]["context"] and "in topic 43" in out_b[0]["context"]
            assert "❤️" not in out_b[0]["context"] and "in topic 42" not in out_b[0]["context"]
            out_a = host_a.fire_hook(turn.before_start, turn_in("s1"))
            print("topic A:", out_a)
            assert out_a and "❤️" in out_a[0]["context"] and "in topic 42" in out_a[0]["context"]
            assert "👍" not in out_a[0]["context"] and "in topic 43" not in out_a[0]["context"]


def test_bubble():
    plugin = load("live-status-bubble")
    http = FakeHttp()
    fs = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        session=FakeSession("s1", key="k1", origin=ORIGIN),
        http=http,
    )
    with TestHost(plugin, services=fs) as host:
        host.fire_hook(turn.before_start, TurnInput(
            session_id="s1", platform="telegram", user_message="hi",
            conversation_history=[], is_first_turn=False))
        assert any(c["url"].endswith("/sendMessage") for c in http.calls), http.calls
        host.fire_hook(tool_hooks.started, ToolStarted(tool_name="terminal", args={}, session_id="s1"))
        time.sleep(0.2)
        host.fire_hook(stream.delta, StreamDelta(session_id="s1", turn_id="t1", iteration=0, kind="text", delta="Hi"))
        time.sleep(1.3)
        names = [c["url"].rsplit("/", 1)[-1] for c in http.calls]
        print("calls:", names)
        assert "deleteMessage" in names
        assert "editMessageText" in names
        host.fire_hook(turn.end, TurnEnded(session_id="s1"))
        host.fire_hook(turn.interrupted, LoopStopped(session_key="k1", platform="telegram", reason="stop", invalidation_reason=""))
        host.fire_hook(session_hooks.close, SessionClosing(session_id="s1", platform="telegram", reason="closed"))
    # interrupt path
    http2 = FakeHttp()
    fs2 = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        session=FakeSession("s2", key="k2", origin=ORIGIN),
        http=http2,
    )
    with TestHost(plugin, services=fs2) as host:
        host.fire_hook(turn.before_start, TurnInput(
            session_id="s2", platform="telegram", user_message="hi",
            conversation_history=[], is_first_turn=False))
        host.fire_hook(turn.interrupted, LoopStopped(session_key="k2", platform="telegram", reason="stop", invalidation_reason=""))
        time.sleep(1.3)
        names = [c["url"].rsplit("/", 1)[-1] for c in http2.calls]
        print("interrupt calls:", names)
        assert "deleteMessage" in names


test_reactions()
test_two_chats()
test_reaction_limit()
test_reaction_topics()
test_bubble()
print("ALL OK")
