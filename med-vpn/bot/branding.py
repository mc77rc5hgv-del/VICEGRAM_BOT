"""MED VPN inline menu artwork and the separate /start photo override."""
import io
import math
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageDraw, ImageFilter


def _wordmark(draw):
    # Geometric MED VPN lettering on a 64 by 80 grid, with no system font dependency.
    letters = {
        "M": [(0,80),(0,0),(17,0),(35,33),(53,0),(70,0),(70,80),(53,80),
              (53,31),(36,60),(34,60),(17,31),(17,80)],
        "E": [(0,0),(56,0),(56,16),(18,16),(18,32),(51,32),(51,47),
              (18,47),(18,64),(57,64),(57,80),(0,80)],
        "V": [(0,0),(20,0),(37,55),(55,0),(74,0),(46,80),(28,80)],
        "N": [(0,80),(0,0),(16,0),(49,47),(49,0),(67,0),(67,80),(51,80),(18,32),(18,80)],
    }
    for ch, x in zip("MEDVPN", (80, 163, 232, 320, 405, 479)):
        color = "#ffffff" if ch in "MED" else "#ff3047"
        if ch in letters:
            draw.polygon([(x+a, 170+b) for a,b in letters[ch]], fill=color)
        else:
            h = 80 if ch == "D" else 56
            draw.rounded_rectangle((x,170,x+65,170+h), radius=h//2, fill=color)
            draw.rectangle((x,170,x+29,169+h), fill=color)
            draw.rounded_rectangle((x+10,186,x+46,170+h-16), radius=16, fill="#0b0b10")
            draw.rectangle((x+17,186,x+28,170+h-16), fill="#0b0b10")
            draw.rectangle((x,170,x+17,250), fill=color)


@lru_cache(maxsize=1)
def welcome_png():
    # Keep the wordmark clear of the wave field, even at mobile thumbnail size.
    w, h = 1200, 420
    image = Image.new("RGB", (w, h), "#0b0b10")
    glow = Image.new("L", (w, h))
    ImageDraw.Draw(glow).ellipse((735, 62, 1155, 394), fill=178)
    image.paste("#bd001e", (0, 0, w, h), glow.filter(ImageFilter.GaussianBlur(105)))
    d = ImageDraw.Draw(image, "RGBA")
    for i in range(38):
        path = []
        for x in range(430, w+3, 3):
            y = 316 + 2.8*i + (x-430)*0.18*math.sin(x/110+i*0.058) - (x-430)*0.24
            path.append((x, round(y)))
        d.line(path, fill=(255, 25, 55, 28+i*3), width=2)
    # Faceted shield with a white pulse line.
    d.polygon([(924,52),(1068,102),(1058,228),(1012,309),(924,372),
               (836,309),(790,228),(780,102)], fill="#ff5363")
    d.polygon([(924,61),(1059,108),(1049,226),(1006,302),(924,362),
               (842,302),(799,226),(789,108)], fill="#e20025")
    d.polygon([(924,61),(924,362),(842,302),(799,226),(789,108)], fill="#ff203c")
    d.polygon([(924,89),(1032,127),(1024,215),(987,284),(924,330),
               (861,284),(824,215),(816,127)], fill="#120b11")
    d.line([(836,209),(874,209),(905,149),(938,257),(965,200),(1012,200)],
           fill="white", width=13, joint="curve")
    _wordmark(d)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _photo_path(db_path, bot_id, section):
    # Telegram file IDs are scoped to a bot. Keep them outside the checkout.
    return Path(db_path).with_suffix(f".{bot_id}.{section}")


def saved_photo(db_path, bot_id, *, section="welcome"):
    try:
        return _photo_path(db_path, bot_id, section).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def save_photo(db_path, bot_id, file_id, *, section="welcome"):
    path = _photo_path(db_path, bot_id, section)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        tmp.write(file_id)
    Path(tmp.name).replace(path)
