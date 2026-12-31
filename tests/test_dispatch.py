"""Verify profile authorization and inspect dispatch."""
import asyncio, os, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent

FULL_ONLY = [
    "kv_get", "kv_delete", "editable_set", "delete_generator",
    "list_my_generators", "factory_ship", "server_rpc", "create_generator",
    "list_src_live", "read_src_live", "write_src_live", "move_src_live",
    "click", "hover", "type_text", "press", "set_viewport", "wait",
]

LIVE_ONLY = ["collab_key_regenerate", "collab_key_delete"]

LEGACY_FILE = ["read_file_local", "write_file_local"]
LEGACY_DIFF = ["diff_local", "diff_src"]

LEGACY_INSPECT = [
    "fetch_generator", "list_src", "get_src", "workspace_status",
    "history", "generator_stats", "recent_generators", "community_posts",
    "dynamic_meta", "fetch_generators", "generator_version", "stale_check",
    "import_graph", "help_tools"
]

async def probe(env):
    e = {k: v for k, v in os.environ.items()
         if k not in ("PERCH_PROFILE", "PERCH_READ_ONLY")}
    e.update(env)
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "server.py")],
        env=e
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}

            async def call(name, args):
                try:
                    r = await s.call_tool(name, args)
                    txt = " ".join(
                        getattr(c, "text", str(c)) for c in r.content
                    )
                    return ("error" if r.isError else "ok", txt)
                except Exception as ex:
                    return ("exception", str(ex))

            results = {}
            for n in FULL_ONLY + LEGACY_INSPECT + LEGACY_FILE + LEGACY_DIFF:
                if n not in names:
                    results[n] = await call(n, {})

            inspect_result = await call(
                "inspect",
                {"operation": "help_tools", "args_json": "{}"}
            )
            return names, results, inspect_result

async def main():
    profiles = [
        ("default", {}, 62),
        ("core", {"PERCH_PROFILE": "core"}, 18),
        ("live", {"PERCH_PROFILE": "live"}, 62),
        ("read-only", {"PERCH_READ_ONLY": "1"}, 11),
    ]

    for label, env, expected in profiles:
        names, results, inspect_result = await probe(env)

        assert len(names) == expected, (label, len(names), expected)
        assert "inspect" in names, (label, "inspect missing")
        is_live = label in ("default", "live")
        assert ("inspect_src_live" in names) == is_live, (label, "inspect_src_live")
        assert ("edit_src_live" in names) == is_live, (label, "edit_src_live")
        assert ("delete_src_live" in names) == is_live, (label, "delete_src_live")
        assert ("autocomplete" in names) == is_live, (label, "autocomplete")
        for n in LIVE_ONLY:
            assert (n in names) == is_live, (label, n, "live-only gating")
        assert inspect_result[0] == "ok", (label, inspect_result)
        assert "help_tools" in inspect_result[1], (label, inspect_result)

        for n in FULL_ONLY + LEGACY_INSPECT + LEGACY_FILE + LEGACY_DIFF:
            assert n not in names, (label, n, "unexpectedly registered")
            kind, txt = results[n]
            assert kind != "ok" and "Unknown tool" in txt, (
                label, n, kind, txt[:160]
            )

        print(f"{label}: {expected} tools; inspect callable; legacy tools blocked OK")

    names, _, _ = await probe({"PERCH_PROFILE": "full"})
    assert len(names) == 129, len(names)
    assert set(FULL_ONLY + LIVE_ONLY + LEGACY_INSPECT + LEGACY_FILE + LEGACY_DIFF) <= names
    assert {"inspect_src_live", "edit_src_live", "delete_src_live", "autocomplete"} <= names
    assert "inspect" in names
    print("full: 129 tools; legacy operations retained OK")

if __name__ == "__main__":
    asyncio.run(main())
