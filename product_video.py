"""Product review video: website ka smooth scroll (awaaz ke hisaab se), product photo alag alag
effect ke saath, sound effects, caption, dheema sangeet aur YouTube chapters.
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
FPS = 24
PHOTO_SECONDS = 4.5
EFFECTS = ("zoom_in", "slide", "zoom_out", "tilt")   # har baar photo alag andaaz me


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


def capture_page(url, folder):
    """Poore page ka ek lamba screenshot (dugne bade akshar, bina header) aur har hisse ki jagah."""
    from playwright.sync_api import sync_playwright

    path = folder / "page.png"
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": W // 2, "height": H // 2}, device_scale_factor=2)
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            for y in range(0, page.evaluate("document.body.scrollHeight"), H // 3):
                page.evaluate(f"window.scrollTo(0, {y})")   # lazy images load ho jayein
                page.wait_for_timeout(150)
            page.evaluate("""() => {
                window.scrollTo(0, 0);
                document.querySelectorAll('*').forEach(e => {
                    const pos = getComputedStyle(e).position;
                    if (pos === 'fixed' || pos === 'sticky' || e.tagName === 'HEADER' || e.tagName === 'NAV')
                        e.style.display = 'none';
                });
            }""")
            page.wait_for_timeout(500)
            marks = page.evaluate("""() => {
                const find = re => {
                    const e = [...document.querySelectorAll('h1,h2,h3,h4,p,span,div')].find(x => {
                        const t = (x.innerText || '').trim();
                        return t.length < 60 && re.test(t);
                    });
                    return e ? e.getBoundingClientRect().top + window.scrollY : null;
                };
                return {
                    specs: find(/technical specifications|^specifications/i),
                    pros_cons: find(/what we like|^.{0,3}pros/i),
                    price: find(/best deal price|^current price/i),
                    end: find(/related|similar|you may also|more products/i)
                };
            }""")
            page.screenshot(path=str(path), full_page=True)
        finally:
            browser.close()

    img = Image.open(path).convert("RGB")
    end = int(marks.pop("end") * 2) if marks.get("end") else img.height
    end = max(H, min(end, img.height))
    canvas = Image.new("RGB", (W, end), (255, 255, 255))
    canvas.paste(img.crop((0, 0, min(W, img.width), end)), (0, 0))
    limit = end - H
    targets = {"intro": 0}
    for key in ("specs", "pros_cons", "price"):
        y = marks.get(key)
        # jagah na mile to page ke hisse ke andaze se
        y = int(y * 2) - 90 if y is not None else limit * {"specs": 2, "pros_cons": 1, "price": 0}[key] // 3
        targets[key] = max(0, min(limit, y))
    return canvas, targets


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


def scroll_y(t, parts_times, keys, targets, limit):
    """Har hisse ke shuru me naram scroll us jagah tak, phir dheere dheere neeche."""
    previous = 0.0
    for key, (start, length) in zip(keys, parts_times):
        rest = targets[key]
        drift = min(limit - rest, 45 * length, 450)
        if t < start + length:
            move = min(1.6, length / 3)
            local = t - start
            if local < move:
                x = local / move
                return previous + (rest - previous) * x * x * (3 - 2 * x)
            return rest + drift * (local - move) / max(length - move, 0.1)
        previous = rest + drift
    return previous


def plan_photos(parts_times, count):
    """[(shuru, khatam, photo, effect)]; ek hi photo ho to bhi har baar alag effect."""
    shows = []
    for i, (start, length) in enumerate(parts_times):
        if not count or length < PHOTO_SECONDS + 3:
            continue
        begin = start + (2.0 if i == 0 else (length - PHOTO_SECONDS) / 2)
        shows.append((begin, begin + PHOTO_SECONDS, len(shows) % count, EFFECTS[len(shows) % len(EFFECTS)]))
    return shows


def photo_frame(background, photo, effect, progress):
    """Scroll ko halka andhera karke upar photo wala card; effect ke hisaab se hilta hai."""
    img = background.point(lambda v: v * 2 // 5)
    scale = min(1200 / photo.width, 640 / photo.height)
    ease = 1 - (1 - min(1.0, progress * 4)) ** 3   # pehle ek second me aana
    zoom = {"zoom_in": 0.75 + 0.3 * progress, "zoom_out": 1.1 - 0.25 * progress}.get(effect, 0.92)
    if effect in ("slide", "tilt"):
        zoom *= 1 + 0.06 * progress
    fitted = photo.resize((max(2, int(photo.width * scale * zoom)), max(2, int(photo.height * scale * zoom))),
                          Image.Resampling.BILINEAR)
    card = Image.new("RGBA", (fitted.width + 50, fitted.height + 50), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle((0, 0, card.width - 1, card.height - 1), 30,
                                           fill=(255, 255, 255, 255), outline=YELLOW, width=6)
    card.paste(fitted, (25, 25))
    if effect == "tilt":
        card = card.rotate(9 * (1 - ease) - 4 * progress + 2, resample=Image.Resampling.BICUBIC, expand=True)
    x, y = (W - card.width) // 2, 450 - card.height // 2
    if effect == "slide":
        x += int(W * (1 - ease))
    elif effect == "zoom_out":
        y += int(H * (1 - ease))
    img.paste(card, (x, y), card)
    return img


def caption_overlay(caption):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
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


def _sound(kind, rate):
    """Khud bane sound effects: click, whoosh, ding."""
    rng = np.random.default_rng(1)
    if kind == "click":
        n = int(rate * 0.012)
        tick = np.diff(rng.uniform(-1, 1, n), prepend=0) * np.exp(-np.arange(n) / (rate * 0.002))
        tick /= np.abs(tick).max()
        out = np.zeros(int(rate * 0.12))
        out[:n] = tick * 0.5
        out[int(rate * 0.09):int(rate * 0.09) + n] = tick * 0.3
        return out
    if kind == "whoosh":
        n = int(rate * 0.45)
        x = np.linspace(0, 1, n)
        noise = np.convolve(rng.uniform(-1, 1, n), np.ones(12) / 12, mode="same")
        return noise * np.sin(math.pi * x) ** 2 * 0.45
    t = np.arange(int(rate * 0.9)) / rate   # ding
    return (np.sin(2 * math.pi * 1318.5 * t) + 0.5 * np.sin(2 * math.pi * 1975.5 * t)) * np.exp(-t * 6) * 0.16


def make_effects(path, events, duration, rate=44100):
    """events = [(samay, kaunsi awaaz)]"""
    track = np.zeros(int(rate * duration) + rate * 2)
    for t, kind in events:
        sound = _sound(kind, rate)
        i = max(0, int(t * rate))
        if i + len(sound) <= len(track):
            track[i:i + len(sound)] += sound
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
        page, targets = capture_page(url, work)
        photos = load_photos(product)
        times = section_times(parts, duration)
        keys = [key for key, _ in parts]
        shows = plan_photos(times, len(photos))
        captions = caption_times(parts, duration)

        events = [(start, "whoosh") for start, _ in times[1:]] + [(times[-1][0] + 0.4, "ding")]
        for begin, end, _, _ in shows:
            events += [(begin, "whoosh"), (begin + 0.25, "click"), (end - 0.2, "whoosh")]
        effects = work / "effects.wav"
        make_effects(effects, events, duration)
        music = MUSIC_FILE
        if not music.exists():
            music = work / "music.wav"
            make_music(music)

        log = work / "ffmpeg.log"
        with log.open("wb") as err:
            encoder = subprocess.Popen([
                "ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                "-i", audio_path, "-stream_loop", "-1", "-i", str(music), "-i", str(effects),
                "-filter_complex",
                "[2:a]volume=0.07,aresample=44100[m];[1:a]aresample=44100[v];"
                "[v][m][3:a]amix=inputs=3:duration=first:normalize=0[a]",
                "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-t", f"{duration:.3f}",
                "-movflags", "+faststart", output_path], stdin=subprocess.PIPE, stderr=err)
            caption, overlay, index = None, None, 0
            limit = page.height - H
            try:
                for n in range(math.ceil(duration * FPS)):
                    t = n / FPS
                    y = max(0, min(limit, int(scroll_y(t, times, keys, targets, limit))))
                    frame = page.crop((0, y, W, y + H))
                    for begin, end, photo, effect in shows:
                        if begin <= t < end:
                            frame = photo_frame(frame, photos[photo], effect, (t - begin) / (end - begin))
                    while index + 1 < len(captions) and captions[index + 1][0] <= t:
                        index += 1
                    if captions[index][1] != caption:
                        caption = captions[index][1]
                        overlay = caption_overlay(caption)
                    frame.paste(overlay, (0, 0), overlay)
                    encoder.stdin.write(frame.tobytes())
                encoder.stdin.close()
            except BrokenPipeError:
                pass
            if encoder.wait() != 0:
                raise RuntimeError(log.read_text(errors="replace")[-800:])
        return True, chapters(parts, duration) if real_sections else ""
    except Exception as e:
        print(f"⚠️ Scroll video nahi bana: {e}")
        return False, ""
    finally:
        shutil.rmtree(work, ignore_errors=True)
