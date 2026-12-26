"""Offline tests for the visual-memory plugin (hermes_sdk.testing.TestHost).

Run with Hermes's own interpreter, which has hermes_sdk:
    python -m pytest tests/test_visual_memory.py -q
"""
import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path

from PIL import Image

from hermes_sdk import testing as T
from hermes_sdk.services import Completion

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


def _host(settings=None):
    services = T.FakeServices(llm=T.FakeLlm(structured=_responder), settings=settings or {})
    return T.TestHost(_load().plugin, services=services)


def test_remember_search_and_entities(tmp_path):
    photo = _image(tmp_path / "photo.png")

    async def scenario():
        async with _host({"tag_max_per_min": 600}) as host:
            rec = host.call_tool("visual_remember", {
                "path": photo, "place": "kitchen", "people": ["Maya"], "note": "first"})
            assert rec["duplicate"] is False
            assert rec["place"] == "kitchen"
            assert rec["people"] == ["Maya"]
            assert rec["face_status"] == "no_models"  # no face models in a fresh data dir
            assert rec["tag_state"] == "pending"

            again = host.call_tool("visual_remember", {"path": photo})
            assert again["duplicate"] is True and again["id"] == rec["id"]

            # the background worker tags the pending image with the fake main model
            deadline = time.time() + 5
            shown = None
            while time.time() < deadline:
                await asyncio.sleep(0.05)
                shown = host.call_tool("visual_show", {"image_id": rec["id"]})
                if shown["tag_state"] == "tagged":
                    break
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
