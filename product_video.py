"""Product review video: webpage scroll ki jagah slides (परिचय, स्पेक्स, फ़ायदे-कमियाँ, कीमत),
caption, dheema sangeet aur YouTube chapters. Saara data site ke data/products.json se.
"""
import json
import math
import os
import re
import shutil
import subprocess
import wave
from io import BytesIO
from pathlib import Path

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

from auto_article import PRODUCTS_URL
from title_doctor import numbers

ROOT = Path(__file__).resolve().parent
FONT = str(ROOT / "assets/fonts/Poppins-Bold.ttf")
MUSIC_FILE = ROOT / "assets/music.mp3"   # ho to yahi bajega, warna khud bani dheemi dhun
W, H = 1920, 1080
BG, CARD, DARK = (15, 23, 42), (30, 41, 59), (3, 7, 18)
YELLOW, WHITE, GREY = (250, 204, 21), (248, 250, 252), (148, 163, 184)
GREEN, RED = (74, 222, 128), (248, 113, 113)
SECTIONS = (("intro", "परिचय"), ("specs", "स्पेक्स"), ("pros_cons", "फ़ायदे-कमियाँ"), ("price", "कीमत"))
MIN_CHAPTER = 10  # YouTube: har chapter kam se kam 10 second


# ---------- data ----------
def find_product(url, products=None):
    """Article URL ka product (products.json se); site ka product na ho to None."""
    match = re.search(r"bgtechlab\.github\.io/bgtech/products/([^/?#]+)", url or "")
    if not match:
        return None
    try:
        if products is None:
            r = requests.get(PRODUCTS_URL, timeout=30)
            r.raise_for_status()
            products = r.json()
        found = next((p for p in products if p.get("id") == match.group(1)), None)
    except Exception as e:
        print(f"⚠️ products.json nahi mila: {e}")
        return None
    return found if found and found.get("specs") and not found.get("guide") else None


def short_name(product, limit=60):
    """Poora naam; bahut lamba ho to shabd ke beech se nahi katta."""
    name = " ".join((product.get("short_name") or product.get("title") or "").split())
    if len(name) <= limit:
        return name
    return name[:limit + 1].rsplit(" ", 1)[0].rstrip(" -,(&")


def page_specs(product):
    specs = {k: v for k, v in product["specs"].items() if k.lower() != "price"}
    if product.get("price"):
        specs["price"] = product["price"]
    return specs


def prompt_extra(product):
    """AI prompt me judne wala hissa: 4 section wali script aur slide ka Hindi text."""
    data = {k: product.get(k) for k in ("specs", "pros", "cons", "price")}
    return f"""

VERIFIED PRODUCT DATA (use only these facts and numbers):
{json.dumps(data, ensure_ascii=False)}
If price is empty, never mention any price.

ADD TWO MORE KEYS TO THE SAME JSON:
  "sections": {{"intro": "...", "specs": "...", "pros_cons": "...", "price": "price and verdict"}}
     video_script split into these four parts, in this order, pure Devanagari Hindi, each at least 60 words.
     Joined together they are the whole video_script.
  "slides": {{"specs": [{{"label": "short Hindi label", "value": "very short value"}}] (max 6),
             "pros": ["short Devanagari line"] (max 4), "cons": ["short Devanagari line"] (max 3)}}
"""


def _clean(text):
    """Jo nishaan font me nahi (emoji waghera) unhe hatao."""
    text = re.sub(r"[^\x20-\x7e\u0900-\u097f\u2013\u2014\u2018\u2019\u201c\u201d\u2022\u20b9\u200c\u200d]", " ", str(text or ""))
    return " ".join(text.split())


def slide_data(product, ai_data):
    """AI ka Hindi slide text; jis line me data se bahar ka ank ho wo nahi. Kuch na bache to asli data."""
    allowed = numbers(json.dumps(product, ensure_ascii=False))
    ai = (ai_data or {}).get("slides")
    ai = ai if isinstance(ai, dict) else {}

    def ok(text):
        return bool(_clean(text)) and numbers(text) <= allowed

    def lines(key, limit):
        raw = ai.get(key) if isinstance(ai.get(key), list) else []
        good = [_clean(x) for x in raw if isinstance(x, str) and ok(x)]
        return (good or [_clean(x) for x in product.get(key) or []])[:limit]

    raw = ai.get("specs") if isinstance(ai.get("specs"), list) else []
    specs = [(_clean(s.get("label")), _clean(s.get("value"))) for s in raw
             if isinstance(s, dict) and ok(s.get("label")) and ok(s.get("value"))]
    if not specs:
        specs = [(_clean(k), _clean(v)) for k, v in page_specs(product).items() if k != "price"]
    return {"specs": specs[:6], "pros": lines("pros", 4), "cons": lines("cons", 3)}


def sections(ai_data):
    """[(key, text)] charon section; AI ne na diye hon to script ko hisson me baanto (bina chapters)."""
    raw = (ai_data or {}).get("sections")
    if isinstance(raw, dict) and all(isinstance(raw.get(k), str) and raw[k].strip() for k, _ in SECTIONS):
        return [(k, raw[k].strip()) for k, _ in SECTIONS], True
    words = str((ai_data or {}).get("video_script", "")).split()
    cuts = [0, round(len(words) * .15), round(len(words) * .45), round(len(words) * .8), len(words)]
    return [(k, " ".join(words[cuts[i]:cuts[i + 1]])) for i, (k, _) in enumerate(SECTIONS)], False


def section_times(parts, duration):
    """Har section ka (shuru, lambai), text ki lambai ke hisaab se."""
    total = sum(len(t) for _, t in parts) or 1
    start, out = 0.0, []
    for _, text in parts:
        length = duration * len(text) / total
        out.append((start, length))
        start += length
    return out


def chapters(parts, duration):
    times = section_times(parts, duration)
    if any(length < MIN_CHAPTER for _, length in times):
        return ""
    return "\n".join(f"{int(s) // 60}:{int(s) % 60:02d} {title}" for (s, _), (_, title) in zip(times, SECTIONS))


def description(product, base, chapter_text):
    """Kharidne ka link aur chapters sabse upar."""
    top = []
    if product.get("buy_url"):
        top.append(f"🛒 ताज़ा कीमत और खरीदने का लिंक: {product['buy_url']}\n"
                   "(यह affiliate लिंक हो सकता है; खरीद पर चैनल को कमीशन मिल सकता है।)")
    if chapter_text:
        top.append(chapter_text)
    return "\n\n".join(top + [base])


# ---------- drawing ----------
def _font(size):
    return ImageFont.truetype(FONT, size)


def _wrap(draw, text, font, width):
    out, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=font) > width:
            out.append(line)
            line = word
        else:
            line = trial
    return out + ([line] if line else [])


def _fit(draw, text, width, height, size, smallest=22):
    """Box me aane wala sabse bada font; phir bhi na aaye to aakhri line par '…'."""
    while True:
        font = _font(size)
        lines = _wrap(draw, text, font, width)
        step = int(size * 1.45)
        if len(lines) * step <= height and all(draw.textlength(x, font=font) <= width for x in lines):
            return font, lines, step
        if size <= smallest:
            lines = lines[:max(1, height // step)]
            last = lines[-1] + "…"
            while len(last) > 1 and draw.textlength(last, font=font) > width:
                last = last[:-2] + "…"
            return font, lines[:-1] + [last], step
        size -= 4


def _text(draw, x, y, width, height, text, size, color):
    font, lines, step = _fit(draw, text, width, height, size)
    for line in lines:
        draw.text((x, y), line, font=font, fill=color)
        y += step
    return y


def _base(index, name):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((80, 42), "TechGlow India", font=_font(40), fill=YELLOW)
    font, lines, _ = _fit(d, name, 1100, 50, 32)
    d.text((1840, 48), lines[0], font=font, fill=GREY, anchor="ra")
    for i, (_, title) in enumerate(SECTIONS):
        x, color = 80 + i * 445, YELLOW if i == index else GREY
        d.rounded_rectangle((x, 1035, x + 425, 1045), 5, fill=YELLOW if i == index else CARD)
        d.text((x + 212, 990), title, font=_font(28), fill=color, anchor="ma")
    return img, d


def _photo(img, photo, box):
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, 30, fill=(255, 255, 255))
    width, height = box[2] - box[0] - 60, box[3] - box[1] - 60
    scale = min(width / photo.width, height / photo.height)
    fitted = photo.resize((int(photo.width * scale), int(photo.height * scale)), Image.Resampling.LANCZOS)
    img.paste(fitted, ((box[0] + box[2] - fitted.width) // 2, (box[1] + box[3] - fitted.height) // 2))


def load_photo(product):
    for url in (product.get("images") or []) + [product.get("image")]:
        if not url:
            continue
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            r.raise_for_status()
            return Image.open(BytesIO(r.content)).convert("RGB")
        except Exception as e:
            print(f"ℹ️ Product photo nahi mili: {e}")
    return None


def build_slides(product, data, photo):
    name = _clean(short_name(product))
    slides = []

    # 1. parichay
    img, d = _base(0, name)
    left = 970 if photo else 80
    if photo:
        _photo(img, photo, (80, 140, 880, 830))
    y = _text(d, left, 220, 1840 - left, 450, name, 88, YELLOW)
    d.text((left, max(y + 40, 700)), "स्पेक्स • फ़ायदे-कमियाँ • कीमत", font=_font(42), fill=GREY)
    slides.append(img)

    # 2. specs cards
    img, d = _base(1, name)
    d.text((80, 135), "मुख्य स्पेक्स", font=_font(64), fill=WHITE)
    for i, (label, value) in enumerate(data["specs"]):
        x, y = 80 + (i % 3) * 595, 270 + (i // 3) * 295
        d.rounded_rectangle((x, y, x + 565, y + 265), 28, fill=CARD)
        _text(d, x + 35, y + 25, 495, 55, label, 34, GREY)
        _text(d, x + 35, y + 95, 495, 155, value, 56, YELLOW)
    slides.append(img)

    # 3. fayde - kamiyan
    img, d = _base(2, name)
    for x, head, color, items in ((80, "फ़ायदे", GREEN, data["pros"]), (980, "कमियाँ", RED, data["cons"])):
        d.rounded_rectangle((x, 140, x + 860, 830), 30, fill=CARD, outline=color, width=4)
        d.text((x + 45, 165), head, font=_font(64), fill=color)
        slot = 540 // max(1, len(items))
        for i, item in enumerate(items):
            y = 285 + i * slot
            d.ellipse((x + 45, y + 18, x + 65, y + 38), fill=color)
            _text(d, x + 92, y, 730, slot - 12, item, 38, WHITE)
    slides.append(img)

    # 4. keemat
    img, d = _base(3, name)
    left = 880 if photo else 80
    if photo:
        _photo(img, photo, (80, 140, 780, 830))
    price = _clean(product.get("price"))
    if price:
        d.text((left, 230), "साइट पर दर्ज कीमत", font=_font(46), fill=GREY)
        _text(d, left, 320, 960, 280, price, 180, YELLOW)
        if product.get("date"):
            d.text((left, 590), f"तारीख़ : {_clean(product['date'])}", font=_font(36), fill=WHITE)
        d.text((left, 655), "कीमत बदल सकती है", font=_font(36), fill=WHITE)
    else:
        _text(d, left, 330, 960, 300, "ताज़ा कीमत description के लिंक पर देखें", 72, YELLOW)
    slides.append(img)
    return slides


def caption_chunks(text, words=9):
    all_words = _clean(text).split()
    return [" ".join(all_words[i:i + words]) for i in range(0, len(all_words), words)] or [""]


def add_caption(slide, caption):
    img = slide.copy()
    if caption:
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((160, 855, 1760, 970), 22, fill=DARK, outline=YELLOW, width=3)
        font, lines, step = _fit(d, caption, 1520, 105, 36)
        y = 912 - step * len(lines) / 2
        for line in lines:
            d.text((960, y + step / 2), line, font=font, fill=WHITE, anchor="mm")
            y += step
    return img


# ---------- audio / video ----------
def make_music(path, seconds_per_chord=4.0, rate=44100):
    """Chaar chord ki naram dhun (khud bani, koi copyright nahi); ffmpeg ise loop karta hai."""
    chords = ((261.63, 329.63, 392.00), (220.00, 261.63, 329.63), (174.61, 220.00, 261.63), (196.00, 246.94, 293.66))
    t = np.arange(int(rate * seconds_per_chord)) / rate
    fade = np.clip(np.minimum(t, seconds_per_chord - t) / 0.8, 0, 1)
    parts = [sum(np.sin(2 * math.pi * f * t) + 0.3 * np.sin(math.pi * f * t) for f in c) / 4 * fade for c in chords]
    data = (np.concatenate(parts) * 0.8 * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())


def audio_seconds(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def create_video(product, ai_data, audio_path, output_path, max_seconds=480):
    """Video banao; (True, chapters) ya fail hone par (False, "")."""
    work = Path("temp_slides")
    try:
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        duration = min(audio_seconds(audio_path), max_seconds)
        parts, real_sections = sections(ai_data)
        slides = build_slides(product, slide_data(product, ai_data), load_photo(product))

        listing, frame = [], 0
        for slide, (_, text), (_, length) in zip(slides, parts, section_times(parts, duration)):
            chunks = caption_chunks(text)
            total = sum(len(c) for c in chunks) or 1
            for chunk in chunks:
                seconds = length * (len(chunk) / total if chunk else 1)
                if seconds <= 0:
                    continue
                name = f"f{frame:04d}.png"
                add_caption(slide, chunk).save(work / name, compress_level=1)
                listing.append(f"file '{name}'\nduration {seconds:.3f}")
                frame += 1
        listing.append(f"file 'f{frame - 1:04d}.png'")   # concat demuxer: aakhri frame dobara
        (work / "list.txt").write_text("\n".join(listing), encoding="utf-8")

        music = MUSIC_FILE
        if not music.exists():
            music = work / "music.wav"
            make_music(music)
        subprocess.run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
            "-i", audio_path, "-stream_loop", "-1", "-i", str(music),
            "-filter_complex",
            "[2:a]volume=0.07,aresample=44100[m];[1:a]aresample=44100[v];"
            "[v][m]amix=inputs=2:duration=first:normalize=0[a]",
            "-map", "0:v", "-map", "[a]", "-vf", "fps=24,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
            "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-t", f"{duration:.3f}", "-movflags", "+faststart",
            output_path], capture_output=True, check=True)
        return True, chapters(parts, duration) if real_sections else ""
    except Exception as e:
        detail = getattr(e, "stderr", b"") or b""
        print(f"⚠️ Slide video nahi bana: {e} {detail[-800:]}")
        return False, ""
    finally:
        shutil.rmtree(work, ignore_errors=True)
