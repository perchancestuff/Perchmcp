import asyncio, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import httpx
from core.api import PerchanceAPI

async def partial_pull():
    api = PerchanceAPI()
    async def lists_ok(name):
        return {"ok": True, "code": "new lists", "imports": [], "source": "test"}
    async def html_fail(name):
        return {"ok": False, "error": "getGeneratorHtml HTTP 503"}
    api.fetch_lists, api.fetch_html = lists_ok, html_fail
    with tempfile.TemporaryDirectory() as td:
        gen = Path(td) / "somegen"; gen.mkdir()
        (gen / "main.pjs").write_text("ORIGINAL LISTS")
        (gen / "index.html").write_text("ORIGINAL HTML")
        res = await api.pull("somegen", Path(td), include_src=False)
        assert res["ok"] is False, res
        assert (gen / "main.pjs").read_text() == "ORIGINAL LISTS"
        assert (gen / "index.html").read_text() == "ORIGINAL HTML"
        assert not list(gen.glob("*.tmp")), list(gen.iterdir())
    print("partial pull: local files untouched OK")

def mock_api(handler):
    api = PerchanceAPI()
    api._client = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                    follow_redirects=False)
    return api

async def redirect_blocked():
    calls = []
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/admin"})
    api = mock_api(handler)
    try:
        await api._send("GET", "https://perchance.org/api/whatever")
        raise AssertionError("redirect to loopback was followed")
    except ValueError as e:
        assert "not allowed" in str(e), e
    assert len(calls) == 1, calls  # evil hop never requested
    print("redirect to loopback: blocked before request OK")

async def redirect_allowed():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "https://perchance.org/new"})
        return httpx.Response(200, text="landed")
    api = mock_api(handler)
    r = await api._send("GET", "https://perchance.org/old")
    assert r.status_code == 200 and r.text == "landed"
    print("redirect within perchance.org: followed OK")

async def download_cap():
    def handler(request):
        return httpx.Response(200, content=b"x" * 100_000)
    api = mock_api(handler)
    try:
        await api._download_capped("https://user.uploads.dev/file/abc", cap=10_000)
        raise AssertionError("oversized download accepted")
    except ValueError as e:
        assert "cap" in str(e), e
    print("download size cap: enforced OK")

async def main():
    await partial_pull()
    await redirect_blocked()
    await redirect_allowed()
    await download_cap()
    print("FAILURE INJECTION TESTS PASSED")

if __name__ == "__main__":
    asyncio.run(main())
