"""Equivalence tests for consolidated local file operations."""
import asyncio
from pathlib import Path
import server


def test_read_local_file_matches_legacy(monkeypatch, tmp_path):
    gen = tmp_path / "testgen"
    gen.mkdir()
    target = gen / "src" / "sample.txt"
    target.parent.mkdir()
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    monkeypatch.setattr(server, "_safe_gen_path", lambda name, path: gen / path)

    old = asyncio.run(server.read_file_local("testgen", "src/sample.txt"))
    new = asyncio.run(server.read_local(
        "testgen", scope="file", path="src/sample.txt"
    ))
    assert new == old


def test_write_local_file_matches_legacy(monkeypatch, tmp_path):
    gen = tmp_path / "testgen"
    gen.mkdir()
    monkeypatch.setattr(server, "_safe_gen_path", lambda name, path: gen / path)

    content = "equivalence test\n"
    old = asyncio.run(server.write_file_local(
        "testgen", "src/sample.txt", content=content
    ))
    old_bytes = (gen / "src/sample.txt").read_bytes()

    new = asyncio.run(server.write_local(
        "testgen", scope="file", path="src/sample.txt", content=content
    ))
    new_bytes = (gen / "src/sample.txt").read_bytes()

    assert new == old
    assert new_bytes == old_bytes


def test_read_local_pane_default_is_preserved(monkeypatch):
    monkeypatch.setattr(
        server.WORKSPACE, "read_pane",
        lambda name, pane: "first\nsecond"
    )
    default = asyncio.run(server.read_local("testgen"))
    explicit = asyncio.run(server.read_local(
        "testgen", scope="pane", pane="model", offset=1, limit=200
    ))
    assert default == explicit


def test_read_local_preserves_old_positional_arguments(monkeypatch):
    monkeypatch.setattr(
        server.WORKSPACE,
        "read_pane",
        lambda name, pane: "first\nsecond\nthird",
    )
    result = asyncio.run(server.read_local("testgen", "output", 2, 1))
    assert '"pane": "output"' in result
    assert '"offset": 2' in result
    assert '"2|second"' in result
