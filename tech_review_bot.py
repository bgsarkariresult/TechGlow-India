import os
import re
import json
import time
import asyncio
import requests
import subprocess
import numpy as np
from bs4 import BeautifulSoup
import edge_tts
from gtts import gTTS
from PIL import Image, ImageDraw, ImageFont
from urllib.parse import urljoin
from thumbnail_gen import generate_youtube_thumbnail
import kokoro_voice
import yt_schedule
import auto_article
import stock_manager
import product_video

# PATCH: Fix moviepy ANTIALIAS issue
if not hasattr(Image, 'ANTIALIAS'):
    Image.ANTIALIAS = Image.Resampling.LANCZOS

from moviepy.editor import ImageClip, AudioFileClip, VideoFileClip, CompositeVideoClip
from playwright.sync_api import sync_playwright

# Google API Imports
from google_auth_oauthlib.flow import InstalledAppFlow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ==========================================
# CONFIGURATION
# ==========================================
GEMINI_API_KEYS = [
    os.getenv("GEMINI_API_KEY_1", "").strip(),
    os.getenv("GEMINI_API_KEY_2", "").strip(),
    os.getenv("GEMINI_API_KEY_3", "").strip(),
]
GEMINI_API_KEYS = [k for k in GEMINI_API_KEYS if k]  # sirf khali nahi wale keys

if not GEMINI_API_KEYS:
    print("⚠️ Warning: Koi bhi GEMINI_API_KEY_1/2/3 nahi mila. GitHub Secrets check karo!")

GEMINI_MODELS = [m.strip() for m in (os.getenv("GEMINI_MODELS") or "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash").split(",") if m.strip()]

# Har key ke liye seedha Google ka official client (g4f nahi — g4f ab paid "cake credits" maangta hai)
GEMINI_CLIENTS = []
try:
    from google import genai
    from google.genai import types as genai_types
    for idx, key in enumerate(GEMINI_API_KEYS, start=1):
        try:
            GEMINI_CLIENTS.append((f"KEY_{idx}", genai.Client(api_key=key)))
        except Exception as e:
            print(f"⚠️ GEMINI_API_KEY_{idx} se client banane me error: {e}")
except Exception as e:
    genai_types = None
    print(f"⚠️ google-genai import nahi hua: {e}")

# Groq — Gemini ki teeno keys fail hone par fallback
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODELS = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
GROQ_CLIENT = None
if GROQ_API_KEY:
    try:
        from groq import Groq
        GROQ_CLIENT = Groq(api_key=GROQ_API_KEY)
    except Exception as e:
        print(f"⚠️ Groq client nahi bana: {e}")
else:
    print("⚠️ GROQ_API_KEY nahi mila (Gemini fail hone par Groq fallback nahi chalega).")

SCOPES = ['https://www.googleapis.com/auth/youtube.upload']
# Custom thumbnail upload is OFF by default; enable with THUMBNAIL_UPLOAD_ENABLED=true.
THUMBNAIL_UPLOAD_ENABLED = os.getenv('THUMBNAIL_UPLOAD_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
MAX_CHUNK_CHARACTERS = 1000
VOICE_SPEED = 1.25  # awaaz ki speed (1.0 = normal)
MAX_VIDEO_SECONDS = 480  # isse lambi awaaz par video kat jati hai
MAX_RETRIES = 3

HINGLISH_SCRIPT = ""          # AI se aaya Hinglish script yahan store hota hai (captions ke liye)

IMAGE_SCENE_SECONDS = 14.0    # ek image kitni der dikhe (bada number = dheere badle)
CROSSFADE_SECONDS = 1.2       # ek image se doosri me dheere dheere badalna
IMAGE_ZOOM_END = 1.10         # zoom in/out kitna (1.10 = 10%)
FRAME_W, FRAME_H = 1920, 1080
IMAGE_BOX = (1500, 760)       # image ka max size (width, height)
IMAGE_CENTER_Y = 400          # image ka center (upar se)
CAPTION_BOTTOM_MARGIN = 45    # caption box neeche se kitna upar rahe

# ==========================================
# Telegram Notifier — status + errors dono bhejta hai
# ==========================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

def notify_telegram(message: str):
    """GitHub Actions ke runner se seedha Telegram par message bhejta hai.
    Agar token/chat id set nahi hai to chup-chaap skip karega (crash nahi karega)."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        requests.post(url, data={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        }, timeout=20)
    except Exception as e:
        print(f"⚠️ Telegram notify failed: {e}")

# ==========================================
# YOUTUBE AUTH
# ==========================================
def get_youtube_service():
    creds = None
    token_file = 'token.json'
    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                print(f"❌ YouTube token refresh fail: {e}")
                notify_telegram(
                    "❌ <b>YouTube token expire/revoke ho gaya</b> — video ban gaya hai, lekin upload nahi hua.\n"
                    "👉 Video GitHub Actions run ke <b>Artifacts</b> me 'video-output' naam se save hai.\n"
                    "Fix: PC par naya token.json banao aur GitHub Secret <b>YT_TOKEN_JSON</b> me paste karo.\n"
                    "Hamesha ke liye: Google Cloud → OAuth consent screen → <b>Publish App</b> (Production) karo, "
                    "warna 'Testing' mode me token har 7 din me expire hota hai.\n"
                    f"<code>{str(e)[:300]}</code>"
                )
                return None
        else:
            if not os.path.exists('client_secrets.json'):
                print("❌ 'client_secrets.json' missing.")
                notify_telegram("❌ 'client_secrets.json' missing hai, YouTube upload skip ho gaya.")
                return None
            flow = InstalledAppFlow.from_client_secrets_file('client_secrets.json', SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_file, 'w') as token:
            token.write(creds.to_json())
    return build('youtube', 'v3', credentials=creds)

# ==========================================
# TECH REVIEW SCRAPER
# ==========================================
def extract_tech_review_content(url):
    print(f"🔍 Scraping Tech Review from: {url}")
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'
    }
    try:
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, 'html.parser')

        title = (
            soup.find('h1') or
            soup.find('h3', class_='post-title') or
            soup.find('h2') or
            soup.find('title')
        )
        title_text = title.get_text(strip=True) if title else "Tech Review Product"

        if '|' in title_text:
            title_text = title_text.split('|')[0].strip()
        elif ' - ' in title_text and len(title_text) > 40:
            title_text = title_text.split(' - ')[0].strip()

        body = (
            soup.find('div', class_='post-body') or
            soup.find('article') or
            soup.find('main') or
            soup.find('div', id='content') or
            soup.find('body')
        )

        content_text = ""
        specs = {}

        if body:
            for tag in body(['script', 'style', 'header', 'footer', 'nav', 'noscript', 'form']):
                tag.decompose()

            paragraphs = [p.get_text(strip=True) for p in body.find_all(['p', 'li', 'h2', 'h3', 'td', 'span']) if len(p.get_text(strip=True)) > 15]
            content_text = "\n".join(paragraphs)

            if len(content_text.strip()) < 100:
                content_text = body.get_text(separator=' ', strip=True)

            for p in body.find_all(['p', 'div', 'li', 'td', 'tr', 'span']):
                text = p.get_text(strip=True)
                if not text:
                    continue
                if ('Price' in text or '₹' in text or 'Rs' in text) and 'price' not in specs:
                    specs['price'] = text
                if ('Rating' in text or '★' in text) and 'rating' not in specs:
                    specs['rating'] = text
                if ('Battery' in text or 'mAh' in text or 'Playback' in text or 'Hours' in text) and 'battery' not in specs:
                    specs['battery'] = text
                if ('Pros' in text or 'Fayde' in text or 'Good' in text) and 'pros' not in specs:
                    specs['pros'] = text
                if ('Cons' in text or 'Kamiya' in text or 'Bad' in text) and 'cons' not in specs:
                    specs['cons'] = text
                if ('Driver' in text or 'Watt' in text or 'Sound' in text or re.search(r'\d\s*W\b', text)) and 'audio' not in specs:
                    specs['audio'] = text

        if not content_text or len(content_text.strip()) < 50:
            print("⚠️ Warning: Extracted content is extremely short.")
            return None, None, None

        print(f"✅ Tech Review extracted successfully! ({len(content_text)} chars)")
        return title_text, content_text[:4000], specs
    except Exception as e:
        print(f"❌ Error during scraping: {e}")
        return None, None, None

# ==========================================
# AI GENERATOR (Primary: Gemini direct, 3 keys → Fallback: Groq)
# ==========================================
def _parse_ai_json(raw_text):
    """AI response se JSON nikalta hai — ```json fence, raw {..}, ya plain text teeno tarah try karta hai."""
    json_data = None
    json_match = re.search(r'```json\s*([\s\S]*?)\s*```', raw_text)
    if json_match:
        try:
            json_data = json.loads(json_match.group(1))
        except Exception:
            pass
    if not json_data:
        json_match = re.search(r'\{[\s\S]*\}', raw_text)
        if json_match:
            try:
                json_data = json.loads(json_match.group())
            except Exception:
                pass
    if not json_data:
        try:
            json_data = json.loads(raw_text)
        except Exception:
            pass
    return json_data


def generate_youtube_assets_tech(title, content, specs, max_retries=3, prompt_override=None, product=None):
    global HINGLISH_SCRIPT
    HINGLISH_SCRIPT = ""
    print("🤖 Generating Tech Review YouTube Assets...")

    specs_text = "\n".join([f"- {k}: {v}" for k, v in specs.items() if v])
    if product:
        product_name = product_video.short_name(product)
    else:
        product_name = product_video.short_name({"short_name": title.split(':')[0]})

    price = ""   # asli keemat na mile to khaali; kabhi andaza nahi
    for key, value in specs.items():
        if 'price' in key.lower() or '₹' in str(value):
            price_match = re.search(r'₹[\d,]+', str(value))
            if price_match:
                price = price_match.group()
                break

    # Updated stronger clickbait titles + engaging style
    base_prompt = f"""
You are a professional Tech Reviewer for YouTube channel 'TechGlow India'.

Create content for a YouTube video based on this Tech Review Blog Post:

PRODUCT NAME: {product_name}
TITLE: {title}
PRICE: {price or "not available - do not mention any price"}

SPECIFICATIONS:
{specs_text}

BLOG CONTENT:
{content}

CRITICAL RULES:
1. SEO TITLES must be HIGHLY CLICKBAIT (use 🔥, urgency, curiosity, shock, FOMO, "Don't Buy Before Watching", "Real Test", "Honest Truth" etc.)
2. VIDEO SCRIPT:
   - ALWAYS start with a STRONG, UNIQUE, ENGAGING HOOK (problem, shock, curiosity, urgency) — NEVER start with "नमस्ते दोस्तों" or generic greetings
   - Every video must have a DIFFERENT style of hook
   - Pure DEVANAGARI HINDI only
   - Total words: 500-750 (3-5 minute video)
   - Highly conversational, natural, energetic and engaging throughout
3. Make description, tags and hashtags also engaging and SEO-friendly

OUTPUT FORMAT (Strictly valid JSON only):
{{
  "seo_title": [
    "🔥 {product_name} Review 2026: खरीदने से पहले ये वीडियो ज़रूर देखो!",
    "{product_name} - मत खरीदो जब तक ये Review ना देख लो | Real Test",
    "{product_name} Full Honest Review : फ़ायदे और कमियाँ"
  ],
  "video_script": "Complete script in pure Devanagari Hindi starting with a powerful unique hook",
  "hinglish_script": "Exactly the same script as video_script, same sentences and same order, but written in natural Hinglish using Roman letters. Keep English words (product names, German engineering, battery, display, price) in normal English spelling. No Devanagari.",
  "seo_description": "SEO optimized engaging description",
  "tags": ["tag1", "tag2", "tag3"],
  "hashtags": "#hashtag1 #hashtag2 #hashtag3"
}}
"""

    if product:
        base_prompt += product_video.prompt_extra(product)

    if prompt_override:
        base_prompt = prompt_override

    # Step 1: Gemini — 3 KEY ROTATION
    for model, key_label, gclient in [(m, k, c) for m in GEMINI_MODELS for k, c in GEMINI_CLIENTS]:
        for attempt in range(1, max_retries + 1):
            try:
                print(f"🔄 AI Attempt {attempt}/{max_retries} with {model} ({key_label})...")

                response = gclient.models.generate_content(
                    model=model,
                    contents=base_prompt,
                    config=genai_types.GenerateContentConfig(
                        temperature=0.85,
                        response_mime_type="application/json",
                    ),
                )

                json_data = _parse_ai_json((response.text or "").strip())

                if json_data and "video_script" in json_data:

                    HINGLISH_SCRIPT = json_data.get("hinglish_script", "") or ""
                    print(f"✅ Successfully generated with {key_label} ({model})")
                    return json_data
                print(f"⚠️ Attempt {attempt} with {key_label}: JSON me video_script nahi mila")

            except Exception as e:
                print(f"⚠️ Attempt {attempt} with {key_label} ({model}) failed: {e}")
                if "429" in str(e) or "404" in str(e):   # quota ख़त्म / मॉडल बंद: तुरंत अगला
                    break
                # 503 (high demand) / 429 (limit) par thoda zyada ruko
                time.sleep(8 * attempt if any(c in str(e) for c in ("503", "429", "UNAVAILABLE")) else 1.5)

        print(f"➡️ {key_label} ({model}) fail, agla model/key try...")
        notify_telegram(f"⚠️ Gemini {key_label} ({model}) fail, agla try ho raha hai...")

    # Step 2: Groq (Gemini ki teeno keys fail hone par)
    if GROQ_CLIENT:
        print("🔄 Gemini failed. Switching to Groq...")
        notify_telegram("🔄 Gemini fail, ab Groq try ho raha hai...")
        for g_model in GROQ_MODELS:
            for attempt in range(1, max_retries + 1):
                try:
                    print(f"🔄 AI Attempt {attempt}/{max_retries} with Groq ({g_model})...")
                    response = GROQ_CLIENT.chat.completions.create(
                        model=g_model,
                        messages=[{"role": "user", "content": base_prompt}],
                        temperature=0.85,
                        max_tokens=8192,
                        response_format={"type": "json_object"}
                    )
                    json_data = _parse_ai_json(response.choices[0].message.content.strip())
                    if json_data and "video_script" in json_data:
                        HINGLISH_SCRIPT = json_data.get("hinglish_script", "") or ""
                        print(f"✅ Successfully generated with Groq ({g_model})")
                        notify_telegram(f"✅ Script Groq se ban gaya ({g_model})")
                        return json_data
                except Exception as e:
                    print(f"⚠️ Attempt {attempt} with Groq ({g_model}) failed: {e}")
                    time.sleep(1.5)
            print(f"➡️ Groq model {g_model} fail, agla model try...")
    else:
        print("⚠️ Groq client nahi hai. Skipping Groq...")

    if prompt_override:
        return None  # stock me emergency fallback text wala video nahi chahiye

    # (g4f wala gpt-4o-mini fallback hata diya — g4f ab 402 "No cake credits" deta hai)
    print("❌ All AI models failed. Using emergency fallback data...")
    notify_telegram("❌ Script generation fail ho gaya (Gemini 3 keys + Groq dono fail), emergency fallback text use ho raha hai.")
    return {
        "seo_title": [
            f"🔥 {product_name} Review 2026: खरीदने से पहले ये वीडियो ज़रूर देखो!",
            f"{product_name} - मत खरीदो जब तक ये Review ना देख लो | Real Test",
            f"{product_name} Full Honest Review"
        ],
        "video_script": f"क्या आपको भी {product_name} खरीदने से पहले डर लगता है कि पैसा बर्बाद हो जाएगा? आज के वीडियो में हम इसकी पूरी सच्चाई खोलकर रख देंगे। कीमत, बैटरी, साउंड क्वालिटी और असली रिव्यू — सब कुछ बिना किसी लापरवाही के।",
        "seo_description": f"Complete honest review of {product_name}. Price, features, pros & cons. Watch before you buy!",
        "tags": ["Tech Review", product_name, "Honest Review", "2026"],
        "hashtags": f"#TechReview #{product_name.replace(' ', '')} #HonestReview #TechGlowIndia"
    }

# ==========================================
# SMART SCRIPT SPLITTER (Strict 1000 Chars Limit)
# ==========================================
def split_script_into_chunks(script, max_chars=MAX_CHUNK_CHARACTERS):
    paragraphs = [p.strip() for p in script.split('\n\n') if p.strip()]
    chunks = []
    current_chunk = ""

    for p in paragraphs:
        if len(current_chunk) + len(p) + 2 <= max_chars:
            current_chunk += (p + "\n\n")
        else:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            if len(p) > max_chars:
                sentences = re.split(r'([।!?\n])', p)
                sub_chunk = ""
                for i in range(0, len(sentences), 2):
                    sentence = sentences[i]
                    punct = sentences[i+1] if i+1 < len(sentences) else ""
                    full_sentence = sentence + punct

                    if len(sub_chunk) + len(full_sentence) <= max_chars:
                        sub_chunk += full_sentence
                    else:
                        if sub_chunk:
                            chunks.append(sub_chunk.strip())
                        sub_chunk = full_sentence
                if sub_chunk:
                    chunks.append(sub_chunk.strip())
            else:
                current_chunk = p + "\n\n"

    if current_chunk:
        chunks.append(current_chunk.strip())
    return chunks

# ==========================================
# VOICE GENERATOR (Kokoro + Edge TTS / gTTS Backup)
# ==========================================
def generate_edge_tts_voice(text, output_audio_path):
    voice = "hi-IN-MadhurNeural"

    async def _save():
        communicate = edge_tts.Communicate(text, voice, rate=f"{round((VOICE_SPEED - 1) * 100):+d}%")
        await communicate.save(output_audio_path)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(_save())
    loop.close()

def _backup_voice_part(chunk, part_filename, idx):
    """Backup: Edge TTS (Madhur), wo bhi fail ho to gTTS. Dono VOICE_SPEED par."""
    try:
        generate_edge_tts_voice(chunk, part_filename)
        if os.path.exists(part_filename) and os.path.getsize(part_filename) >= 4000:
            return True
        raise Exception("Edge TTS ne khali/chhoti audio di")
    except Exception as e:
        print(f"⚠️ Edge TTS Part {idx} fail ({e}). Ab gTTS (Google) try kar rahe hain...")
    slow = part_filename + ".gtts.mp3"
    try:
        gTTS(text=chunk, lang="hi").save(slow)
        subprocess.run(['ffmpeg', '-i', slow, '-filter:a', f'atempo={VOICE_SPEED}', '-y', part_filename],
                       capture_output=True, check=True)
        if os.path.getsize(part_filename) >= 4000:
            print(f"✅ Part {idx} gTTS se ban gaya.")
            return True
        raise Exception("gTTS ne bhi khali/chhoti audio di")
    except Exception as e:
        print(f"❌ Part {idx} generation completely failed: {e}")
        notify_telegram(f"❌ Awaaz (TTS) fail ho gayi — Kokoro, Edge TTS aur gTTS teeno fail (Part {idx}).")
        return False
    finally:
        if os.path.exists(slow):
            os.remove(slow)


def generate_male_voice(text, output_audio_path):
    print(f"🎙️ Generating Hindi Voiceover ({VOICE_SPEED}x)...")
    temp_dir = "temp_voice"
    os.makedirs(temp_dir, exist_ok=True)
    audio_filter = 'loudnorm=I=-16:LRA=11:TP=-1.5'

    try:
        kokoro_wav = os.path.join(temp_dir, "kokoro.wav")
        kokoro_voice.synthesize(text, kokoro_wav, VOICE_SPEED)
        audio_parts = [kokoro_wav]
        audio_filter = 'highpass=f=60,acompressor=threshold=-18dB:ratio=2.5:attack=10:release=150,' + audio_filter
        print(f"✅ Kokoro {kokoro_voice.VOICE}: awaaz ready.")
    except Exception as e:
        # poori awaaz backup se, taaki ek video me do awaazein na hon
        print(f"⚠️ Kokoro fail: {e}")
        notify_telegram("⚠️ Kokoro awaaz nahi bani, backup awaaz (hi-IN-MadhurNeural) use ho rahi hai.")
        chunks = split_script_into_chunks(text, max_chars=MAX_CHUNK_CHARACTERS)
        print(f"🧩 Script split into {len(chunks)} part(s) [Limit: {MAX_CHUNK_CHARACTERS} chars/part].")
        audio_parts = []
        for idx, chunk in enumerate(chunks, start=1):
            part_filename = os.path.join(temp_dir, f"part_{idx:03d}.mp3")
            if not _backup_voice_part(chunk, part_filename, idx):
                return False
            audio_parts.append(part_filename)

    if audio_parts:
        print("🔗 Concatenating and Merging All Audio Parts sequentially...")
        list_file = os.path.join(temp_dir, "concat_list.txt")

        with open(list_file, "w", encoding="utf-8") as f:
            for p in audio_parts:
                clean_p = os.path.abspath(p).replace('\\', '/')
                f.write(f"file '{clean_p}'\n")

        try:
            cmd_concat = [
                'ffmpeg', '-f', 'concat', '-safe', '0', '-i', list_file,
                '-af', audio_filter,
                '-ar', '44100',
                '-ac', '2',
                '-b:a', '128k',
                '-c:a', 'libmp3lame',
                '-write_xing', '0',
                '-y', output_audio_path
            ]
            subprocess.run(cmd_concat, capture_output=True, check=True)
            print(f"🔊 Final Audio merged successfully: {output_audio_path}")
        except Exception as e:
            print(f"❌ Audio Joining Error: {e}")
            notify_telegram(f"❌ Audio joining (ffmpeg) fail ho gaya: {e}")
            return False
        finally:
            for f in audio_parts + [list_file]:
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except:
                        pass

    return os.path.exists(output_audio_path)

# ==========================================
# WEBSITE RECORDER
# ==========================================
def record_website_video(url, output_clip_path, target_duration):
    print(f"📹 Recording Website for {target_duration:.1f}s...")
    temp_dir = "temp_rec"
    os.makedirs(temp_dir, exist_ok=True)

    keywords_to_highlight = [
        "Price", "₹", "Rating", "Camera", "Battery", "Display", "Review",
        "Pros", "Cons", "Verdict", "Buy", "Features", "Audio"
    ]

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={'width': 1920, 'height': 1080},
                record_video_dir=temp_dir,
                record_video_size={'width': 1920, 'height': 1080}
            )

            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)

            try:
                page.wait_for_selector('h1, h2, h3, .post-body, article', timeout=30000)
            except:
                pass

            # Flipkart/Amazon jaise page kabhi "networkidle" nahi hote; timeout par bhi recording chalu rakho
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            time.sleep(3)

            # Zoom set to 1.7x
            page.evaluate("document.body.style.zoom = '1.7'")
            time.sleep(1)

            js_code = """
            (keywords) => {
                keywords.forEach(kw => {
                    const regex = new RegExp(`(${kw})`, 'gi');
                    const elements = document.querySelectorAll('p, li, span, td, h1, h2, h3, div, a, strong');
                    elements.forEach(el => {
                        if (el.children.length === 0 && el.innerText && regex.test(el.innerText)) {
                            el.innerHTML = el.innerText.replace(
                                regex,
                                '$1'
                            );
                        }
                    });
                });
            }
            """
            page.evaluate(js_code, keywords_to_highlight)
            time.sleep(1)

            start_time = time.time()
            max_duration = min(target_duration, MAX_VIDEO_SECONDS)

            page_height = page.evaluate("document.body.scrollHeight")
            viewport_height = page.evaluate("window.innerHeight")
            total_scroll = page_height - viewport_height

            current_scroll = 0
            direction = 1

            while time.time() - start_time < max_duration:
                current_scroll += direction * 2

                if current_scroll > total_scroll:
                    current_scroll = total_scroll
                    direction = -1
                elif current_scroll < 0:
                    current_scroll = 0
                    direction = 1

                page.evaluate(f"window.scrollTo({{ top: {current_scroll}, behavior: 'auto' }})")
                time.sleep(0.05)

            rec_path = page.video.path()
            context.close()
            browser.close()

            if os.path.exists(rec_path):
                if os.path.exists(output_clip_path):
                    os.remove(output_clip_path)
                os.rename(rec_path, output_clip_path)
                return True
    except Exception as e:
        print(f"⚠️ Recording Error: {e}")
        return False

# ==========================================
# PRODUCT IMAGES + HINGLISH CAPTIONS (local processing only)
# ==========================================
_IMG_SKIP_WORDS = ("logo", "avatar", "author", "profile", "icon", "favicon", "emoji",
                   "banner-ad", "sprite", "placeholder", "loading", "pixel", "tracking", "badge")
_SECTION_SKIP_WORDS = ("related", "similar", "recommend", "suggest", "also-like", "you-may",
                       "trending", "popular", "latest", "more-posts", "sidebar", "widget",
                       "comment", "navbar", "menu", "newsletter", "promo", "advert", "sponsor",
                       "other-product", "compare")
_HEADING_SKIP_RE = re.compile(
    r"related|similar|you may also|you might also|recommended|more like|alternatives|other (products|deals)|also (buy|viewed)",
    re.I)
_TOKEN_STOP = {"review", "price", "specs", "specifications", "india", "full", "honest", "best",
               "buy", "with", "and", "the", "for", "under", "test", "real", "launch", "features",
               "hindi", "tech", "glow", "techglow", "video", "new", "latest", "top"}


def _product_tokens(*texts):
    tokens = set()
    for text in texts:
        for word in re.findall(r"[A-Za-z0-9]{3,}", text or ""):
            w = word.lower()
            if w not in _TOKEN_STOP and not w.isdigit():
                tokens.add(w)
    return tokens


def _clean_page_for_images(soup):
    """Related/sidebar/nav/footer wale hisse hata deta hai taaki doosre products ki images na aayein."""
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside", "form"]):
        tag.decompose()
    # class/id me related, sidebar, etc. likha ho
    doomed = []
    for el in soup.find_all(True):
        marker = " ".join(el.get("class", []) if isinstance(el.get("class"), list) else [str(el.get("class") or "")])
        marker = (marker + " " + str(el.get("id") or "")).lower()
        if marker.strip() and any(w in marker for w in _SECTION_SKIP_WORDS):
            doomed.append(el)
    # "Related Products" jaise heading ke baad ka hissa
    for h in soup.find_all(["h2", "h3", "h4"]):
        if _HEADING_SKIP_RE.search(h.get_text(" ", strip=True) or ""):
            doomed.append(h)
            level = int(h.name[1])
            for sib in h.find_next_siblings():
                if sib.name in ("h1", "h2", "h3", "h4") and int(sib.name[1]) <= level:
                    break
                doomed.append(sib)
    for el in doomed:
        if not getattr(el, "decomposed", False):
            el.decompose()
    return soup


def _image_hash(img):
    small = np.asarray(img.convert("L").resize((8, 8), Image.Resampling.LANCZOS), dtype=float)
    return "".join("1" if v > small.mean() else "0" for v in small.flatten())


def extract_product_images(article_url, max_images=8, product_title=""):
    """Sirf article ke apne product ki images (related/sidebar/doosre products ki nahi)."""
    image_dir = "temp_product_images"
    os.makedirs(image_dir, exist_ok=True)
    chosen_paths = []
    try:
        from io import BytesIO
        response = requests.get(article_url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36"
        }, timeout=20)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")

        h1 = soup.find("h1")
        page_title = (h1.get_text(" ", strip=True) if h1 else "") or (soup.title.get_text(" ", strip=True) if soup.title else "")
        tokens = _product_tokens(page_title, product_title)
        print(f"🔎 Product keywords: {sorted(tokens)[:12]}")

        meta_urls = []
        for meta in soup.find_all("meta"):
            if meta.get("property") in ("og:image", "twitter:image") or meta.get("name") == "twitter:image":
                value = (meta.get("content") or "").strip()
                if value:
                    meta_urls.append(value)

        _clean_page_for_images(soup)
        main = soup.find("div", class_="post-body") or soup.find("article") or soup.find("main") or soup.body or soup

        candidates = []  # (url, hint, is_meta)
        for tag in main.find_all("img"):
            raw = (tag.get("data-src") or tag.get("data-lazy-src") or tag.get("data-original") or tag.get("src") or "").strip()
            if raw and not raw.startswith("data:"):
                hint = " ".join([str(tag.get("alt", "")), str(tag.get("title", "")), raw])
                candidates.append((raw, hint, False))
        for raw in meta_urls:
            candidates.append((raw, raw, True))

        seen_urls, seen_hashes, found = set(), set(), []
        for raw_url, hint, is_meta in candidates:
            if len(found) >= 25:
                break
            image_url = urljoin(article_url, raw_url)
            if image_url in seen_urls:
                continue
            seen_urls.add(image_url)
            low = hint.lower()
            if any(word in low for word in _IMG_SKIP_WORDS):
                print(f"   ✗ skip (logo/icon): {image_url[-60:]}")
                continue
            try:
                img_response = requests.get(image_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                img_response.raise_for_status()
                if not img_response.headers.get("content-type", "").lower().startswith("image/"):
                    continue
                with Image.open(BytesIO(img_response.content)) as source:
                    img = source.convert("RGB")
                width, height = img.size
                ratio = width / max(height, 1)
                if min(width, height) < 300 or ratio > 3.0 or ratio < 0.33:
                    print(f"   ✗ skip (size {width}x{height}): {image_url[-60:]}")
                    continue
                h = _image_hash(img)
                if h in seen_hashes:
                    print(f"   ✗ skip (duplicate): {image_url[-60:]}")
                    continue
                seen_hashes.add(h)
                score = sum(1 for t in tokens if t in low)
                found.append({"img": img, "score": score, "meta": is_meta, "url": image_url})
                print(f"   ✓ candidate (match={score}, meta={is_meta}, {width}x{height}): {image_url[-60:]}")
            except Exception as image_error:
                print(f"ℹ️ Skipping article image: {image_error}")

        matched = [f for f in found if f["score"] > 0]
        unmatched = [f for f in found if f["score"] == 0 and not f["meta"]]
        if len(matched) >= 3:
            picked = matched
        else:
            picked = matched + unmatched[:4]
        if not picked:
            picked = unmatched[:4] or found[:4]
        picked = picked[:max_images]

        for n, item in enumerate(picked, start=1):
            p = os.path.join(image_dir, f"product_{n:02d}.jpg")
            item["img"].save(p, "JPEG", quality=92, optimize=True)
            chosen_paths.append(p)
            print(f"🖼️ Using image {n}: {item['url'][-70:]}")
    except Exception as e:
        print(f"ℹ️ Article images unavailable: {e}")
    print(f"🖼️ Product images ready: {len(chosen_paths)}")
    return chosen_paths


_DEVANAGARI_MAP = {
    "अ":"a","आ":"aa","इ":"i","ई":"ee","उ":"u","ऊ":"oo","ऋ":"ri","ए":"e","ऐ":"ai","ओ":"o","औ":"au",
    "क":"k","ख":"kh","ग":"g","घ":"gh","ङ":"ng","च":"ch","छ":"chh","ज":"j","झ":"jh","ञ":"ny",
    "ट":"t","ठ":"th","ड":"d","ढ":"dh","ण":"n","त":"t","थ":"th","द":"d","ध":"dh","न":"n",
    "प":"p","फ":"ph","ब":"b","भ":"bh","म":"m","य":"y","र":"r","ल":"l","व":"v","श":"sh","ष":"sh","स":"s","ह":"h",
    "क्ष":"ksh","त्र":"tr","ज्ञ":"gya","ड़":"d","ढ़":"dh","ज़":"z","फ़":"f",
    "ा":"aa","ि":"i","ी":"ee","ु":"u","ू":"oo","ृ":"ri","े":"e","ै":"ai","ो":"o","ौ":"au",
    "ं":"n","ँ":"n","ः":"h","़":"","्":"","।":".","॥":"."
}


def to_hinglish(text):
    """Simple local Devanagari-to-Roman conversion for readable Hinglish captions."""
    out, i = [], 0
    consonants = set("कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह")
    matras = {"ा":"aa","ि":"i","ी":"ee","ु":"u","ू":"oo","ृ":"ri","े":"e","ै":"ai","ो":"o","ौ":"au","ं":"n","ँ":"n","ः":"h","़":""}
    independent = {k:v for k,v in _DEVANAGARI_MAP.items() if k not in matras and k not in ("्","़")}
    while i < len(text):
        if text.startswith("क्ष", i) or text.startswith("त्र", i) or text.startswith("ज्ञ", i):
            token = text[i:i+3]
            out.append(_DEVANAGARI_MAP.get(token, token))
            i += 3
            continue
        ch = text[i]
        if ch in consonants:
            roman = _DEVANAGARI_MAP.get(ch, ch)
            i += 1
            vowel = "a"
            if i < len(text) and text[i] == "्":
                vowel = ""
                i += 1
            elif i < len(text) and text[i] in matras:
                vowel = matras[text[i]]
                i += 1
            out.append(roman + vowel)
            continue
        if ch in independent:
            out.append(independent[ch])
        elif ch in matras:
            out.append(matras[ch])
        else:
            out.append(ch)
        i += 1
    # Common readable spellings and spacing cleanup.
    result = "".join(out)
    result = re.sub(r"\s+", " ", result).strip()
    # Remove common silent final schwa so Roman captions read more naturally.
    result = re.sub(r"([bcdfghjklmnpqrstvwxyz])a\b", r"\1", result, flags=re.I)
    # Familiar spellings for frequent Hindi words in review scripts.
    word_fixes = {
        "haii": "hai", "bahuta": "bahut", "achchha": "achha",
        "karataa": "karta", "milataa": "milta", "dikhataa": "dikhta",
        "rahataa": "rehta", "kaafee": "kaafi", "shaanadaar": "shandaar",
        "behatariin": "behtareen"
    }
    for wrong, right in word_fixes.items():
        result = re.sub(r"\b" + wrong + r"\b", right, result, flags=re.I)
    return result


def split_caption_segments(script_text, max_words=12):
    """Split the narration into short caption beats; timings are mapped to audio duration."""
    text = (script_text or "").strip()
    if not text:
        return []
    sentences = [s.strip() for s in re.split(r"(?<=[।.!?])\s+|\n+", text) if s.strip()]
    segments, current = [], []
    for sentence in sentences:
        words = sentence.split()
        while words:
            room = max_words - len(current)
            current.extend(words[:room])
            words = words[room:]
            if len(current) >= max_words:
                segments.append(" ".join(current))
                current = []
    if current:
        segments.append(" ".join(current))
    return segments or [text]


def _make_views(images):
    """Har photo ke 4 'view': full, center crop, top-left crop, bottom-right crop.
    Order: pehle sab full photos, phir crops -> repeat kam lagta hai."""
    rounds = [[], [], [], []]
    anchors = [None, (0.5, 0.5), (0.15, 0.15), (0.85, 0.85)]
    for i, path in enumerate(images, start=1):
        rounds[0].append(path)
        try:
            with Image.open(path) as src:
                src = src.convert("RGB")
                w, h = src.size
                cw, ch = int(w * 0.7), int(h * 0.7)
                if cw < 400 or ch < 280:
                    continue  # chhoti image ke crop dhundhle dikhenge
                for r in (1, 2, 3):
                    ax, ay = anchors[r]
                    left, top = int((w - cw) * ax), int((h - ch) * ay)
                    p = os.path.join("temp_product_images", f"view_{i:02d}_{r}.jpg")
                    src.crop((left, top, left + cw, top + ch)).save(p, "JPEG", quality=92)
                    rounds[r].append(p)
        except Exception as e:
            print(f"ℹ️ Crop view skipped for image {i}: {e}")
    return [p for rnd in rounds for p in rnd]


def make_zoom_image_clip(image_path, start, duration, zoom_in=True, fade_in=0.5, fade_out=0.0):
    """Product image apne asli size me (koi patti/blur nahi), dheere zoom in ya zoom out."""
    with Image.open(image_path) as src:
        src = src.convert("RGB")
        scale = min(IMAGE_BOX[0] / src.width, IMAGE_BOX[1] / src.height, 1.6)
        size = (max(2, int(src.width * scale)), max(2, int(src.height * scale)))
        fitted = src.resize(size, Image.Resampling.LANCZOS)
    base_w, base_h = fitted.size
    z0, z1 = (1.0, IMAGE_ZOOM_END) if zoom_in else (IMAGE_ZOOM_END, 1.0)

    def scale_at(t):
        p = min(1.0, max(0.0, t / max(duration, 0.1)))
        return z0 + (z1 - z0) * p

    clip = ImageClip(np.array(fitted)).set_start(start).set_duration(duration)
    clip = clip.add_mask()
    clip = clip.resize(scale_at)
    clip = clip.set_position(lambda t: (
        FRAME_W / 2 - base_w * scale_at(t) / 2,
        IMAGE_CENTER_Y - base_h * scale_at(t) / 2,
    ))
    try:
        if fade_in > 0:
            clip = clip.crossfadein(fade_in)
        if fade_out > 0:
            clip = clip.crossfadeout(fade_out)
    except Exception:
        if fade_in > 0:
            clip = clip.fadein(fade_in)
        if fade_out > 0:
            clip = clip.fadeout(fade_out)
    return clip


def make_caption_box_image(text, index):
    """Image se alag chhota caption box: kaala background, peeli border, safed text."""
    path = os.path.join("temp_product_images", f"caption_box_{index:03d}.png")
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 54)
    except Exception:
        font = ImageFont.load_default()
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    max_text_w = 1500
    lines, line = [], ""
    for word in (text or "").split():
        trial = (line + " " + word).strip()
        if probe.textbbox((0, 0), trial, font=font)[2] > max_text_w and line:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    lines = lines[:2] or [""]
    line_h = 70
    pad_x, pad_y = 48, 24
    text_w = max(probe.textbbox((0, 0), l, font=font)[2] for l in lines)
    box_w, box_h = text_w + 2 * pad_x, len(lines) * line_h + 2 * pad_y
    img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, box_w - 1, box_h - 1), radius=24,
                        fill=(5, 9, 18, 235), outline=(250, 204, 21, 255), width=5)
    y = pad_y
    for l in lines:
        w = d.textbbox((0, 0), l, font=font)[2]
        d.text(((box_w - w) / 2, y), l, fill=(255, 255, 255, 255), font=font)
        y += line_h
    img.save(path)
    return path


def build_product_caption_overlays(article_url, script_text, duration, product_title=""):
    """Peeche website scroll (existing). Uske upar:
       - product image (lambi der tak, dheere zoom in / zoom out, crossfade se badalti hai)
       - sabse neeche alag Hinglish caption box (apni speed se badalta hai)"""
    images = extract_product_images(article_url, product_title=product_title)
    if not images or duration <= 0:
        return []

    views = _make_views(images)
    overlays = []

    # --- image scenes ---
    n_scenes = max(1, round(duration / IMAGE_SCENE_SECONDS))
    scene_len = duration / n_scenes
    for k in range(n_scenes):
        try:
            is_last = (k == n_scenes - 1)
            clip_len = scene_len if is_last else scene_len + CROSSFADE_SECONDS
            overlays.append(make_zoom_image_clip(
                views[k % len(views)], k * scene_len, clip_len, zoom_in=(k % 2 == 0),
                fade_in=(CROSSFADE_SECONDS if k > 0 else 0.6),
                fade_out=(0.6 if is_last else 0.0)))
        except Exception as e:
            print(f"ℹ️ Image scene {k + 1} skipped: {e}")

    # --- Hinglish captions (AI wala Hinglish, nahi mila to purana to_hinglish) ---
    caption_source = (HINGLISH_SCRIPT or "").strip() or to_hinglish(script_text)
    segments = split_caption_segments(caption_source, max_words=6)
    if segments:
        weights = [max(1, len(s.split())) for s in segments]
        total = sum(weights)
        start = 0.0
        for i, seg in enumerate(segments):
            seg_dur = duration * weights[i] / total
            if i == len(segments) - 1:
                seg_dur = max(0.05, duration - start)
            try:
                p = make_caption_box_image(seg, i + 1)
                c = ImageClip(p).set_start(start).set_duration(seg_dur)
                c = c.set_position(("center", FRAME_H - CAPTION_BOTTOM_MARGIN - c.h))
                if seg_dur > 0.5:
                    c = c.fadein(0.12)
                overlays.append(c)
            except Exception as e:
                print(f"ℹ️ Caption {i + 1} skipped: {e}")
            start += seg_dur

    print(f"🎬 Added {len(overlays)} overlay clips (zoom images + Hinglish captions).")
    return overlays


# ==========================================
# VIDEO CREATOR & COMPRESSOR
# ==========================================
def compress_video_1080p(input_path, output_path, target_size_mb=95):
    current_size = os.path.getsize(input_path) / (1024 * 1024)
    if current_size <= target_size_mb:
        return ensure_1080p_16x9(input_path, output_path)

    video_clip = VideoFileClip(input_path)
    duration = video_clip.duration
    video_clip.close()

    target_bitrate = (target_size_mb * 8 * 1024 * 1024 * 0.9) / duration
    target_bitrate_kbps = max(int(target_bitrate / 1000), 500)

    temp_compressed = output_path.replace('.mp4', '_compressed.mp4')

    try:
        video = VideoFileClip(input_path)
        video = video.resize(newsize=(1920, 1080))
        video.write_videofile(
            temp_compressed, fps=24, codec='libx264', audio_codec='aac',
            bitrate=f"{target_bitrate_kbps}k", audio_bitrate='64k',
            verbose=False, logger=None, threads=4, preset='medium'
        )
        video.close()

        if os.path.exists(output_path):
            os.remove(output_path)
        os.rename(temp_compressed, output_path)
        return output_path
    except Exception as e:
        print(f"⚠️ Compression error: {e}")
        return ensure_1080p_16x9(input_path, output_path)

def ensure_1080p_16x9(input_path, output_path):
    try:
        video = VideoFileClip(input_path)
        if video.size != (1920, 1080):
            video = video.resize(newsize=(1920, 1080))
        video.write_videofile(
            output_path, fps=24, codec='libx264', audio_codec='aac',
            bitrate='2000k', audio_bitrate='128k', verbose=False, logger=None
        )
        video.close()
        return output_path
    except Exception as e:
        return input_path

def create_video(audio_path, post_url, video_title, output_video_path, script_text=""):
    temp_img_path = "temp_frame_1080p.png"
    web_clip_path = "temp_website_clip.mp4"
    temp_video_path = output_video_path.replace('.mp4', '_temp.mp4')

    try:
        audio = AudioFileClip(audio_path)
        duration = min(audio.duration, MAX_VIDEO_SECONDS)
        if audio.duration > MAX_VIDEO_SECONDS:
            audio = audio.subclip(0, MAX_VIDEO_SECONDS)

        record_success = record_website_video(post_url, web_clip_path, duration)

        if record_success and os.path.exists(web_clip_path):
            bg_video = VideoFileClip(web_clip_path)
            if bg_video.size != (1920, 1080):
                bg_video = bg_video.resize(newsize=(1920, 1080))
            if bg_video.duration < duration:
                bg_video = bg_video.loop(duration=duration)
            else:
                bg_video = bg_video.subclip(0, duration)
            base_video = bg_video
        else:
            img = Image.new('RGB', (1920, 1080), color=(15, 23, 42))
            draw = ImageDraw.Draw(img)
            draw.rectangle([(60, 50), (1860, 1030)], outline=(234, 179, 8), width=5)
            img.save(temp_img_path)
            base_video = ImageClip(temp_img_path).set_duration(duration)

        # Existing website-scroll footage stays as the background. Only add product
        # images and Hinglish captions in the foreground; no workflow/API changes.
        overlays = build_product_caption_overlays(post_url, script_text, duration, video_title)
        if overlays:
            final_video = CompositeVideoClip([base_video] + overlays, size=(1920, 1080)).set_duration(duration).set_audio(audio)
        else:
            print("ℹ️ No usable article product images found; keeping the original background-only edit.")
            final_video = base_video.set_audio(audio)

        final_video.write_videofile(
            temp_video_path, fps=24, codec='libx264', audio_codec='aac',
            verbose=False, logger=None
        )

        final_video.close()
        audio.close()

        compressed_path = compress_video_1080p(temp_video_path, output_video_path, target_size_mb=95)
        if os.path.exists(temp_video_path) and temp_video_path != compressed_path:
            os.remove(temp_video_path)
        return True
    except Exception as e:
        print(f"❌ Video Error: {e}")
        return False

# ==========================================
# YOUTUBE UPLOADER
# ==========================================
def upload_to_youtube(video_path, title, description, tags, thumbnail_path=None, stock=False):
    print("📤 Uploading to YouTube...")
    youtube = get_youtube_service()
    if not youtube:
        print("⚠️ Upload Skipped.")
        return None

    tags_list = tags if isinstance(tags, list) else tags.split(',')
    body = {
        'snippet': {
            'title': " ".join(re.sub(r"\s*(?<!\d):\s*|\s*:(?!\d)\s*", " : ", title).split())[:100],
            'description': description[:5000],
            'tags': [t.strip() for t in tags_list[:20]],
            'categoryId': '28'
        },
        'status': {
            'privacyStatus': 'unlisted',
            'selfDeclaredMadeForKids': False
        }
    }
    # YT_SCHEDULE_TIMES set ho to video private upload hogi aur agle khali time par apne aap public.
    # Stock video: private rahegi, time stock_manager baad me deta hai.
    slot = None if stock else yt_schedule.next_slot()
    if stock:
        body['status']['privacyStatus'] = 'private'
    if slot:
        body['status']['privacyStatus'] = 'private'
        body['status']['publishAt'] = yt_schedule.rfc3339(slot)
        print(f"⏰ Schedule: {yt_schedule.label(slot)}")
    try:
        media = MediaFileUpload(video_path, chunksize=-1, resumable=True)
        request = youtube.videos().insert(part=','.join(body.keys()), body=body, media_body=media)

        response = None
        while response is None:
            status, response = request.next_chunk()
        video_id = response.get('id')
        video_url = f"https://youtu.be/{video_id}"
        print(f"✅ Uploaded! {video_url}")
        auto_article.mark_done(os.environ.get("ARTICLE_URL", ""))
        if slot:
            yt_schedule.mark_used("long", slot)
            notify_telegram(f"⏰ Video {yt_schedule.label(slot)} par public hogi (tab tak private).\n🔗 {video_url}")

        # --- Custom Thumbnail set ---
        if THUMBNAIL_UPLOAD_ENABLED and thumbnail_path and os.path.exists(thumbnail_path):
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(thumbnail_path)
                ).execute()
                print(f"✅ Custom thumbnail set: {thumbnail_path}")
                notify_telegram(f"✅ <b>Video + Thumbnail upload ho gaya!</b>\n🎬 {title}\n🔗 {video_url}")
            except Exception as thumb_err:
                print(f"⚠️ Thumbnail set fail (video to upload ho gaya): {thumb_err}")
                notify_telegram(f"✅ Video upload hua, lekin thumbnail set nahi hua.\n🔗 {video_url}")
        else:
            notify_telegram(f"✅ <b>Video ban kar YouTube pe upload ho gaya!</b>\n🎬 {title}\n🔗 {video_url}")

        return video_url
    except Exception as e:
        print(f"❌ Upload Failed: {e}")
        notify_telegram(f"❌ <b>YouTube upload fail</b> ho gaya.\n<code>{e}</code>")
        return None

# ==========================================
# BACKUP STOCK VIDEO (evergreen buying guide) — YouTube par private upload
# ==========================================
def stock_prompt(topic):
    return f"""
You write evergreen Hindi YouTube videos for the tech channel 'TechGlow India'.
TOPIC: {topic}

This video may be published up to two weeks later, so:
- NO prices, rupee amounts, offers, sales, dates, years, "new launch", "latest" or "best model" claims.
- NO specific product models or rankings. Explain how to choose.
- NO words like आज, अभी.
- Only well established facts. If unsure, leave it out.

Write conversational Hindi in Devanagari, 500 to 650 words, in short paragraphs.

Output strictly raw JSON:
{{"seo_title": ["Hindi title"], "video_script": "...", "seo_description": "...",
  "tags": ["..."], "hashtags": "#..."}}
"""


def create_stock_page(title, script, path):
    """Screen recording ke liye topic ka apna simple page."""
    from html import escape
    from pathlib import Path
    cards = "".join(f"<p>{escape(p.strip())}</p>" for p in script.split("\n") if p.strip())
    Path(path).write_text(
        "<!doctype html><meta charset='utf-8'><style>"
        "body{margin:0;background:#0f172a;color:#f8fafc;font-family:'Noto Sans Devanagari',sans-serif}"
        "main{max-width:900px;margin:auto;padding:60px 24px}"
        "h1{color:#facc15;font-size:44px}p{background:#1e293b;border-radius:14px;padding:24px;"
        "font-size:28px;line-height:1.7}</style>"
        f"<main><h1>{escape(title)}</h1>{cards}</main>", encoding="utf-8")
    return Path(path).resolve().as_uri()


def create_stock_thumbnail(topic, path):
    """Bina keemat wala saada thumbnail: sirf topic."""
    font_path = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf"
    img = Image.new("RGB", (1280, 720), (15, 23, 42))
    draw = ImageDraw.Draw(img)
    draw.rectangle((30, 30, 1250, 690), outline=(250, 204, 21), width=10)
    for size in range(110, 39, -5):
        font = ImageFont.truetype(font_path, size)
        lines, line = [], ""
        for word in topic.split():
            trial = f"{line} {word}".strip()
            if line and draw.textlength(trial, font=font) > 1100:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
        if len(lines) * size * 1.5 <= 600:
            break
    y = (720 - len(lines) * size * 1.5) / 2
    for i, text in enumerate(lines):
        color = (255, 255, 255) if i % 2 == 0 else (250, 204, 21)
        draw.text(((1280 - draw.textlength(text, font=font)) / 2, y), text, font=font, fill=color)
        y += size * 1.5
    img.save(path, "JPEG", quality=90)
    return path


def run_stock_pipeline(topic, direct=False):
    """direct=True: naya product na ho to evergreen video seedha agle khali slot par schedule hoti hai
    (stock me nahi jaati, YT_TOKEN_JSON me sirf upload permission kaafi hai)."""
    stock_manager.mark_topic(topic)  # fail ho to bhi agli baar doosra topic aaye
    ai_data = generate_youtube_assets_tech(topic, "", {}, prompt_override=stock_prompt(topic))
    if not ai_data:
        notify_telegram(f"❌ Stock script nahi ban paayi: {topic}")
        return
    os.makedirs("bot_outputs", exist_ok=True)
    name = f"bot_outputs/stock_{int(time.time())}"
    titles = ai_data.get("seo_title")
    title = titles[0] if isinstance(titles, list) and titles else topic
    script = ai_data["video_script"]
    page = create_stock_page(title, script, f"{name}.html")
    if not generate_male_voice(script, f"{name}.mp3") or \
            not create_video(f"{name}.mp3", page, title, f"{name}.mp4", script):
        notify_telegram(f"❌ Stock video nahi ban paaya: {topic}")
        return
    thumb = create_stock_thumbnail(topic, f"{name}.jpg")
    description = f"{ai_data.get('seo_description', '')}\n\n{ai_data.get('hashtags', '')}"
    url = upload_to_youtube(f"{name}.mp4", title, description, ai_data.get("tags", []),
                            thumbnail_path=thumb, stock=not direct)
    if not url:
        if direct:
            raise RuntimeError("Evergreen video YouTube pe upload nahi ho paayi.")
        return
    if direct:
        return
    stock_manager.add(url.rsplit("/", 1)[-1], title, topic)
    notify_telegram(f"📦 Stock: {len(stock_manager.items())}/{stock_manager.TARGET}")


# ==========================================
# MAIN FUNCTION
# ==========================================
def main():
    print("=" * 50)
    print("🚀 TechGlow India - Tech Review Auto Bot")
    print("=" * 50)

    stock_topic = os.getenv("STOCK_TOPIC", "").strip()
    if stock_topic:
        run_stock_pipeline(stock_topic, direct=os.getenv("STOCK_DIRECT", "").strip() == "1")
        return

    import sys
    post_url = os.getenv("ARTICLE_URL", "").strip()
    if not post_url and len(sys.argv) > 1:
        post_url = sys.argv[1].strip()
    if not post_url:
        post_url = input("\n🔗 Enter Tech Review Post URL: ").strip()
    if not post_url:
        notify_telegram("⚠️ Koi article URL provide nahi hui.")
        return

    notify_telegram(f"🚀 <b>Tech review video automation shuru hua</b>\n🔗 {post_url}")

    blog_title, blog_content, specs = extract_tech_review_content(post_url)
    if not blog_content:
        notify_telegram(f"❌ Article scrape fail/short content.\n🔗 {post_url}")
        return

    # site ke product ka naam, specs aur keemat products.json se (page text se andaza nahi)
    product = product_video.find_product(post_url)
    if product:
        blog_title = product_video.short_name(product)
        specs = product_video.page_specs(product)

    ai_data = generate_youtube_assets_tech(blog_title, blog_content, specs, product=product)
    if not ai_data:
        notify_telegram("❌ AI script generation fail ho gaya, video nahi banaya.")
        return

    output_dir = "bot_outputs"
    os.makedirs(output_dir, exist_ok=True)

    filename_base = re.sub(r'[^\w\s-]', '', blog_title)[:30].strip().replace(" ", "_")
    txt_file = os.path.join(output_dir, f"{filename_base}_package.txt")
    audio_file = os.path.join(output_dir, f"{filename_base}_audio.mp3")
    video_file = os.path.join(output_dir, f"{filename_base}_video.mp4")

    titles = ai_data.get("seo_title", [])
    selected_title = titles[0] if isinstance(titles, list) and titles else blog_title

    seo_desc = f"{ai_data.get('seo_description', '')}\n\n{ai_data.get('hashtags', '')}"
    tags = ai_data.get("tags", [])

    with open(txt_file, "w", encoding="utf-8") as f:
        f.write("=== TECH REVIEW CONTENT PACKAGE ===\n\n")
        f.write(f"SELECTED TITLE: {selected_title}\n\n")
        f.write("--- SPECIFICATIONS ---\n")
        for k, v in specs.items():
            f.write(f"{k}: {v}\n")
        f.write("\n--- SCRIPT ---\n")
        f.write(f"{ai_data.get('video_script')}\n\n")
        f.write("--- SEO DESCRIPTION ---\n")
        f.write(f"{seo_desc}\n\n")

    print(f"🎉 Package Saved: {txt_file}")

    # ----- Optional AI Thumbnail (OFF by default) -----
    thumb_path = None
    if THUMBNAIL_UPLOAD_ENABLED:
        print("🟢 Custom thumbnail upload is ON; generating Gemini thumbnail...")
        thumb_file = os.path.join(output_dir, f"{filename_base}_thumb.jpg")
        thumbnail_product_images = extract_product_images(
            post_url, max_images=1, product_title=blog_title
        )
        real_product_image = thumbnail_product_images[0] if thumbnail_product_images else None
        price_for_thumb = ""
        for k, v in specs.items():
            if "price" in k.lower() or "₹" in str(v):
                m = re.search(r"₹[\d,]+", str(v))
                if m:
                    price_for_thumb = m.group()
                    break

        thumb_path = generate_youtube_thumbnail(
            product_name=blog_title,
            price=price_for_thumb,
            specs=specs,
            output_path=thumb_file,
            product_image_path=real_product_image,
        )
        if thumb_path:
            print(f"✅ Thumbnail ready: {thumb_path}")
        else:
            print("⚠️ Thumbnail generation failed; video will upload without custom thumbnail.")
    else:
        print("⚪ Custom thumbnail upload is OFF; skipping Gemini thumbnail generation.")

    script_text = ai_data.get("video_script", "")
    if product:
        parts, real_sections = product_video.sections(ai_data)
        if real_sections:
            script_text = "\n\n".join(text for _, text in parts)
    audio_ok = generate_male_voice(script_text, audio_file)

    if not audio_ok or not os.path.exists(audio_file):
        print("⚠️ Automation ruk gaya: audio nahi ban paayi.")
        return

    video_created = False
    if product:
        video_created, chapter_text = product_video.create_video(
            product, post_url, ai_data, audio_file, video_file, MAX_VIDEO_SECONDS)
        if video_created:
            seo_desc = product_video.description(product, seo_desc, chapter_text)
        else:
            notify_telegram("⚠️ Slide video nahi bana, purana webpage wala video ban raha hai.")
    if not video_created:
        video_created = create_video(audio_file, post_url, selected_title, video_file, script_text)
    if not video_created or not os.path.exists(video_file):
        notify_telegram("❌ Video build fail ho gaya, YouTube upload skip.")
        return

    video_url = upload_to_youtube(
        video_file, selected_title, seo_desc, tags, thumbnail_path=thumb_path
    )

    if not video_url:
        raise RuntimeError(
            "YouTube upload failed. Upar ka asli error dekhein: invalid_grant = YT_TOKEN_JSON secret "
            "me naya token daalein; uploadLimitExceeded = channel ki upload limit poori ho gayi."
        )

    print("\n✅ Process Finished!")
    print(f"📹 YouTube: {video_url}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        err_text = traceback.format_exc()[-2500:]
        print(f"❌ FATAL ERROR: {e}\n{err_text}")
        notify_telegram(f"❌ <b>Automation CRASH ho gaya</b>\n<code>{e}</code>")
        raise
