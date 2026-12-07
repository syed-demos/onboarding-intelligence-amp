"""Specimen identity cards and passports for the fictional Republic of Demoland.

Every image says SPECIMEN. The layouts are original and do not copy any real
government document. Passports carry a machine-readable zone with valid check
digits (ICAO 9303). Identity cards use a 15-digit number in the
999-YYYY-NNNNNNN-C pattern with a Luhn check digit; 999 is not a prefix any
country issues. Each card prints a synthetic portrait from data/faces.
"""

import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
FONT_DIR = ROOT / "data" / "fonts"
FACE_DIR = ROOT / "data" / "faces"
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
ID_PREFIX = "999"
NAVY = (11, 31, 58)
INK = (16, 36, 66)
# How the applicant photographed the document. clean is a flat scan.
QUALITIES = ("clean", "photo", "rotated", "blurry", "glare", "obscured")


def identities() -> list:
    """The synthetic identities in data/faces/faces.json: id, gender (F or M) and region."""
    return json.loads((FACE_DIR / "faces.json").read_text())


def display_date(iso: str) -> str:
    year, month, day = iso.split("-")
    return f"{int(day):02d} {MONTHS[int(month) - 1]} {year}"


def check_digit(field: str) -> str:
    weights = (7, 3, 1)
    total = 0
    for i, ch in enumerate(field):
        if ch.isdigit():
            value = int(ch)
        elif "A" <= ch <= "Z":
            value = ord(ch) - ord("A") + 10
        else:
            value = 0
        total += value * weights[i % 3]
    return str(total % 10)


def luhn_digit(digits: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        value = int(ch)
        if i % 2 == 0:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return str((10 - total % 10) % 10)


def id_number(birth_year: int, serial: int) -> str:
    """Digits only. format_id_number() adds the hyphens printed on the card."""
    body = f"{ID_PREFIX}{birth_year:04d}{serial:07d}"
    return body + luhn_digit(body)


def format_id_number(digits: str) -> str:
    if len(digits) != 15:
        return digits
    return f"{digits[0:3]}-{digits[3:7]}-{digits[7:14]}-{digits[14]}"


def mrz_td3(surname: str, given: str, number: str, nationality: str, dob: str, sex: str, expiry: str):
    """Two 44-character TD3 lines. dob and expiry are YYMMDD."""

    def field(text: str, width: int) -> str:
        chars = "".join(ch for ch in text.upper() if ch.isalnum() or ch == "<")
        return (chars + "<" * width)[:width]

    name = field(f"{surname}<<{given.replace(' ', '<')}", 39)
    line1 = "P<" + field(nationality, 3) + name
    number = field(number, 9)
    personal = "<" * 14
    num_cd = check_digit(number)
    dob_cd = check_digit(dob)
    exp_cd = check_digit(expiry)
    pers_cd = check_digit(personal)
    body = number + num_cd + field(nationality, 3) + dob + dob_cd + sex + expiry + exp_cd + personal + pers_cd
    composite = check_digit(number + num_cd + dob + dob_cd + expiry + exp_cd + personal + pers_cd)
    line2 = body + composite
    if len(line1) != 44 or len(line2) != 44:
        raise ValueError(f"MRZ must be 44 characters, got {len(line1)} and {len(line2)}")
    return line1, line2


def render(person: dict, dest: Path, quality: str = "clean", seed: int = 0) -> Path:
    """person needs full_name, dob, doc_type, doc_number, doc_expiry and portrait; sex is F or M."""
    card = _card(person)
    image = card if quality == "clean" else _photograph(card, quality, random.Random(seed))
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, "PNG")
    return dest


def make_selfie(identity: str, dest: Path, seed: int) -> Path:
    """A camera capture from the identity's independent selfie, never from the document portrait.

    Each use gets its own crop, light and tilt, so two applications never share
    the same image file.
    """
    rng = random.Random(seed)
    source = Image.open(FACE_DIR / f"{identity}-selfie.jpg").convert("RGB")
    source = source.rotate(rng.uniform(-3, 3), resample=Image.BICUBIC, expand=False)
    w, h = source.size
    # A 3 degree tilt leaves empty corners up to ~7% of the width and ~4% of the height.
    mx, my = 0.09, 0.055
    dx, dy = rng.uniform(0, 0.04), rng.uniform(0, 0.03)
    crop = source.crop((int(w * (mx - 0.02 + dx)), int(h * (my - 0.015 + dy)),
                        int(w * (1 - mx - 0.02 + dx)), int(h * (1 - my - 0.015 + dy))))
    crop = ImageEnhance.Brightness(crop).enhance(rng.uniform(0.9, 1.1))
    crop = ImageEnhance.Contrast(crop).enhance(rng.uniform(0.94, 1.08))
    crop = ImageEnhance.Color(crop).enhance(rng.uniform(0.9, 1.1))
    crop = ImageOps.fit(crop, (720, 960), Image.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    crop.save(dest, "JPEG", quality=86)
    return dest


def _font(name: str, size: int):
    return ImageFont.truetype(str(FONT_DIR / name), size)


def _card(person: dict) -> Image.Image:
    width, height = 1200, 780
    passport = person["doc_type"] == "passport"
    image = Image.new("RGB", (width, height), (247, 248, 245))
    draw = ImageDraw.Draw(image)
    regular = _font("DejaVuSans.ttf", 32)
    small = _font("DejaVuSans.ttf", 20)
    tiny = _font("DejaVuSans.ttf", 16)
    bold = _font("DejaVuSans-Bold.ttf", 38)
    mono = _font("DejaVuSansMono.ttf", 22)
    watermark = _font("DejaVuSans-Bold.ttf", 92)

    tint = (226, 236, 244) if passport else (228, 240, 234)
    for i in range(0, height, 6):
        shade = tuple(int(247 - (247 - c) * (i / height) * 0.9) for c in tint)
        draw.line((0, i, width, i), fill=shade, width=6)
    for k in range(14):
        points = [(x, 420 + 140 * math.sin(x / (90 + k * 7) + k) * math.cos(x / 400 + k / 3)) for x in range(0, width, 8)]
        draw.line(points, fill=(214, 226, 236) if passport else (214, 232, 222), width=1)
    _crest(draw, (1040, 470), 120, (210, 222, 234) if passport else (208, 228, 216))
    draw.text((420, 300), "SPECIMEN", font=watermark, fill=(232, 234, 236))

    draw.rectangle((0, 0, width, 118), fill=NAVY)
    draw.rectangle((0, 118, width, 124), fill=(200, 161, 90))
    _crest(draw, (78, 59), 36, (200, 161, 90))
    draw.text((132, 22), "REPUBLIC OF DEMOLAND", font=bold, fill="white")
    draw.text((134, 74), "PASSPORT" if passport else "IDENTITY CARD", font=small, fill=(214, 196, 150))
    draw.text((930, 44), "SPECIMEN", font=bold, fill=(230, 120, 60))

    portrait = Image.open(FACE_DIR / person["portrait"]).convert("RGB")
    portrait = ImageOps.fit(portrait, (250, 340), Image.LANCZOS)
    draw.rectangle((42, 146, 304, 498), fill="white", outline=(170, 182, 196), width=2)
    image.paste(portrait, (48, 152))
    ghost = ImageOps.grayscale(portrait).resize((84, 114)).convert("RGB")
    ghost = Image.blend(Image.new("RGB", ghost.size, (240, 242, 240)), ghost, 0.28)
    image.paste(ghost, (1070, 600))
    if not passport:
        draw.rounded_rectangle((60, 530, 160, 606), radius=12, fill=(214, 182, 112), outline=(170, 136, 70), width=2)
        for x in (93, 127):
            draw.line((x, 534, x, 602), fill=(170, 136, 70), width=2)
        draw.line((64, 568, 156, 568), fill=(170, 136, 70), width=2)

    # Hyphens survive OCR more reliably than spaces, and the reader turns them back into spaces.
    name = person["full_name"].upper().replace(" ", "-")
    if passport:
        rows = [
            ("FULL NAME", name),
            ("DATE OF BIRTH", display_date(person["dob"])),
            ("DOCUMENT NUMBER", person["doc_number"]),
            ("DATE OF EXPIRY", display_date(person["doc_expiry"])),
            ("NATIONALITY", "DEMOLAND"),
        ]
    else:
        rows = [
            ("ID NUMBER", format_id_number(person["doc_number"])),
            ("FULL NAME", name),
            ("DATE OF BIRTH", display_date(person["dob"])),
            ("NATIONALITY", "DEMOLAND"),
            ("DATE OF EXPIRY", display_date(person["doc_expiry"])),
        ]
    y = 160
    for label, value in rows:
        draw.text((340, y), f"{label}:  {value}", font=regular, fill=INK)
        y += 72
    draw.text((340, y + 4), f"SEX  {person.get('sex', 'M')}", font=small, fill=(90, 104, 122))

    draw.text((340, height - 196), "SPECIMEN — NOT A REAL DOCUMENT · SYNTHETIC DEMONSTRATION", font=tiny,
              fill=(130, 140, 150))
    if passport:
        draw.rectangle((0, height - 120, width, height), fill=(252, 252, 250))
        surname, given = _split(person["full_name"])
        dob = person["dob"][2:4] + person["dob"][5:7] + person["dob"][8:10]
        expiry = person["doc_expiry"][2:4] + person["doc_expiry"][5:7] + person["doc_expiry"][8:10]
        line1, line2 = mrz_td3(surname, given, person["doc_number"], "DML", dob, person.get("sex", "M"), expiry)
        draw.text((40, height - 100), line1, font=mono, fill="black")
        draw.text((40, height - 60), line2, font=mono, fill="black")
    else:
        draw.line((340, height - 120, 700, height - 120), fill=(150, 160, 170), width=1)
        draw.text((340, height - 112), "HOLDER'S SIGNATURE", font=tiny, fill=(130, 140, 150))
    draw.rounded_rectangle((1, 1, width - 2, height - 2), radius=26, outline=(190, 198, 206), width=3)
    return image


def _crest(draw: ImageDraw.ImageDraw, centre: tuple, radius: int, colour: tuple) -> None:
    x, y = centre
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=colour, width=3)
    draw.ellipse((x - radius * 0.72, y - radius * 0.72, x + radius * 0.72, y + radius * 0.72), outline=colour, width=2)
    star = []
    for i in range(10):
        r = radius * (0.5 if i % 2 == 0 else 0.22)
        angle = math.pi / 2 + i * math.pi / 5
        star.append((x + r * math.cos(angle), y - r * math.sin(angle)))
    draw.polygon(star, fill=colour)


def _photograph(card: Image.Image, quality: str, rng: random.Random) -> Image.Image:
    """The card photographed on a desk: a surface, a shadow and the given flaw."""
    surface = rng.choice([(92, 74, 58), (120, 124, 128), (60, 64, 70), (176, 168, 156)])
    canvas = Image.new("RGB", (1440, 1020), surface)
    noise = Image.effect_noise((1440, 1020), 18).convert("RGB")
    canvas = Image.blend(canvas, noise, 0.06)
    angle = rng.uniform(5, 8) * rng.choice([-1, 1]) if quality == "rotated" else rng.uniform(-2, 2)
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, card.width - 1, card.height - 1), radius=26, fill=255)
    shadow = Image.new("L", card.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle((0, 0, card.width - 1, card.height - 1), radius=26, fill=150)
    shadow = shadow.rotate(angle, expand=True, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(18))
    rotated = card.rotate(angle, expand=True, resample=Image.BICUBIC)
    mask = mask.rotate(angle, expand=True, resample=Image.BICUBIC)
    x, y = (canvas.width - rotated.width) // 2, (canvas.height - rotated.height) // 2
    canvas.paste((20, 20, 20), (x + 14, y + 18), shadow)
    canvas.paste(rotated, (x, y), mask)
    canvas = ImageEnhance.Brightness(canvas).enhance(rng.uniform(0.92, 1.06))
    if quality == "blurry":
        canvas = canvas.filter(ImageFilter.GaussianBlur(rng.uniform(3.8, 4.6)))
    elif quality == "glare":
        glare = Image.new("L", canvas.size, 0)
        gx, gy = rng.randint(640, 760), rng.randint(400, 480)
        ImageDraw.Draw(glare).ellipse((gx - 330, gy - 170, gx + 330, gy + 170), fill=252)
        canvas.paste((255, 255, 252), (0, 0), glare.filter(ImageFilter.GaussianBlur(30)))
    elif quality == "obscured":
        thumb = Image.new("L", canvas.size, 0)
        tx = rng.randint(620, 900)
        ImageDraw.Draw(thumb).rounded_rectangle((tx, 330, tx + 170, 1100), radius=85, fill=255)
        canvas.paste((198, 150, 122), (0, 0), thumb.filter(ImageFilter.GaussianBlur(6)))
    return canvas


def _split(full_name: str):
    parts = full_name.upper().split()
    if len(parts) == 1:
        return parts[0], parts[0]
    return parts[-1], " ".join(parts[:-1])
