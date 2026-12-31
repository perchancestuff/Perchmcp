"""Scripted demo GIFs, one per tool group. Deterministic: rerun to regenerate.

Output text mirrors real perch tool result shapes; values are illustrative.
Destructive tools are never shown executing.
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

W, H = 860, 430
BG, BAR, FG, DIM = (13, 17, 23), (22, 27, 34), (230, 237, 243), (139, 148, 158)
GREEN, CYAN, YELLOW = (63, 185, 80), (57, 197, 207), (210, 153, 34)
FONT_DIR = Path("/data/data/com.termux/files/usr/share/fonts/TTF")
def font(size, bold=False):
    for name in (["DejaVuSansMono-Bold.ttf"] if bold else ["DejaVuSansMono.ttf"]):
        p = FONT_DIR / name
        if p.exists(): return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()
F, FB = font(15), font(15, True)
LH, X0, Y0, MAXCH = 21, 22, 58, 94

SCENES = {
"read": ("Read & analyze · 23 tools · no browser", [
  ('pull(name="forge-story")', ['{"ok": true, "generator": "forge-story",', ' "files": ["main.pjs", "index.html"], "src_files": 4}']),
  ('outline(name="forge-story")', ["story", "  premise  (12 items)", "  beat     (8 items)", "  ledger   (6 items)", "output  ->  [story]"]),
  ('analyze_lists(name="forge-story")', ['{"lists": 14, "items": 212, "refs_ok": true,', ' "warnings": []}']),
  ('grep_source(name="forge-story", pattern="ozone")', ['{"matches": 0}   # stricken word, clean']),
]),
"edit": ("Edit locally · 11 tools · no browser", [
  ('edit_list(name="forge-story", list="beat", ...)', ['{"ok": true, "changed": "main.pjs", "items": 9}']),
  ('patch_local(name="forge-story", ...)', ['{"ok": true, "replacements": 1, "verified": true}']),
  ('diff_local(name="forge-story")', ["-  beat", "-    the cabinet opens", "+  beat", "+    the cabinet stays shut"]),
  ('snapshot_generator(name="forge-story")', ['{"ok": true, "snapshot": "snap-2026-12-31-1"}']),
]),
"session": ("Live session · 11 tools · browser", [
  ('start(name="forge-assistant")', ['{"ok": true, "running": true, "engine": "chromium",', ' "cloudflare_challenge": false, "ms": 3425}']),
  ('read_live(pane="main")', ['{"ok": true, "chars": 48213, "source": "live"}']),
  ('patch_live(find="old title", replace="new title")', ['{"ok": true, "replacements": 1,', ' "readback": "exact", "drift": false}']),
  ('console_errors()', ['{"errors": [], "warnings": 1}']),
]),
"sync": ("Sync & save · 15 tools · browser", [
  ('push_all(name="forge-story", dry_run=true)', ['{"ok": true, "would_push": ["main.pjs"],', ' "remote_changed": false}']),
  ('push_all(name="forge-story")', ['{"ok": true, "pushed": ["main.pjs"],', ' "snapshot": "pre-push-1", "verified": true}']),
  ('save_live()', ['{"ok": true, "saved": true, "hash_match": true}']),
  ('undo()', ['{"ok": true, "restored": "pre-push-1"}']),
]),
"ui": ("UI automation · 12 tools · browser", [
  ('snapshot()', ['{"ok": true, "elements": 148, "title": "Forge Story"}']),
  ('batch(steps=[click("#generate"), wait(800)])', ['{"ok": true, "steps": 2, "failed": 0}']),
  ('generator_test()', ['{"ok": true, "console_errors": 0, "output_chars": 1932}']),
  ('shot()', ['{"ok": true, "file": "shots/forge-story.png"}']),
]),
"ai": ("Perchance AI · 6 tools · browser", [
  ('generate_text(prompt="a lighthouse keeper...")', ['{"ok": true, "chars": 812,', ' "saved": "generated/text-1.txt"}']),
  ('generate_image(prompt="cedar cabinet, auction house")', ['{"ok": true, "saved": "generated/img-1.jpg"}']),
  ('ai_helper_ask(prompt="add a dark mode toggle")', ['{"ok": true, "reply": "done", "saved": false,', ' "raw_status": [{"kind": "provider-accepted"}]}']),
]),
"plugins": ("Plugins · 18 tools · browser", [
  ('kv_set(store="saves", key="slot1", value=...)', ['{"ok": true, "bytes": 2048}']),
  ('kv_get(store="saves", key="slot1")', ['{"ok": true, "found": true}']),
  ('cloud_kv_sync(name="forge-story")', ['{"ok": true, "synced": 3, "conflicts": 0}']),
  ('forge_kit_add(name="forge-story")', ['{"ok": true, "added": ["forge-kit", "forge-store"]}']),
]),
"sharing": ("Sharing & meta · 8 tools", [
  ('set_meta(name="forge-story", title="Forge Story")', ['{"ok": true, "updated": ["title"]}']),
  ('brand_generator(name="forge-story")', ['{"ok": true, "branded": true}']),
  ('upload_public(file="assets/banner.png")', ['{"ok": true, "url": "https://user.uploads.dev/..."}']),
  ('help_tools()', ['{"groups": 9, "tools": 129, "profiles": ["core", "live", "full"]}']),
]),
"account": ("Account · 25 tools", [
  ('list_my_generators()', ['{"ok": true, "count": 47}']),
  ('check_ownership(name="forge-story")', ['{"ok": true, "owned": true}']),
  ('collab_link_add(name="forge-story")', ['{"ok": true, "stored": true, "key_shown": false}']),
  ('ops_report()', ['{"ok": true, "generators": 47, "stale": 2}']),
]),
}

def render(title, lines):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 40], fill=BAR)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse([16 + i * 22, 14, 28 + i * 22, 26], fill=c)
    d.text((92, 12), "perch · " + title, font=FB, fill=FG)
    y = Y0
    for kind, text in lines[-16:]:
        if kind == "cmd":
            d.text((X0, y), "› ", font=FB, fill=GREEN)
            d.text((X0 + 20, y), text[:MAXCH], font=F, fill=CYAN)
        elif kind == "diff-":
            d.text((X0 + 20, y), text[:MAXCH], font=F, fill=(248, 81, 73))
        elif kind == "diff+":
            d.text((X0 + 20, y), text[:MAXCH], font=F, fill=GREEN)
        else:
            d.text((X0 + 20, y), text[:MAXCH], font=F, fill=FG if text.startswith("{") else DIM)
        y += LH
    return im

def make(key, title, steps):
    frames, durations, lines = [], [], []
    def snap(ms):
        frames.append(render(title, lines)); durations.append(ms)
    snap(500)
    for cmd, out in steps:
        for i in range(2, len(cmd) + 1, 3):
            lines.append(("cmd", cmd[:i])); snap(45); lines.pop()
        lines.append(("cmd", cmd)); snap(350)
        for o in out:
            kind = "diff-" if o.startswith("-") else "diff+" if o.startswith("+") else "out"
            lines.append((kind, o)); snap(260)
        snap(650)
    snap(1800)
    path = Path("assets") / f"demo-{key}.gif"
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   duration=durations, loop=0, optimize=True)
    print(path, len(frames), "frames", path.stat().st_size // 1024, "KB")

if __name__ == "__main__":
    for key, (title, steps) in SCENES.items():
        make(key, title, steps)
