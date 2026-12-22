"""Render assets/demo.gif + assets/demo-live.gif: terminal typing demos."""
from PIL import Image, ImageDraw, ImageFont
import os

DEMOS = {
    "assets/demo.gif": [
        ("$ uvx perch-mcp doctor", "#7ee787"),
        ("ok  mcp 1.30.0   ok  browser   ok  workspace", "#c9d1d9"),
        ("", "#c9d1d9"),
        ('agent: pull("perch-reader")', "#79c0ff"),
        ("  7,345 lines  main.pjs + index.html  -> workspace", "#c9d1d9"),
        ('agent: audit_age_gate("my-story")', "#79c0ff"),
        ("  score 11/12  gate runs first, attestation stored,", "#c9d1d9"),
        ("  leave path ok, $meta clean", "#c9d1d9"),
        ('agent: patch_local(...)  ->  push_all("perch-reader")', "#79c0ff"),
        ("  applied: True   live at perchance.org/perch-reader", "#7ee787"),
        ("", "#c9d1d9"),
        ("69 tools. Pull, edit, push live, save, generate.", "#ffa657"),
    ],
    "assets/demo-live.gif": [
        ('agent: start("my-generator")', "#79c0ff"),
        ("  live editor open, session attached", "#c9d1d9"),
        ('agent: write_live(pane="output", ...)', "#79c0ff"),
        ("  read-back exact: 12,408 chars, method CodeMirror6", "#7ee787"),
        ('agent: console_errors()', "#79c0ff"),
        ("  []  zero console errors", "#7ee787"),
        ('agent: click("#generateBtn")  ->  snapshot()', "#79c0ff"),
        ("  output rendered, screenshot saved", "#c9d1d9"),
        ('agent: save_live()', "#79c0ff"),
        ("  saved. undo available if it went sideways.", "#c9d1d9"),
        ("", "#c9d1d9"),
        ("Live editor, verified writes, no guessing.", "#ffa657"),
    ],
}
W, H, LH, PAD = 860, 430, 30, 24
try:
    font = ImageFont.truetype("/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSansMono.ttf", 19)
except Exception:
    font = ImageFont.load_default()

def render(lines, out):
    frames, shown = [], []
    for text, color in lines:
        for i in range(0, len(text) + 1, 3):
            img = Image.new("RGB", (W, H), "#0d1117")
            d = ImageDraw.Draw(img)
            d.rounded_rectangle([4, 4, W - 5, H - 5], 12, outline="#30363d", width=2)
            for j, (t, c) in enumerate(shown):
                d.text((PAD, PAD + j * LH), t, font=font, fill=c)
            d.text((PAD, PAD + len(shown) * LH), text[:i] + "▌", font=font, fill=color)
            frames.append(img)
        shown.append((text, color))
    frames += [frames[-1].copy()] * 18
    os.makedirs("assets", exist_ok=True)
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=55, loop=0, optimize=True)
    print(out, os.path.getsize(out) // 1024, "KB")

for out, lines in DEMOS.items():
    render(lines, out)
