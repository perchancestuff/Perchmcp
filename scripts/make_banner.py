from PIL import Image, ImageDraw, ImageFont
import glob
W, H = 1280, 360
img = Image.new('RGB', (W, H), (13, 17, 23))
d = ImageDraw.Draw(img)
for x in range(W):
    c = int(13 + 30 * x / W)
    d.line([(x, 0), (x, H)], fill=(c, 17, 23 + int(40 * x / W)))
fonts = glob.glob('/data/data/com.termux/files/usr/share/fonts/**/*.ttf', recursive=True)
mono = next((f for f in fonts if 'Mono' in f or 'mono' in f), fonts[0] if fonts else None)
def F(size):
    return ImageFont.truetype(mono, size) if mono else ImageFont.load_default()
d.rounded_rectangle([40, 40, W-40, H-40], 16, outline=(48, 54, 61), width=2)
for i, col in enumerate([(255,95,86),(255,189,46),(39,201,63)]):
    d.ellipse([70+i*36, 66, 90+i*36, 86], fill=col)
d.text((70, 115), '$ perch', font=F(84), fill=(88, 214, 141))
d.text((70, 215), 'The MCP server for Perchance.org generators', font=F(34), fill=(230, 237, 243))
d.text((70, 265), '78 tools  ·  pull · edit on disk · push live · save · generate', font=F(28), fill=(139, 148, 158))
img.save('assets/banner.png')
print('assets/banner.png')
