"""Equivalence and validation tests for the consolidated diff tool."""
import asyncio
import json

import server


def run_diff(*args, **kwargs):
    return asyncio.run(server.diff(*args, **kwargs))


def test_diff_pane_delegates_to_legacy(monkeypatch):
    expected = '{"ok": true, "diff": "pane"}'

    async def fake_diff_local(name, pane, new_content, context):
        assert name == "testgen"
        assert pane == "model"
        assert new_content == "proposed"
        assert context == 3
        return expected

    monkeypatch.setattr(server, "diff_local", fake_diff_local)

    actual = run_diff(
        "testgen",
        target="pane",
        pane="model",
        new_content="proposed",
        context=3,
    )
    assert actual == expected


def test_diff_src_delegates_to_legacy(monkeypatch):
    expected = '{"ok": true, "diff": "src"}'

    async def fake_diff_src(name):
        assert name == "testgen"
        return expected

    monkeypatch.setattr(server, "diff_src", fake_diff_src)

    actual = run_diff("testgen", target="src")
    assert actual == expected


def test_diff_src_preserves_missing_local_src_behavior(monkeypatch, tmp_path):
    gen_dir = tmp_path / "testgen"
    gen_dir.mkdir()
    monkeypatch.setattr(server, "_gen_dir", lambda name: gen_dir)

    async def fake_list_src(name):
        return {"ok": True, "files": {"a.txt": "remote", "b.txt": "remote"}}

    monkeypatch.setattr(server.API, "list_src", fake_list_src)

    actual = json.loads(run_diff("testgen", target="src"))
    assert actual["ok"] is True
    assert actual["diff"]["deletes"] == ["a.txt", "b.txt"]
    assert actual["diff"]["adds"] == []
    assert actual["note"] == "No local src/ dir; treated as empty."


def test_diff_rejects_unknown_target():
    result = run_diff("testgen", target="other")
    assert "Unknown diff target" in result


def test_diff_pane_requires_pane_and_content():
    missing_pane = run_diff("testgen", target="pane", new_content="x")
    missing_content = run_diff("testgen", target="pane", pane="model")

    assert "requires both pane and new_content" in missing_pane
    assert "requires both pane and new_content" in missing_content


def test_diff_src_rejects_pane_arguments():
    result = run_diff("testgen", target="src", pane="model")
    assert "accepts only name and target" in result


def test_diff_src_rejects_non_default_context():
    result = run_diff("testgen", target="src", context=3)
    assert "accepts only name and target" in result
