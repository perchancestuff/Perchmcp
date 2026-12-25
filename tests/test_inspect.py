"""Unit tests for the consolidated inspect dispatcher."""
import asyncio
import server


def run(operation, args_json="{}"):
    return asyncio.run(server.inspect(operation, args_json))


def test_inspect_rejects_invalid_json():
    result = run("help_tools", "{bad json")
    assert "Invalid args_json" in result


def test_inspect_rejects_non_object_json():
    result = run("help_tools", "[]")
    assert "must be a JSON object" in result


def test_inspect_rejects_unknown_operation():
    result = run("not_an_operation")
    assert "Unknown inspect operation" in result


def test_inspect_validates_arguments_before_call():
    result = run("help_tools", '{"unexpected": true}')
    assert "Invalid arguments for help_tools" in result


def test_inspect_delegates_to_help_tools():
    expected = asyncio.run(server.help_tools())
    actual = run("help_tools")
    assert actual == expected


def test_inspect_rejects_non_string_args_json():
    result = run("help_tools", None)
    assert "args_json must be a JSON string" in result
