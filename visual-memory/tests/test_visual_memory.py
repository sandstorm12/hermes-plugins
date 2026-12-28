"""Offline tests for the visual-memory plugin (hermes_sdk.testing.TestHost).

Run with Hermes's own interpreter, which has hermes_sdk:
    python -m pytest tests/test_visual_memory.py -q
"""
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from PIL import Image

from hermes_sdk import testing as T
from hermes_sdk.hooks import tool as tool_hook
from hermes_sdk.hooks import turn as turn_hook
from hermes_sdk.services import Completion
from hermes_sdk.snapshots import ToolFinished, TurnInput

PLUGIN_DIR = Path(__file__).resolve().parents[1]
_MOD = None


def _load():
    global _MOD
    if _MOD is None:
        spec = importlib.util.spec_from_file_location(
            "visual_memory_under_test", PLUGIN_DIR / "__init__.py",
            submodule_search_locations=[str(PLUGIN_DIR)])
        module = importlib.util.module_from_spec(spec)
        sys.modules["visual_memory_under_test"] = module
        spec.loader.exec_module(module)
        _MOD = module
    return _MOD


def _image(path: Path, color=(180, 90, 40)) -> str:
    Image.new("RGB", (64, 48), color).save(path)
    return str(path)


def _responder(**kwargs):
    data = {
        "caption": "A cup on a wooden desk.",
        "objects": [{"name": "cup", "where": "right edge of the desk"}],
        "activity": "at the laptop",
        "mood": "focused",
        "mood_confidence": 0.7,
        "tags": ["desk", "evening"],
    }
    return Completion(text=json.dumps(data), model="fake", data=data)


def _host(settings=None, policy=None):
    services = T.FakeServices(
        llm=T.FakeLlm(structured=_responder), settings=settings or {}, policy=policy)
    return T.TestHost(_load().plugin, services=services)


def _turn(host):
    host.fire_hook(turn_hook.before_start, TurnInput(
        session_id="s1", platform="cli", user_message="hi",
        conversation_history=[], is_first_turn=False))


def test_remember_search_and_entities(tmp_path):
    photo = _image(tmp_path / "photo.png")

    async def scenario():
        async with _host({"tag_max_per_min": 600}) as host:
            mod = _load()
            services = host.services.to_services()
            rec = host.call_tool("visual_remember", {
                "path": photo, "place": "kitchen", "people": ["Maya"], "note": "first"})
            assert rec["duplicate"] is False
            assert rec["place"] == "kitchen"
            assert rec["people"] == ["Maya"]
            assert rec["face_status"] == "no_models"  # no face models in a fresh data dir
            assert rec["tag_state"] == "pending"

            again = host.call_tool("visual_remember", {"path": photo})
            assert again["duplicate"] is True and again["id"] == rec["id"]

            # before any turn there is no profile secret scope: the worker must not call the model
            assert await mod.tagging.run_one(services) is False

            _turn(host)
            assert await mod.tagging.run_one(services) is True
            shown = host.call_tool("visual_show", {"image_id": rec["id"]})
            assert shown["tag_state"] == "tagged", shown
            assert shown["caption"] == "A cup on a wooden desk."
            assert shown["activity"] == ["at the laptop"]
            assert shown["tags"] == ["desk", "evening"]

            hit = host.call_tool("visual_search", {"query": "cup"})
            assert hit["count"] == 1 and hit["hits"][0]["id"] == rec["id"]

            seen = host.call_tool("visual_last_seen", {"object": "cup"})
            assert seen["count"] == 1
            assert seen["hits"][0]["where"] == "right edge of the desk"
            assert Path(seen["hits"][0]["path"]).is_file()

            tagged = host.call_tool("visual_tag", {
                "image_id": rec["id"], "activity": "cooking", "tags_add": ["manual"],
                "mood": "happy", "mood_confidence": 0.9})
            assert tagged["record"]["activity"] == ["cooking"]
            assert "manual" in tagged["record"]["tags"]
            assert tagged["record"]["mood"][0]["value"] == "happy"

            people = host.call_tool("visual_person", {"action": "list"})
            assert people["count"] == 1 and people["people"][0]["name"] == "Maya"
            place = host.call_tool("visual_place", {"action": "add", "name": "Home", "kind": "room"})
            assert place["name"] == "Home"
            child = host.call_tool("visual_place", {"action": "add", "name": "desk", "kind": "room", "parent": "Home"})
            assert child["parent"] == "Home"

    asyncio.run(scenario())


def test_remember_with_agent_tags_skips_tagging(tmp_path):
    photo = _image(tmp_path / "seen.png", color=(20, 120, 200))

    async def scenario():
        async with _host() as host:
            rec = host.call_tool("visual_remember", {
                "path": photo,
                "caption": "A person at a desk.",
                "objects": [{"name": "desk", "where": "centre of the frame"}],
                "activity": "at the laptop",
                "mood": "calm",
                "tags": ["desk"],
            })
            assert rec["tag_state"] == "tagged"
            assert rec["caption"] == "A person at a desk."
            assert rec["activity"] == ["at the laptop"]
            assert rec["objects"][0]["name"] == "desk"
            assert host.call_tool("visual_search", {"activity": "at the laptop"})["count"] == 1
            assert host.call_tool("visual_search", {"tag": "desk"})["count"] == 1
            assert host.call_tool("visual_search", {"person": "nobody"})["count"] == 0

    asyncio.run(scenario())


def test_duplicate_remember_applies_new_fields(tmp_path):
    photo = _image(tmp_path / "dup.png")

    async def scenario():
        async with _host() as host:
            rec = host.call_tool("visual_remember", {"path": photo})
            assert rec["tag_state"] == "pending"
            again = host.call_tool("visual_remember", {
                "path": photo, "caption": "A red mug.", "activity": "cooking",
                "tags": ["kitchen"], "objects": [{"name": "mug", "where": "left of the sink"}],
                "people": ["Maya"], "note": "second look"})
            assert again["duplicate"] is True
            assert again["tag_state"] == "tagged"
            assert again["caption"] == "A red mug."
            assert "kitchen" in again["tags"] and "maya" in [p.lower() for p in again["people"]]
            assert again["objects"][0]["name"] == "mug"
            assert host.call_tool("visual_last_seen", {"object": "mug"})["count"] == 1

    asyncio.run(scenario())


def test_place_update_does_not_change_kind(tmp_path):
    async def scenario():
        async with _host() as host:
            created = host.call_tool("visual_place", {
                "action": "add", "name": "SFU", "kind": "geo", "lat": 49.28, "lon": -122.91,
                "radius_m": 300})
            assert created["kind"] == "geo"
            updated = host.call_tool("visual_place", {
                "action": "add", "name": "SFU", "description": "campus"})
            assert updated["kind"] == "geo" and updated["description"] == "campus"
            room = host.call_tool("visual_place", {"action": "add", "name": "desk"})
            assert room["kind"] == "room"

    asyncio.run(scenario())


def test_naming_a_face_removes_the_old_person_link(tmp_path):
    photo = _image(tmp_path / "face.png", color=(90, 120, 60))

    async def scenario():
        async with _host() as host:
            mod = _load()
            rec = host.call_tool("visual_remember", {"path": photo})
            services = host.services.to_services()
            conn = mod.runtime.db(services)
            with conn:
                conn.execute(
                    "INSERT INTO faces(image_id, face_index, bbox, score, embedding, person_id, model)"
                    " VALUES (?, 0, '[]', 0.9, NULL, NULL, 'test')", (rec["id"],))
            conn.close()

            first = host.call_tool("visual_name_face", {"image_id": rec["id"], "name": "Alice"})
            assert host.call_tool("visual_search", {"person": "Alice"})["count"] == 1
            second = host.call_tool("visual_name_face", {
                "image_id": rec["id"], "name": "Bob", "face_id": first["face_id"]})
            assert second["person"] == "Bob"
            assert host.call_tool("visual_search", {"person": "Alice"})["count"] == 0
            assert host.call_tool("visual_search", {"person": "Bob"})["count"] == 1

    asyncio.run(scenario())


def test_scanner_retries_transient_failures_only(tmp_path):
    scan_dir = tmp_path / "scan"
    scan_dir.mkdir()
    _image(scan_dir / "a.png")
    (scan_dir / "b.png").write_text("not an image")

    async def scenario():
        async with _host({"scan_dirs": []}) as host:
            mod = _load()
            services = host.services.to_services()
            host.services.settings.set("scan_dirs", [str(scan_dir)])
            original = mod.core.remember_image
            state = {"n": 0}

            def flaky(*args, **kwargs):
                state["n"] += 1
                if Path(args[1]).name == "a.png" and state["n"] == 1:
                    raise RuntimeError("database is locked")  # transient
                return original(*args, **kwargs)

            mod.core.remember_image = flaky
            try:
                assert mod.scanner.scan_once(services) == 0
                assert mod.scanner.scan_once(services) == 1
            finally:
                mod.core.remember_image = original
            # b.png (permanent failure) is not retried; a.png was remembered on the retry
            assert mod.scanner.scan_once(services) == 0
            assert host.call_tool("visual_search", {})["count"] == 1

    asyncio.run(scenario())


def test_remember_refuses_a_path_the_read_policy_denies(tmp_path):
    photo = _image(tmp_path / "secret.png")
    denied = str(Path(photo).resolve())

    async def scenario():
        async with _host(policy=T.FakePolicy(denied_reads={denied})) as host:
            out = host.call_tool("visual_remember", {"path": photo})
            assert "Read denied" in getattr(out, "message", ""), out
            assert host.call_tool("visual_search", {})["count"] == 0

    asyncio.run(scenario())


def test_scanner_stays_inside_the_scan_root(tmp_path):
    scan_dir = tmp_path / "scan"
    outside_dir = tmp_path / "outside"
    scan_dir.mkdir()
    outside_dir.mkdir()
    outside = _image(outside_dir / "secret.png")
    try:
        (scan_dir / "escape.png").symlink_to(outside)
    except OSError:
        return  # no symlink support here
    inside = _image(scan_dir / "inside.png")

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
            assert host.call_tool("visual_search", {})["count"] == 1

    asyncio.run(scenario())


def test_vision_hook_queues_only_successful_permitted_reads(tmp_path):
    photo = _image(tmp_path / "seen.png")
    denied_photo = _image(tmp_path / "denied.png")
    denied = str(Path(denied_photo).resolve())

    def finished(image_url, status="ok"):
        return ToolFinished(
            tool_name="vision_analyze", args={"image_url": image_url}, result="ok", status=status)

    async def scenario():
        async with _host(policy=T.FakePolicy(denied_reads={denied})) as host:
            mod = _load()
            services = host.services.to_services()
            host.fire_hook(tool_hook.finished, finished(photo, status="error"))
            host.fire_hook(tool_hook.finished, finished(photo, status="blocked"))
            host.fire_hook(tool_hook.finished, finished(denied))
            assert mod.scanner.drain_pending_paths(services) == 0
            host.fire_hook(tool_hook.finished, finished(photo))
            assert mod.scanner.drain_pending_paths(services) == 1
            assert host.call_tool("visual_search", {})["count"] == 1

    asyncio.run(scenario())


def test_missing_files_are_tool_errors(tmp_path):
    async def scenario():
        async with _host() as host:
            missing = host.call_tool("visual_remember", {"path": str(tmp_path / "nope.png")})
            assert getattr(missing, "message", "") == "no such image file: " + str(tmp_path / "nope.png")
            not_image = tmp_path / "x.png"
            not_image.write_text("not an image")
            bad = host.call_tool("visual_remember", {"path": str(not_image)})
            assert "not an image" in getattr(bad, "message", "")

    asyncio.run(scenario())


def test_recall_line_names_a_known_person_only_when_asked(tmp_path):
    photo = _image(tmp_path / "maya.png")
    turn_input = lambda text: TurnInput(  # noqa: E731
        session_id="s1", platform="cli", user_message=text, conversation_history=[], is_first_turn=False)

    async def scenario():
        async with _host() as host:
            host.call_tool("visual_remember", {
                "path": photo, "people": ["Maya"], "caption": "Maya at the desk.", "tags": ["desk"]})
            out = host.fire_hook(turn_hook.before_start, turn_input("where is Maya sitting?"))
            blob = json.dumps(out or [])
            assert "Maya" in blob and "recalled data" in blob, blob
            out2 = host.fire_hook(turn_hook.before_start, turn_input("what is the weather today?"))
            assert "recalled data" not in json.dumps(out2 or [])

    asyncio.run(scenario())


def test_summary_timeline_and_semantic_merge(tmp_path):
    photo = _image(tmp_path / "kettle.png")

    async def scenario():
        async with _host() as host:
            rec = host.call_tool("visual_remember", {
                "path": photo, "people": ["Maya"], "caption": "A red kettle.",
                "activity": "cooking", "mood": "calm", "mood_confidence": 0.8, "tags": ["kitchen"]})
            s = host.call_tool("visual_summary", {})
            assert s["images"] == 1
            assert s["people"][0]["name"] == "Maya"
            assert any(t["value"] == "kitchen" for t in s["tags"])
            assert any(a["value"] == "cooking" for a in s["activities"])
            assert s["moods"][0]["value"] == "calm" and s["moods"][0]["avg_confidence"] == 0.8
            tl = host.call_tool("visual_timeline", {})
            assert tl["total"] == 1 and tl["days"][0]["count"] == 1
            assert tl["days"][0]["images"][0]["id"] == rec["id"]
            assert "Maya" in tl["days"][0]["people"]

            # semantic merge: a query with no word match still finds the image
            mod = _load()
            original = mod.core.embeddings_mod.semantic_ids
            mod.core.embeddings_mod.semantic_ids = lambda services, query, limit=20: [rec["id"]]
            try:
                hit = host.call_tool("visual_search", {"query": "zzzqqq"})
            finally:
                mod.core.embeddings_mod.semantic_ids = original
            assert any(h["id"] == rec["id"] for h in hit["hits"]), hit

    asyncio.run(scenario())


def test_tight_crop_detection_retries_on_padding(tmp_path):
    import importlib

    import numpy as np

    _load()
    vm_faces = importlib.import_module("visual_memory_under_test.faces")
    engine = object.__new__(vm_faces.FaceEngine)
    shapes = []

    def fake_detect(rgb, threshold=0.5):
        shapes.append(rgb.shape[:2])
        if len(shapes) == 1:
            return []
        return [{
            "bbox": [50.0, 60.0, 70.0, 80.0],
            "kps": np.array([52, 62, 54, 64, 56, 66, 58, 68, 60, 70], dtype=np.float32),
            "score": 0.9,
        }]

    engine._detect_once = fake_detect
    dets = engine.detect(np.zeros((100, 80, 3), dtype=np.uint8))
    pad = max(16, int(0.4 * 100))
    assert len(shapes) == 2 and shapes[1] == (100 + 2 * pad, 80 + 2 * pad)
    assert len(dets) == 1
    assert dets[0]["bbox"] == [50.0 - pad, 60.0 - pad, 70.0 - pad, 80.0 - pad]
    assert float(dets[0]["kps"][0]) == 52 - pad
    assert dets[0]["score"] == 0.9
