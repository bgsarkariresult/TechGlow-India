"""Product review video: website ke screenshot wali slides, beech beech me product photo,
har slide badalne par mouse click, caption, dheema sangeet aur YouTube chapters.
"""
import json
import math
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

ROOT = Path(__file__).resolve().parent
FONT = str(ROOT / "assets/fonts/Poppins-Bold.ttf")
MUSIC_FILE = ROOT / "assets/music.mp3"   # ho to yahi bajega, warna khud bani dheemi dhun
W, H = 1920, 1080
BG, CARD, DARK = (15, 23, 42), (30, 41, 59), (3, 7, 18)
YELLOW, WHITE, GREY = (250, 204, 21), (248, 250, 252), (148, 163, 184)
GREEN, RED = (74, 222, 128), (248, 113, 113)
SECTIONS = (("intro", "परिचय"), ("specs", "स्पेक्स"), ("pros_cons", "फ़ायदे-कमियाँ"), ("price", "कीमत"))
MIN_CHAPTER = 10  # YouTube: har chapter kam se kam 10 second
SLIDE_SECONDS = 6.0   # ek slide kitni der
PHOTO_EVERY = 3       # har teesri slide product photo
MAX_SHOTS = 14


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

ADD ONE MORE KEY TO THE SAME JSON:
  "sections": {{"intro": "...", "specs": "...", "pros_cons": "...", "price": "price and verdict"}}
     video_script split into these four parts, in this order, pure Devanagari Hindi, each at least 60 words.
     Joined together they are the whole video_script.
"""


def _clean(text):
    """Jo nishaan font me nahi (emoji waghera) unhe hatao."""
    text = re.sub(r"[^\x20-\x7e\u0900-\u097f\u2013\u2014\u2018\u2019\u201c\u201d\u2022\u20b9\u200c\u200d]", " ", str(text or ""))
    return " ".join(text.split())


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


# ---------- slides ----------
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


def take_screenshots(url, folder):
    """Product page ke upar se neeche tak screenshot (related products wale hisse se pehle tak)."""
    from playwright.sync_api import sync_playwright

    paths = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": W, "height": H})
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            page.evaluate("document.body.style.zoom = '1.7'")
            page.wait_for_timeout(1500)
            end = page.evaluate("""() => {
                const h = [...document.querySelectorAll('h2,h3,h4')]
                    .find(e => /related|similar|you may also|more products/i.test(e.innerText));
                return h ? h.getBoundingClientRect().top + window.scrollY
                         : document.documentElement.scrollHeight;
            }""")
            last = max(0, int(end) - H)
            count = min(MAX_SHOTS, last // int(H * 0.75) + 2) if last else 1
            for i in range(count):
                page.evaluate(f"window.scrollTo(0, {last * i // max(1, count - 1)})")
                page.wait_for_timeout(700)   # lazy images load ho jayein
                path = folder / f"shot_{i:02d}.png"
                page.screenshot(path=str(path))
                paths.append(path)
        finally:
            browser.close()
    return paths


def load_photos(product, limit=5):
    photos, seen = [], set()
    for url in (product.get("images") or []) + [product.get("image")]:
        if not url or url in seen or len(photos) >= limit:
            continue
        seen.add(url)
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            r.raise_for_status()
            photos.append(Image.open(BytesIO(r.content)).convert("RGB"))
        except Exception as e:
            print(f"ℹ️ Product photo nahi mili: {e}")
    return photos


def photo_slide(photo):
    img = Image.new("RGB", (W, H), BG)
    ImageDraw.Draw(img).rounded_rectangle((260, 60, 1660, 830), 30, fill=(255, 255, 255))
    scale = min(1340 / photo.width, 720 / photo.height)
    fitted = photo.resize((int(photo.width * scale), int(photo.height * scale)), Image.Resampling.LANCZOS)
    img.paste(fitted, ((W - fitted.width) // 2, 445 - fitted.height // 2))
    return img


def plan_slides(duration, shots, photos):
    """[(shuru, kaunsi image)]; screenshot upar se neeche ke kram me, har teesri slide photo."""
    count = max(1, round(duration / SLIDE_SECONDS))
    is_photo = [bool(photos) and i % PHOTO_EVERY == PHOTO_EVERY - 1 for i in range(count)]
    shot_slots, shot_no, photo_no, plan = is_photo.count(False), 0, 0, []
    for i, use_photo in enumerate(is_photo):
        if use_photo:
            key = ("photo", photo_no % len(photos))
            photo_no += 1
        else:
            key = ("shot", shot_no * len(shots) // shot_slots)
            shot_no += 1
        if not plan or plan[-1][1] != key:
            plan.append((duration * i / count, key))
    return plan


def add_caption(slide, caption):
    img = slide.copy()
    if caption:
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((160, 900, 1760, 1035), 22, fill=DARK, outline=YELLOW, width=3)
        size = 40
        while True:
            font = _font(size)
            lines = _wrap(d, caption, font, 1520)
            if len(lines) <= 2 or size <= 24:
                break
            size -= 4
        step = int(size * 1.45)
        y = 967 - step * len(lines[:2]) / 2
        for line in lines[:2]:
            d.text((960, y + step / 2), line, font=font, fill=WHITE, anchor="mm")
            y += step
    return img


def caption_chunks(text, words=9):
    all_words = _clean(text).split()
    return [" ".join(all_words[i:i + words]) for i in range(0, len(all_words), words)] or [""]


def caption_times(parts, duration):
    """[(shuru, caption)] poore video ke liye."""
    out = []
    for (_, text), (start, length) in zip(parts, section_times(parts, duration)):
        chunks = caption_chunks(text)
        total = sum(len(c) for c in chunks) or 1
        for chunk in chunks:
            out.append((start, chunk))
            start += length * len(chunk) / total
    return out


# ---------- audio / video ----------
def _write_wav(path, samples, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def make_clicks(path, times, duration, rate=44100):
    """Har slide badalne ke samay mouse click (dabana + chhodna)."""
    n = int(rate * 0.012)
    noise = np.random.default_rng(1).uniform(-1, 1, n)
    tick = np.diff(noise, prepend=0) * np.exp(-np.arange(n) / (rate * 0.002))
    tick /= np.abs(tick).max()
    track = np.zeros(int(rate * duration) + rate)
    for t in times:
        for offset, level in ((0.0, 0.5), (0.09, 0.3)):
            i = int((t + offset) * rate)
            track[i:i + n] += tick * level
    _write_wav(path, track, rate)


def make_music(path, seconds_per_chord=4.0, rate=44100):
    """Chaar chord ki naram dhun (khud bani, koi copyright nahi); ffmpeg ise loop karta hai."""
    chords = ((261.63, 329.63, 392.00), (220.00, 261.63, 329.63), (174.61, 220.00, 261.63), (196.00, 246.94, 293.66))
    t = np.arange(int(rate * seconds_per_chord)) / rate
    fade = np.clip(np.minimum(t, seconds_per_chord - t) / 0.8, 0, 1)
    parts = [sum(np.sin(2 * math.pi * f * t) + 0.3 * np.sin(math.pi * f * t) for f in c) / 4 * fade for c in chords]
    _write_wav(path, np.concatenate(parts) * 0.8, rate)


def audio_seconds(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def create_video(product, url, ai_data, audio_path, output_path, max_seconds=480):
    """Video banao; (True, chapters) ya fail hone par (False, "")."""
    work = Path("temp_slides")
    try:
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        duration = min(audio_seconds(audio_path), max_seconds)
        parts, real_sections = sections(ai_data)
        shots = take_screenshots(url, work)
        if not shots:
            raise RuntimeError("Website ka screenshot nahi bana")
        photos = load_photos(product)
        slides = plan_slides(duration, shots, photos)
        captions = caption_times(parts, duration)

        def base(key):
            kind, index = key
            if kind == "photo":
                return photo_slide(photos[index])
            return Image.open(shots[index]).convert("RGB")

        # har slide ya caption badalne par naya frame
        cuts = sorted({round(t, 3) for t, _ in slides + captions if t < duration} | {round(duration, 3)})
        listing, current = [], (None, None)
        for frame, (start, end) in enumerate(zip(cuts, cuts[1:])):
            key = [k for t, k in slides if t <= start + 0.001][-1]
            caption = [c for t, c in captions if t <= start + 0.001][-1]
            if key != current[0]:
                current = (key, base(key))
            name = f"f{frame:04d}.png"
            add_caption(current[1], caption).save(work / name, compress_level=1)
            listing.append(f"file '{name}'\nduration {end - start:.3f}")
        listing.append(f"file '{name}'")   # concat demuxer: aakhri frame dobara
        (work / "list.txt").write_text("\n".join(listing), encoding="utf-8")

        clicks = work / "clicks.wav"
        make_clicks(clicks, [t for t, _ in slides[1:]], duration)

        music = MUSIC_FILE
        if not music.exists():
            music = work / "music.wav"
            make_music(music)
        subprocess.run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
            "-i", audio_path, "-stream_loop", "-1", "-i", str(music), "-i", str(clicks),
            "-filter_complex",
            "[2:a]volume=0.07,aresample=44100[m];[1:a]aresample=44100[v];"
            "[v][m][3:a]amix=inputs=3:duration=first:normalize=0[a]",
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
