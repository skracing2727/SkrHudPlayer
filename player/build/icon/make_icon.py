"""SKR app icon: a director's clapperboard whose clapper is a chequered
flag, SKR on the slate, a play mark and a red REC dot. Writes skr.ico
(16-256) and skr.png."""
import math
from PIL import Image, ImageDraw, ImageFont
N = 1024
BG, BOARD, WHITE, RED, YEL = (18, 18, 26, 255), (34, 34, 46, 255), (240, 240, 245, 255), (230, 30, 45, 255), (255, 209, 0, 255)
img = Image.new('RGBA', (N, N), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((24, 24, N - 24, N - 24), 190, fill=BG)

# the slate
x0, y0, x1, y1 = 150, 460, 874, 880
d.rounded_rectangle((x0, y0, x1, y1), 40, fill=BOARD, outline=WHITE, width=14)

def chequer_bar(w, h, s):
    bar = Image.new('RGBA', (w, h), WHITE)
    b = ImageDraw.Draw(bar)
    for i in range(0, w // s + 1):
        for j in range(h // s + 1):
            if (i + j) % 2:
                b.rectangle((i * s, j * s, i * s + s, j * s + s), fill=(12, 12, 16, 255))
    m = Image.new('L', (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, h - 1), 22, fill=255)
    bar.putalpha(m)
    return bar

# lower fixed bar, then the clapper lifted open from the left hinge
low = chequer_bar(x1 - x0, 120, 60)
img.alpha_composite(low, (x0, y0 - 130))
arm = chequer_bar(x1 - x0, 120, 60)
big = Image.new('RGBA', (N, N), (0, 0, 0, 0))
big.alpha_composite(arm, (x0, y0 - 130))
big = big.rotate(9, center=(x0, y0 - 10), resample=Image.BICUBIC)
big = big.transform(big.size, Image.AFFINE, (1, 0, 0, 0, 1, 124), Image.BICUBIC)
img.alpha_composite(big)
d = ImageDraw.Draw(img)
d.ellipse((x0 - 20, y0 - 160, x0 + 28, y0 - 112), fill=YEL)      # hinge

# SKR on the slate, slanted
f = ImageFont.truetype(r"C:\Windows\Fonts\bahnschrift.ttf", 235)
try: f.set_variation_by_name('Bold')
except Exception: pass
t = Image.new('RGBA', (N, N), (0, 0, 0, 0))
cy = 640
ImageDraw.Draw(t).text((x0 + 40, cy), "SKR", font=f, fill=WHITE, anchor='lm')
t = t.transform(t.size, Image.AFFINE, (1, 0.2, -0.2 * cy, 0, 1, 0), Image.BICUBIC)
img.alpha_composite(t)

# play mark on the right, REC dot
px, py = 770, 640
d.polygon([(px - 50, py - 70), (px - 50, py + 70), (px + 70, py)], fill=YEL)
d.ellipse((x0 + 60, 780, x0 + 120, 840), fill=RED)
# timeline under it: a strip with cut marks
d.rounded_rectangle((x0 + 150, 797, x1 - 60, 823), 13, fill=(70, 70, 90, 255))
d.rounded_rectangle((x0 + 150, 797, x0 + 430, 823), 13, fill=RED)
for cx in (x0 + 290, x0 + 430, x0 + 560):
    d.rectangle((cx - 5, 780, cx + 5, 840), fill=WHITE)

img.save('skr.png')
img.save('skr.ico', sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.resize((48, 48), Image.LANCZOS).resize((192, 192), Image.NEAREST).save('skr48.png')
print('ok')
