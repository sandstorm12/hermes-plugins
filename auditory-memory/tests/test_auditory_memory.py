"""Offline tests for the auditory-memory plugin (hermes_sdk.testing.TestHost).

Run with Hermes's interpreter that has hermes_sdk and the plugin dependencies (PyAV is needed
to read the test WAV files):
    python -m pytest tests/test_auditory_memory.py -q
"""
import asyncio
import importlib.util
import json
import math
import struct
import sys
import wave
from pathlib import Path

from hermes_sdk import testing as T
from hermes_sdk.hooks import turn as turn_hook
from hermes_sdk.services import Completion
from hermes_sdk.snapshots import TurnInput

PLUGIN_DIR = Path(__file__).resolve().parents[1]
_MOD = None


def _load():
    global _MOD
    if _MOD is None:
        spec = importlib.util.spec_from_file_location(
            "auditory_memory_under_test", PLUGIN_DIR / "__init__.py",
            submodule_search_locations=[str(PLUGIN_DIR)])
        module = importlib.util.module_from_spec(spec)
        sys.modules["auditory_memory_under_test"] = module
        spec.loader.exec_module(module)
        _MOD = module
    return _MOD


def _wav(path: Path, seconds: float = 0.5, rate: int = 16000, freq: float = 440.0) -> str:
    frames = [int(8000 * math.sin(2 * math.pi * freq * i / rate)) for i in range(int(rate * seconds))]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<" + "h" * len(frames), *frames))
    return str(path)


def _responder(**kwargs):
    data = {
        "caption": "A short voice note about the deadline.",
        "kind": "voice_note",
        "tags": ["deadline", "work"],
    }
    return Completion(text=json.dumps(data), model="fake", data=data)


def _host(settings=None, policy=None, structured=None):
    services = T.FakeServices(
        llm=T.FakeLlm(structured=structured or _responder), settings=settings or {}, policy=policy)
    return T.TestHost(_load().plugin, services=services)


def _turn(host, text="hi"):
    return host.fire_hook(turn_hook.before_start, TurnInput(
        session_id="s1", platform="cli", user_message=text,
        conversation_history=[], is_first_turn=False))


def test_remember_search_and_entities(tmp_path):
    rec_file = _wav(tmp_path / "note.wav")

    async def scenario():
        async with _host({"tag_max_per_min": 600}) as host:
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "place": "kitchen", "people": ["Maya"], "note": "first",
                "caption": "Maya talking about lunch.", "tags": ["lunch"], "kind": "voice_note",
                "recorded_at": "2026-12-26 18:00"})
            assert rec["duplicate"] is False
            assert rec["place"] == "kitchen"
            assert rec["people"] == ["Maya"]
            assert rec["kind"] == "voice_note"
            assert rec["state"] == "pending"           # no whisper model yet
            assert rec["duration"] > 0.3
            assert Path(rec["path"]).is_file()
            assert "lunch" in rec["tags"] and rec["caption"] == "Maya talking about lunch."

            again = host.call_tool("audio_remember", {"path": rec_file})
            assert again["duplicate"] is True and again["id"] == rec["id"]

            hit = host.call_tool("audio_search", {"query": "lunch"})
            assert hit["count"] == 1 and hit["hits"][0]["id"] == rec["id"]
            assert host.call_tool("audio_search", {"person": "Maya"})["count"] == 1
            assert host.call_tool("audio_search", {"place": "kitchen"})["count"] == 1
            assert host.call_tool("audio_search", {"kind": "voice_note"})["count"] == 1
            assert host.call_tool("audio_search", {"tag": "lunch"})["count"] == 1
            assert host.call_tool("audio_search", {"person": "nobody"})["count"] == 0

            shown = host.call_tool("audio_show", {"recording_id": rec["id"]})
            assert shown["state"] == "pending" and shown["segments"] == []

            tagged = host.call_tool("audio_tag", {
                "recording_id": rec["id"], "kind": "conversation", "tags_add": ["manual"],
                "caption": "Corrected caption."})
            assert tagged["record"]["kind"] == "conversation"
            assert "manual" in tagged["record"]["tags"]
            assert tagged["record"]["caption"] == "Corrected caption."

            people = host.call_tool("audio_person", {"action": "list"})
            assert people["count"] == 1 and people["people"][0]["name"] == "Maya"
            place = host.call_tool("audio_place", {"action": "add", "name": "Home"})
            assert place["name"] == "Home"
            child = host.call_tool("audio_place", {"action": "add", "name": "desk", "parent": "Home"})
            assert child["parent"] == "Home"

    asyncio.run(scenario())


def test_transcript_skips_transcription_and_feeds_search(tmp_path):
    rec_file = _wav(tmp_path / "voice.wav")

    async def scenario():
        async with _host() as host:
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "transcript": "Remember the meeting at four with Morteza."})
            assert rec["state"] == "diarize"          # whisper stage skipped
            assert rec["has_speech"] is True
            assert rec["segments"][0]["text"].startswith("Remember the meeting")
            hit = host.call_tool("audio_search", {"query": "Morteza meeting"})
            assert hit["count"] == 1 and hit["hits"][0]["id"] == rec["id"]

            # with no turn context and no speaker models the pipeline must not run
            mod = _load()
            services = host.services.to_services()
            assert await mod.tagging.run_one(services) is None

    asyncio.run(scenario())


def test_pipeline_gates_on_models_and_turn_context(tmp_path):
    rec_file = _wav(tmp_path / "voice.wav")

    async def scenario():
        # speaker recognition off: the diarize stage lets the record through to tagging
        async with _host({"speaker_recognition": False, "sound_tags": False}) as host:
            mod = _load()
            services = host.services.to_services()
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "transcript": "Call me back when you can."})
            assert rec["state"] == "diarize"
            # before any turn there is no profile secret scope: the tag stage must wait
            assert await mod.tagging.run_one(services) == "diarize"
            assert await mod.tagging.run_one(services) is None
            assert host.call_tool("audio_show", {"recording_id": rec["id"]})["state"] == "tag"

            _turn(host)
            assert await mod.tagging.run_one(services) == "tag"
            shown = host.call_tool("audio_show", {"recording_id": rec["id"]})
            assert shown["state"] == "done", shown
            assert shown["caption"] == "A short voice note about the deadline."
            assert shown["kind"] == "voice_note"
            assert shown["tags"] == ["deadline", "work"]
            hit = host.call_tool("audio_search", {"query": "deadline"})
            assert hit["count"] == 1

    asyncio.run(scenario())


def test_sound_events_and_last_heard(tmp_path):
    rec_file = _wav(tmp_path / "kitchen.wav")

    async def scenario():
        async with _host({"speaker_recognition": False}) as host:
            mod = _load()
            services = host.services.to_services()
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "transcript": "Did you hear the bell?", "place": "kitchen"})
            # pretend the local sound tagger is installed and hears music + a bell
            class FakeArray(list):
                pass
            orig = (mod.sounds.models_ready, mod.sounds.tag_samples, mod.library.decode_16k)
            mod.sounds.models_ready = lambda models_dir: True
            mod.sounds.tag_samples = lambda models_dir, samples, min_prob=0.3, top_k=6: [
                {"label": "Music", "prob": 0.91}, {"label": "Bell", "prob": 0.62}]
            mod.library.decode_16k = lambda path: FakeArray()
            try:
                await mod.tagging.run_one(services)     # diarize stage passes through
                _turn(host)
                assert await mod.tagging.run_one(services) == "tag"
            finally:
                mod.sounds.models_ready, mod.sounds.tag_samples, mod.library.decode_16k = orig
            shown = host.call_tool("audio_show", {"recording_id": rec["id"]})
            assert shown["state"] == "done"
            assert [s["value"] for s in shown["sounds"]] == ["music", "bell"]
            heard = host.call_tool("audio_last_heard", {"sound": "bell"})
            assert heard["count"] == 1 and heard["hits"][0]["id"] == rec["id"]
            assert heard["hits"][0]["place"] == "kitchen"
            assert host.call_tool("audio_search", {"sound": "music"})["count"] == 1
            assert host.call_tool("audio_last_heard", {}) is not None       # ToolError
            assert "pass a sound" in getattr(host.call_tool("audio_last_heard", {}), "message", "")

    asyncio.run(scenario())


def test_failed_stage_is_recorded_then_retag(tmp_path):
    rec_file = _wav(tmp_path / "fail.wav")
    state = {"fail": True}

    def responder(**kwargs):
        if state["fail"]:
            raise RuntimeError("model route down")
        return _responder(**kwargs)

    async def scenario():
        async with _host({"speaker_recognition": False, "sound_tags": False}, structured=responder) as host:
            mod = _load()
            services = host.services.to_services()
            rec = host.call_tool("audio_remember", {"path": rec_file, "transcript": "hello there"})
            await mod.tagging.run_one(services)   # diarize → tag
            _turn(host)
            for _ in range(3):
                assert await mod.tagging.run_one(services) == "tag"
            shown = host.call_tool("audio_show", {"recording_id": rec["id"]})
            assert shown["state"] == "failed" and "model route down" in shown["error"]
            assert mod.tagging.reset_failed(services) == 1
            assert host.call_tool("audio_show", {"recording_id": rec["id"]})["state"] == "tag"
            state["fail"] = False
            assert await mod.tagging.run_one(services) == "tag"
            assert host.call_tool("audio_show", {"recording_id": rec["id"]})["state"] == "done"

    asyncio.run(scenario())


def test_naming_a_voice_removes_the_old_person_link(tmp_path):
    rec_file = _wav(tmp_path / "voices.wav")

    async def scenario():
        async with _host() as host:
            mod = _load()
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "caption": "Two people talking.", "transcript": "hi there"})
            services = host.services.to_services()
            conn = mod.runtime.db(services)
            with conn:
                conn.execute(
                    "INSERT INTO speakers(recording_id, speaker_index, embedding, dim, duration, first_start,"
                    " score, person_id, model) VALUES (?, 0, NULL, 0, 3.0, 0.0, NULL, NULL, 'test')",
                    (rec["id"],))
                conn.execute(
                    "INSERT INTO speakers(recording_id, speaker_index, embedding, dim, duration, first_start,"
                    " score, person_id, model) VALUES (?, 1, NULL, 0, 2.0, 4.0, NULL, NULL, 'test')",
                    (rec["id"],))
            conn.close()

            first = host.call_tool("audio_name_voice", {"recording_id": rec["id"], "name": "Alice"})
            assert first["person"] == "Alice"
            assert host.call_tool("audio_search", {"person": "Alice"})["count"] == 1
            second = host.call_tool("audio_name_voice", {
                "recording_id": rec["id"], "name": "Bob", "speaker_id": first["speaker_id"]})
            assert second["person"] == "Bob"
            assert host.call_tool("audio_search", {"person": "Alice"})["count"] == 0
            assert host.call_tool("audio_search", {"person": "Bob"})["count"] == 1

    asyncio.run(scenario())


def test_person_add_without_voice_sample_and_get(tmp_path):
    rec_file = _wav(tmp_path / "x.wav")

    async def scenario():
        async with _host() as host:
            person = host.call_tool("audio_person", {"action": "add", "name": "Morteza", "description": "lab"})
            assert person["person_id"] and person["name"] == "Morteza"
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "people": ["Morteza"], "caption": "Morteza on the phone."})
            got = host.call_tool("audio_person", {"action": "get", "name": "Morteza"})
            assert got["recordings"] == 1 and got["recent_recordings"][0]["id"] == rec["id"]
            # a voice sample needs the speaker models: clear error, no crash
            missing = host.call_tool("audio_person", {
                "action": "add", "name": "Someone", "voice_sample": _wav(tmp_path / "s.wav")})
            assert "speaker models are missing" in getattr(missing, "message", ""), missing

    asyncio.run(scenario())


def test_scanner_retries_transient_failures_only(tmp_path):
    scan_dir = tmp_path / "scan"
    scan_dir.mkdir()
    _wav(scan_dir / "a.wav")
    (scan_dir / "b.wav").write_text("not audio")

    async def scenario():
        async with _host({"scan_dirs": []}) as host:
            mod = _load()
            services = host.services.to_services()
            host.services.settings.set("scan_dirs", [str(scan_dir)])
            original = mod.core.remember_recording
            state = {"n": 0}

            def flaky(*args, **kwargs):
                state["n"] += 1
                if Path(args[1]).name == "a.wav" and state["n"] == 1:
                    raise RuntimeError("database is locked")  # transient
                return original(*args, **kwargs)

            mod.core.remember_recording = flaky
            try:
                assert mod.scanner.scan_once(services) == 0
                assert mod.scanner.scan_once(services) == 1
            finally:
                mod.core.remember_recording = original
            assert mod.scanner.scan_once(services) == 0
            assert host.call_tool("audio_search", {})["count"] == 1

    asyncio.run(scenario())


def test_remember_refuses_a_path_the_read_policy_denies(tmp_path):
    rec_file = _wav(tmp_path / "secret.wav")
    denied = str(Path(rec_file).resolve())

    async def scenario():
        async with _host(policy=T.FakePolicy(denied_reads={denied})) as host:
            out = host.call_tool("audio_remember", {"path": rec_file})
            assert "Read denied" in getattr(out, "message", ""), out
            assert host.call_tool("audio_search", {})["count"] == 0

    asyncio.run(scenario())


def test_scanner_stays_inside_the_scan_root(tmp_path):
    scan_dir = tmp_path / "scan"
    outside_dir = tmp_path / "outside"
    scan_dir.mkdir()
    outside_dir.mkdir()
    outside = _wav(outside_dir / "secret.wav")
    try:
        (scan_dir / "escape.wav").symlink_to(outside)
    except OSError:
        return  # no symlink support here
    inside = _wav(scan_dir / "inside.wav")

    async def scenario():
        async with _host({"scan_dirs": []}) as host:
            mod = _load()
            services = host.services.to_services()
            host.services.settings.set("scan_dirs", [str(scan_dir)])
            assert mod.scanner.scan_once(services) == 1
            conn = mod.runtime.db(services)
            try:
                scanned = [r["path"] for r in conn.execute("SELECT path FROM scanned")]
            finally:
                conn.close()
            assert str(Path(inside).resolve()) in scanned
            assert str(Path(outside).resolve()) not in scanned
            assert host.call_tool("audio_search", {})["count"] == 1

    asyncio.run(scenario())


def test_missing_files_are_tool_errors(tmp_path):
    async def scenario():
        async with _host() as host:
            missing = host.call_tool("audio_remember", {"path": str(tmp_path / "nope.wav")})
            assert getattr(missing, "message", "") == "no such audio file: " + str(tmp_path / "nope.wav")
            bad_file = tmp_path / "x.wav"
            bad_file.write_text("not audio")
            bad = host.call_tool("audio_remember", {"path": str(bad_file)})
            assert "not an audio file" in getattr(bad, "message", "")
            noshow = host.call_tool("audio_show", {"recording_id": 999})
            assert "no recording with id 999" in getattr(noshow, "message", "")

    asyncio.run(scenario())


def test_recall_line_names_a_known_person_only_when_asked(tmp_path):
    rec_file = _wav(tmp_path / "maya.wav")
    turn_input = lambda text: TurnInput(  # noqa: E731
        session_id="s1", platform="cli", user_message=text, conversation_history=[], is_first_turn=False)

    async def scenario():
        async with _host() as host:
            host.call_tool("audio_remember", {
                "path": rec_file, "people": ["Maya"], "caption": "Maya at the desk.", "tags": ["desk"]})
            out = host.fire_hook(turn_hook.before_start, turn_input("has Maya called back?"))
            blob = json.dumps(out or [])
            assert "Maya" in blob and "recalled data" in blob, blob
            out2 = host.fire_hook(turn_hook.before_start, turn_input("what is the weather today?"))
            assert "recalled data" not in json.dumps(out2 or [])

    asyncio.run(scenario())


def test_summary_timeline_and_semantic_merge(tmp_path):
    rec_file = _wav(tmp_path / "kettle.wav")

    async def scenario():
        async with _host() as host:
            rec = host.call_tool("audio_remember", {
                "path": rec_file, "people": ["Maya"], "caption": "Maya telling a story about tea.",
                "kind": "voice_note", "tags": ["tea"], "transcript": "I made tea and told a story."})
            s = host.call_tool("audio_summary", {})
            assert s["recordings"] == 1
            assert s["people"][0]["name"] == "Maya"
            assert any(t["value"] == "tea" for t in s["tags"])
            assert any(k["kind"] == "voice_note" for k in s["kinds"])
            assert s["total_seconds"] > 0
            tl = host.call_tool("audio_timeline", {})
            assert tl["total"] == 1 and tl["days"][0]["count"] == 1
            assert tl["days"][0]["recordings"][0]["id"] == rec["id"]
            assert "Maya" in tl["days"][0]["people"]

            # semantic merge: a query with no word match still finds the recording
            mod = _load()
            original = mod.core.embeddings_mod.semantic_ids
            mod.core.embeddings_mod.semantic_ids = lambda services, query, limit=20: [rec["id"]]
            try:
                hit = host.call_tool("audio_search", {"query": "zzzqqq"})
            finally:
                mod.core.embeddings_mod.semantic_ids = original
            assert any(h["id"] == rec["id"] for h in hit["hits"]), hit

    asyncio.run(scenario())


def test_scanner_skips_tts_voice_files_in_the_audio_cache(tmp_path):
    async def scenario():
        async with _host({"scan_dirs": []}) as host:
            mod = _load()
            services = host.services.to_services()
            cache = Path(services.profile_home) / "cache" / "audio"
            cache.mkdir(parents=True, exist_ok=True)
            _wav(cache / "audio_abc123.ogg")      # an inbound voice note
            _wav(cache / "voice_deadbeef.ogg")    # the gateway's own TTS reply
            assert mod.scanner.scan_once(services) == 1
            assert host.call_tool("audio_search", {})["count"] == 1

    asyncio.run(scenario())


def test_status_reports_missing_models(tmp_path):
    async def scenario():
        async with _host() as host:
            info = host.call_tool("audio_remember", {"path": _wav(tmp_path / "s.wav")})
            assert info["state"] == "pending"
            mod = _load()
            st = mod.core.status(host.services.to_services())
            assert st["recordings"] == 1 and st["pending"] == 1
            assert st["models_ready"] == {"whisper": False, "speakers": False, "sounds": False}

    asyncio.run(scenario())


def test_voice_match_uses_the_person_centroid():
    """Two prints of one voice at cosine 0.4 (under the old 0.5 match) still match by centroid."""
    import sqlite3

    import numpy as np

    mod = _load()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE speakers (id INTEGER PRIMARY KEY, person_id INTEGER, embedding BLOB)")
    e1 = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    e2 = np.array([0.4, math.sqrt(1 - 0.4 * 0.4), 0.0], dtype=np.float32)
    other = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    for pid, vec in ((1, e1), (1, e2), (2, other)):
        conn.execute(
            "INSERT INTO speakers (person_id, embedding) VALUES (?, ?)",
            (pid, mod.voices.embedding_to_blob(vec)),
        )
    refs = mod.tagging._speaker_refs(conn)
    assert len(refs) == 2                      # one reference per person, not per print
    assert float(e1 @ e2) < 0.5                # the two clips alone would miss the old threshold
    mid = e1 + e2
    mid = mid / np.linalg.norm(mid)            # a new clip near the centroid
    match = mod.voices.best_match(mid, refs, 0.5)
    assert match is not None and match[0] == 1 and match[1] > 0.5
    far = mod.voices.best_match(e2, refs, 0.99)
    assert far is None                         # 0.99 stays above even the centroid match
