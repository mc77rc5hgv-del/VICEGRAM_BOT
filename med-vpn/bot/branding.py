"""Small generated brand header, served from memory."""
import io
from pathlib import Path
from tempfile import NamedTemporaryFile
from functools import lru_cache
from PIL import Image,ImageDraw,ImageFont
def font(size,bold=False):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans"+("-Bold" if bold else "")+".ttf",
                 "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"):
        try: return ImageFont.truetype(path,size)
        except OSError: pass
    return ImageFont.load_default()
@lru_cache(maxsize=1)
def welcome_png():
    image=Image.new("RGB",(1200,420)); d=ImageDraw.Draw(image)
    for y in range(420):
        t=y/419
        d.line((0,y,1200,y),fill=(int(13+3*t),int(23+17*t),int(48+32*t)))
    d.ellipse((840,-210,1410,360),outline="#16475a",width=2)
    d.ellipse((910,-140,1340,290),outline="#206477",width=2)
    d.rounded_rectangle((62,54,258,250),radius=48,fill="#123849")
    shield=[(160,88),(219,109),(211,173),(160,220),(109,173),(101,109)]
    d.line(shield+[shield[0]],fill="#44e1d0",width=7,joint="curve")
    d.line([(130,151),(151,174),(190,129)],fill="white",width=9,joint="curve")
    d.text((300,70),"MED VPN",font=font(78,True),fill="white")
    d.text((305,176),"YOUR CONNECTION. SIMPLIFIED.",font=font(23),fill="#8ddfd8")
    d.line((64,296,1136,296),fill="#235064",width=2)
    for x,label in [(66,"01 CONNECT"),(450,"02 MANAGE"),(850,"03 SUPPORT")]:
        d.text((x,335),label,font=font(22),fill="#c2d5e0")
    output=io.BytesIO(); image.save(output,format="PNG",optimize=True)
    return output.getvalue()


def _photo_path(db_path, bot_id):
    # Telegram file IDs are scoped to a bot. Keep them outside the checkout.
    return Path(db_path).with_suffix(f".{bot_id}.welcome")


def saved_photo(db_path, bot_id):
    try:
        return _photo_path(db_path, bot_id).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def save_photo(db_path, bot_id, file_id):
    path = _photo_path(db_path, bot_id)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        tmp.write(file_id)
    Path(tmp.name).replace(path)
