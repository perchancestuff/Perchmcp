from PIL import Image, ImageDraw, ImageFont
F="/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSansMono.ttf"
try: font=ImageFont.truetype(F,19)
except: font=ImageFont.truetype(F.replace("Mono",""),19)
W,H,LH=920,560,26
BG,FG,GR,BL,YL,DM=(13,17,23),(230,237,243),(63,185,80),(88,166,255),(210,153,34),(139,148,158)
# (text,color,typing?)
S=[
("$ uvx perch-mcp doctor",FG,1),
("All good. 68 tools ready.",GR,0),
("",FG,0),
('you: pull "tutorial", add a phoenix (0.5) to animal,',BL,1),
("     show diff, push live",BL,0),
("",FG,0),
("perch  pull tutorial        -> main.pjs, index.html, src/",DM,0),
("perch  outline              -> animal: cat, dog, zebra...",DM,0),
("perch  edit_list animal     -> + phoenix ^0.5",DM,0),
("",FG,0),
("  animal",FG,0),
("    cat",FG,0),
("    dog",FG,0),
("+   phoenix ^0.5",GR,0),
("",FG,0),
("perch  push_all (dry run)   -> 1 pane changed, review ok",DM,0),
("perch  push_all apply       -> snapshot saved, saved, hash verified",GR,0),
("",FG,0),
("you: undo that",BL,1),
("perch  undo                 -> restored snapshot, re-saved, verified",GR,0),
("",FG,0),
("perch: pull, edit on disk, push live, save, undo.",YL,0),
]
frames=[]; lines=[]
def snap(n=1):
    for _ in range(n):
        im=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(im)
        d.rectangle([0,0,W,38],fill=(22,27,34))
        for i,c in enumerate([(255,95,86),(255,189,46),(39,201,63)]):
            d.ellipse([16+i*26,12,30+i*26,26],fill=c)
        d.text((110,9),"perch demo",font=font,fill=DM)
        for i,(t,c) in enumerate(lines[-19:]):
            d.text((18,52+i*LH),t,font=font,fill=c)
        frames.append(im)
snap(6)
for text,color,typing in S:
    if typing:
        lines.append(("",color))
        for i in range(2,len(text)+2,2):
            lines[-1]=(text[:i]+"_",color); snap(1)
        lines[-1]=(text,color); snap(8)
    else:
        lines.append((text,color)); snap(7 if text else 3)
snap(30)
frames[0].save("demo.gif",save_all=True,append_images=frames[1:],duration=70,loop=0,optimize=True)
print(len(frames),"frames")
