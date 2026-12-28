"""Offline smoke tests for both plugins (hermes_sdk.testing.TestHost).

Run with Hermes's own Python, e.g.:

    python -c "import hermes_bootstrap, runpy; runpy.run_path('tests/test_plugins.py', run_name='__main__')"
"""
import importlib.util
import json as _json
import sqlite3
import subprocess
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


def load_pkg(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), ROOT / name / "__init__.py",
        submodule_search_locations=[str(ROOT / name)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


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
            payload_view={"chat_id": "900", "message_id": "3001", "thread_id": None, "emojis": ["❤️"]}))
        fs.session = FakeSession("s2", key="k2", origin=ORIGIN_TOPIC_B)
        with TestHost(plugin, services=fs) as host_b:
            host_b.fire_hook(gateway.admitted, Admitted(
                session_key="k2", platform="telegram",
                source_view={"chat_id": "900", "thread_id": "43"}, message_id="3101", text="in topic 43"))
            host_b.fire_hook(gateway.platform_event, PlatformEvent(
                platform="telegram", event_type="reaction",
                payload_view={"chat_id": "900", "message_id": "3101", "thread_id": None, "emojis": ["👍"]}))
            out_b = host_b.fire_hook(turn.before_start, turn_in("s2"))
            print("topic B:", out_b)
            assert out_b and "👍" in out_b[0]["context"] and "in topic 43" in out_b[0]["context"]
            assert "❤️" not in out_b[0]["context"] and "in topic 42" not in out_b[0]["context"]
            out_a = host_a.fire_hook(turn.before_start, turn_in("s1"))
            print("topic A:", out_a)
            assert out_a and "❤️" in out_a[0]["context"] and "in topic 42" in out_a[0]["context"]
            assert "👍" not in out_a[0]["context"] and "in topic 43" not in out_a[0]["context"]


def test_reaction_forum_unknown_target():
    """A reaction on a message that was not admitted is skipped in a forum chat;
    an admitted target is attributed only to its own topic."""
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
            payload_view={"chat_id": "900", "message_id": "3001", "thread_id": None, "emojis": ["❤️"]}))
        fs.session = FakeSession("s2", key="k2", origin=ORIGIN_TOPIC_B)
        with TestHost(plugin, services=fs) as host_b:
            host_b.fire_hook(gateway.admitted, Admitted(
                session_key="k2", platform="telegram",
                source_view={"chat_id": "900", "thread_id": "43"}, message_id="3101", text="in topic 43"))
            # 3001 belongs to topic 42 but sits before 3101: an interleaved reply
            # must not pull this reaction into topic 43. It stays in topic 42.
            # 3500 was never admitted: the event is uncertain and skipped.
            host_b.fire_hook(gateway.platform_event, PlatformEvent(
                platform="telegram", event_type="reaction",
                payload_view={"chat_id": "900", "message_id": "3500", "thread_id": None, "emojis": ["🔥"]}))
            out_b = host_b.fire_hook(turn.before_start, turn_in("s2"))
            print("forum unknown target B:", out_b)
            assert out_b == [None], out_b
            out_a = host_a.fire_hook(turn.before_start, turn_in("s1"))
            print("forum unknown target A:", out_a)
            assert out_a and "❤️" in out_a[0]["context"] and "in topic 42" in out_a[0]["context"]
            assert "🔥" not in out_a[0]["context"]


def test_reaction_expiry():
    """Expired excerpts are never quoted and expired reactions are never shown;
    expiry is enforced on reads and reaches chats with no new activity."""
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
            source_view={"chat_id": "555"}, message_id="1001", text="old excerpt"))
        for emoji in ("❤️", "😂"):
            host.fire_hook(gateway.platform_event, PlatformEvent(
                platform="telegram", event_type="reaction",
                payload_view={"chat_id": "555", "message_id": "1001", "emojis": [emoji]}))
        db = fs.data_dir / "reactions.sqlite3"
        con = sqlite3.connect(str(db))
        con.execute("update admitted set ts=? where message_id=1001", (time.time() - 8 * 24 * 3600,))
        con.commit()
        con.close()
        out = host.fire_hook(turn.before_start, turn_in("s1"))
        print("expired excerpt:", out)
        assert out and "❤️" in out[0]["context"] and "😂" in out[0]["context"]
        assert "old excerpt" not in out[0]["context"]
        # a fresh unseen reaction aged past 14 days before its turn is not shown
        host.fire_hook(gateway.platform_event, PlatformEvent(
            platform="telegram", event_type="reaction",
            payload_view={"chat_id": "555", "message_id": "1001", "emojis": ["😮"]}))
        con = sqlite3.connect(str(db))
        con.execute("update reactions set ts=? where emojis='😮'", (time.time() - 15 * 24 * 3600,))
        con.commit()
        con.close()
        assert host.fire_hook(turn.before_start, turn_in("s1")) == [None]
    # an idle chat's expired rows are swept when the plugin touches another chat
    fs2 = FakeServices(
        secrets={"TELEGRAM_BOT_TOKEN": "123:abc"},
        session=FakeSession("s1", key="k1", origin=ORIGIN),
        http=http,
    )
    with TestHost(plugin, services=fs2) as host_a:
        host_a.fire_hook(gateway.admitted, Admitted(
            session_key="k1", platform="telegram",
            source_view={"chat_id": "555"}, message_id="1005", text="idle secret"))
        host_a.fire_hook(gateway.platform_event, PlatformEvent(
            platform="telegram", event_type="reaction",
            payload_view={"chat_id": "555", "message_id": "1005", "emojis": ["👍"]}))
        db2 = fs2.data_dir / "reactions.sqlite3"
        con = sqlite3.connect(str(db2))
        con.execute("update admitted set ts=?", (time.time() - 8 * 24 * 3600,))
        con.execute("update reactions set ts=?", (time.time() - 15 * 24 * 3600,))
        con.commit()
        con.close()
        fs2.session = FakeSession("s2", key="k2", origin=ORIGIN_B)
        with TestHost(plugin, services=fs2) as host_b:
            host_b.fire_hook(gateway.admitted, Admitted(
                session_key="k2", platform="telegram",
                source_view={"chat_id": "777"}, message_id="2001", text="new chat"))
            con = sqlite3.connect(str(db2))
            texts = con.execute("select text from admitted where chat_id='555'").fetchall()
            rxns = con.execute("select count(*) from reactions where chat_id='555'").fetchone()[0]
            con.close()
            print("idle chat after other-chat hook:", texts, rxns)
            assert texts == [(None,)], texts
            assert rxns == 0, rxns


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


class _FakeSessions:
    def __init__(self, items):
        self.items = list(items)

    def list(self, **kw):
        return tuple(self.items)[: int(kw.get("limit", 20))]


def test_research_kit():
    plugin = load("research-paper-kit")
    names = {e.name for e in plugin.extensions}
    print("research-kit skills:", sorted(names))
    assert names == {"paper-submission-review", "overleaf-venue-conversion",
                     "paper-revision-planning", "related-work", "ablation-planner"}


def test_journal():
    import datetime as _dt
    from hermes_sdk.services import SessionInfo
    plugin = load("hermes-journal")
    now = _dt.datetime.now().timestamp()
    s1 = SessionInfo("s1", "cli", "Build plugins for hermes market", "m", now - 3600, now - 1800, 12, 3)
    s2 = SessionInfo("s2", "cron", None, "m", now - 3000, now - 2900, 4, 1, preview="PR 176779 watcher")
    s3 = SessionInfo("old", "cli", "three days ago", "m", now - 3 * 86400, now - 3 * 86400, 9, 0)
    fs = FakeServices(sessions=_FakeSessions([s1, s2, s3]))
    with TestHost(plugin, services=fs) as host:
        res = host.call_tool("journal_recap", {})
        print("journal:", {k: res.get(k) for k in ("date", "sessions", "path")})
        assert res["sessions"] == 2
        assert "Build plugins for hermes market" in res["markdown"]
        assert "PR 176779 watcher" in res["markdown"]
        assert "three days ago" not in res["markdown"]
        assert Path(res["path"]).is_file()
        res2 = host.call_tool("journal_recap", {"write": False})
        assert "markdown" in res2 and "path" not in res2
        bad = host.call_tool("journal_recap", {"date": "nope"})
        print("bad date:", bad)


class _TerminalTool:
    """ToolsService double: runs the terminal command in bash like the local backend."""

    def __init__(self):
        self.calls = []

    def call(self, name, args):
        self.calls.append((name, dict(args)))
        if name != "terminal":
            return {"error": f"Tool {name!r} is not available to this call"}
        command = str(args.get("command") or "")
        if "rm -rf /" in command:
            return {"output": "", "exit_code": -1, "status": "blocked",
                    "error": "BLOCKED (hardline): recursive delete of root filesystem."}
        res = subprocess.run(["/bin/bash", "-c", command], capture_output=True,
                             text=True, timeout=60)
        return {"output": res.stdout + res.stderr, "exit_code": res.returncode}


def test_kiln():
    mod = load_pkg("kiln")
    if mod.core.check_systemd():
        print("kiln: skipped (no systemd --user session)")
        return
    mod.MIN_EVERY = 1
    terminal = _TerminalTool()
    fs = FakeServices(session=FakeSession("s1", key="k1", origin=ORIGIN), tools=terminal)
    with TestHost(mod.plugin, services=fs) as host:
        res = host.call_tool("kiln_start", {
            "command": "for i in 1 2 3 4; do echo step $i; sleep 1; done",
            "name": "run1", "workdir": "/tmp", "every": 1})
        print("kiln start:", res["unit"], res["state"])
        assert res["state"] == "running"
        assert terminal.calls and terminal.calls[0][0] == "terminal", terminal.calls
        assert "for i in 1 2 3 4" in terminal.calls[0][1]["command"]
        logp = Path(res["log"])
        assert logp.is_file() and logp.name == f"{res['unit']}.log", res["log"]
        assert logp.parent == Path(fs.data_dir) / "logs", res["log"]
        time.sleep(1.2)
        posts = list(fs.session.posts.values())
        print("kiln posts:", posts)
        assert any("⏳" in p and "run1" in p for p in posts), posts
        for _ in range(40):
            st = host.call_tool("kiln_status", {"name": "run1"})
            if st["state"] == "done":
                break
            time.sleep(0.2)
        print("kiln status:", st["state"], st["exit_code"])
        assert st["state"] == "done" and st["exit_code"] == 0, st
        time.sleep(1.2)
        posts = list(fs.session.posts.values())
        assert any(p.startswith("✓ run1") for p in posts), posts
        lg = host.call_tool("kiln_log", {"name": "run1"})
        assert "step 4" in lg["text"]
        host.call_tool("kiln_start", {"command": "sleep 30", "name": "run2",
                                      "workdir": "/tmp", "every": 1})
        host.call_tool("kiln_stop", {"name": "run2"})
        time.sleep(1.2)
        st2 = host.call_tool("kiln_status", {"name": "run2"})
        print("kiln stopped:", st2["state"], st2["stopped"])
        assert st2["state"] == "done" and st2["stopped"]
        assert host.call_tool("kiln_list", {})["jobs"] == []
        # The command text reaches bash unchanged (nothing appended) and the exit
        # code comes from systemd's ExecMainStatus.
        res3 = host.call_tool("kiln_start", {
            "command": "printf '%s\\n' \"a b 'c' %h\"; echo 'literal %n'; exit 3",
            "name": "run3", "workdir": "/tmp", "every": 1})
        assert res3["state"] == "running", res3
        for _ in range(40):
            st3 = host.call_tool("kiln_status", {"name": "run3"})
            if st3["state"] == "done":
                break
            time.sleep(0.2)
        print("kiln literal:", st3["state"], st3["exit_code"])
        assert st3["state"] == "done" and st3["exit_code"] == 3, st3
        text3 = host.call_tool("kiln_log", {"name": "run3"})["text"]
        assert "a b 'c' %h" in text3 and "literal %n" in text3, text3
        # A launch the terminal tool refuses (status blocked) is not started.
        bad = host.call_tool("kiln_start", {"command": "rm -rf /", "name": "bad",
                                            "workdir": "/tmp"})
        print("kiln blocked:", getattr(bad, "message", bad)[:80])
        assert "BLOCKED" in getattr(bad, "message", ""), bad
        names = [j["name"] for j in host.call_tool("kiln_list", {"include_done": True})["jobs"]]
        assert "bad" not in names, names
        assert any(c[0] == "terminal" for c in terminal.calls)
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="kiln-test-")) / "progress.log"
    tmp.write_text("one\n 10%|#  | 1/10\r 50%|## | 5/10 [00:05]\r", encoding="utf-8")
    print("kiln last_line:", mod.core.last_line(str(tmp)))
    assert "5/10" in mod.core.last_line(str(tmp))


test_reactions()
test_two_chats()
test_reaction_limit()
test_reaction_topics()
test_reaction_forum_unknown_target()
test_reaction_expiry()
test_bubble()
test_research_kit()
test_journal()
test_kiln()
print("ALL OK")
