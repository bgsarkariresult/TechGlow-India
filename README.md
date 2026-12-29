# TechGlow-India (TechGlow India टेक रिव्यू वीडियो बॉट)

प्रोडक्ट रिव्यू पेज से हिंदी वीडियो बनाकर YouTube पर डालता है। GitHub Actions पर चलता है। प्रोडक्ट साइट: `bgtechlab.github.io/bgtech`

## Workflows (`.github/workflows/`)

| Workflow | कब चलता है | क्या करता है |
|---|---|---|
| `tech-review-bot.yml` | हाथ से (`article_url`, या खाली + `auto=true`), या हर 5 मिनट का cron जो Telegram का लिंक उठाता है | `tech_review_bot.py`: रिव्यू वीडियो → YouTube |
| `stock.yml` (Backup Stock) | cron दिन में 1 बार (रात 23:55 IST) + हर वीडियो रन के बाद | बैकअप वीडियो भरना/लगाना |
| `title-doctor.yml` (Title Doctor) | दिन में 4 बार / हाथ से | public वीडियो का title बदलता है: 1 घंटे पर 50 से कम, 24 घंटे पर 100 से कम, 48 घंटे पर 200 से कम views (72 घंटे तक 3 बार; 7-14 दिन पुराने, 200 से कम views वालों को सिर्फ़ रविवार को चौथी बार); आख़िरी बदलाव के 48 घंटे बाद रिपोर्ट |
| `static.yml` | push / हाथ से | GitHub Pages |

`auto=true`: खाली लिंक पर बॉट साइट की `data/products.json` से सबसे नया प्रोडक्ट (30 दिन तक पुराना) चुनता है। बन चुके प्रोडक्ट `auto_done.json` में हैं।

## फ़ाइलें

| फ़ाइल | काम |
|---|---|
| `tech_review_bot.py` | मुख्य बॉट: पेज/स्पेक्स, AI स्क्रिप्ट, आवाज़, फ़ोटो + captions वाला वीडियो, YouTube upload, stock pipeline |
| `product_video.py` | साइट के प्रोडक्ट का वीडियो: वेबसाइट का smooth स्क्रॉल (बड़े अक्षर, बिना header, बोले जा रहे हिस्से पर रुकता है), प्रोडक्ट फ़ोटो अलग-अलग effect के साथ, sound effects (click, whoosh, ding), हिंदी caption, धीमा संगीत (`assets/music.mp3` हो तो वही, वरना खुद बनी धुन), chapters और खरीदने का लिंक। फ़ेल हो या प्रोडक्ट साइट का न हो तो पुराना स्क्रॉल वाला वीडियो |
| `auto_article.py` | `auto=true` पर नया प्रोडक्ट चुनना |
| `telegram_check_tech.py` | Telegram से लिंक; offset `.telegram_offset` में |
| `thumbnail_gen.py` | थंबनेल (3 रोटेटिंग स्टाइल, प्रोडक्ट cutout + टेक्स्ट)। चेहरे की फ़ोटो `assets/faces/` से, जो रिपो में नहीं है। थंबनेल upload डिफ़ॉल्ट बंद (`THUMBNAIL_UPLOAD_ENABLED=true` से चालू) |
| `techglow_patch.py` | पुराने पैच के नोट्स (paste blocks), सीधे चलाने की फ़ाइल नहीं |
| `stock_manager.py`, `stock_topics.txt`, `stock_topic_history.txt` | बैकअप स्टॉक |
| `yt_schedule.py` | YouTube के खाली time slot |
| `kokoro_voice.py` | मुख्य आवाज़ (Kokoro `hm_omega`, 1.25x); backup Edge TTS Madhur → gTTS |
| `title_doctor.py` | कम views वाले वीडियो का title बदलना; रिकॉर्ड `title_state.json` (BG Automation dashboard में दिखता है); सिर्फ़ सुझाव चाहिए तो repo variable `TITLE_DOCTOR_MODE` = `dry` |
| `get_token.py` | YouTube token बनाना (PC पर) |

State (बॉट खुद बदलता है): `auto_done.json`, `yt_slots/`, `stock/`, `.telegram_offset`

## शेड्यूल और स्टॉक

- YouTube slots: 09:00, 19:00 IST (`YT_SCHEDULE_TIMES`); वीडियो private अपलोड होकर slot पर public होता है।
- Backup Stock: evergreen buying-guide वीडियो PRIVATE रखे जाते हैं (लक्ष्य 6)। slot पर नया वीडियो न हो तो stock वाला public होता है; stock पूरा हो तो रोज़ 19:00 पर सबसे पुराना जाता है; 15 दिन से पुराना publish नहीं।
- नए stock के विषय `stock_topics.txt` से (हर लाइन एक evergreen विषय, कीमत/ऑफ़र वाले नहीं)।
- Token में `youtube` permission चाहिए: `python get_token.py`, फिर `token.json` को secret `YT_TOKEN_JSON` में डालें।

## AI और Secrets

Gemini (3 keys, मॉडल क्रम `GEMINI_MODELS`: `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.6-flash`) → Groq। Secrets (सिर्फ़ नाम): `GEMINI_API_KEY_1/2/3`, `GROQ_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `YT_CLIENT_SECRETS_JSON`, `YT_TOKEN_JSON`

`README_SETUP_tech_review.md` पुराना सेटअप-गाइड है।

## समस्या आए तो

- `invalid_grant`: token एक्सपायर; नया `YT_TOKEN_JSON` बनाएँ।
- Gemini `503` / `429`: व्यस्त या quota ख़त्म; Groq पर चला जाता है।
- रन हरा दिखे तब भी Telegram देखें।

## काम का इतिहास

- 2026-12-22: README लिखा (कोड पढ़कर)।
- 2026-12-24: Title Doctor जोड़ा (auto mode, Groq backup)।
- 2026-12-24: Gemini मॉडल का नया क्रम: `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.6-flash`। एक मॉडल सारी keys पर आज़माया जाता है, फिर अगला। workflow में `GEMINI_MODELS` से क्रम बदल सकते हैं। नकली API जवाब से जाँचा; असली रन पर जाँच बाकी।
- 2026-12-24: Title Doctor का नया नियम: 1 घंटा/50, 24 घंटे/100, 48 घंटे/200; 3 बार तक; colon के दोनों तरफ़ space। नकली डेटा से जाँचा।\n
- 2026-12-25: Backup Stock का हर 30 मिनट वाला cron हटाया; अब cron सिर्फ़ रात 23:55 IST पर (refill)। खाली slot की जाँच वीडियो रन के अंत में पहले की तरह होती है।
- 2026-12-25: Title Doctor अब दिन में 4 बार चलता है (IST 05:53, 11:53, 17:53, 23:53)।
- 2026-12-26: वेबपेज स्क्रॉल की जगह स्लाइड वाला वीडियो (`product_video.py`), धीमा संगीत, chapters, description में खरीदने का लिंक। कटा हुआ नाम ("V-Guard" → "V") और गलत audio स्पेक ठीक; कीमत न मिले तो अब `₹2,699` नहीं माना जाता। नकली AI जवाब और असली Kokoro आवाज़ से एक लोकल रन पूरा हुआ (प्रोडक्ट फ़ोटो के बिना); फ़्रेम देखकर जाँच और असली रन पर जाँच बाकी।
- 2026-12-26: अलग हिंदी स्लाइडें हटाईं; अब स्लाइड वेबसाइट के स्क्रीनशॉट से, बीच में प्रोडक्ट फ़ोटो और क्लिक की आवाज़। सिर्फ़ syntax जाँचा; टेस्ट वीडियो मालिक बनाकर जाँचेंगे।
- 2026-12-26: स्क्रीनशॉट स्लाइड हटाकर smooth स्क्रॉल; एक ही फ़ोटो अलग effect के साथ; sound effects जोड़े। लोकल छोटा क्लिप बनाकर फ़्रेम जाँचे (नकली फ़ोटो और टोन आवाज़ के साथ); असली रन पर जाँच बाकी।
- 2026-12-27: रोज़ YouTube token जाँच जोड़ी (`yt-check.yml`)।
- 2026-12-27: Title Doctor में 7 दिन वाली जाँच जोड़ी (200 से कम views)। हर नए public वीडियो पर सवाल वाला comment (`ai-agent` रेपो का `comment_bot.py`, इसी workflow में; बंद करने को repo variable `COMMENT_BOT` = `off`)। comment तभी चलेगा जब token में `youtube.force-ssl` हो (`get_token.py` से नया token)। नकली डेटा से टेस्ट; असली रन पर जाँच बाकी।
- 2026-12-27: Title Doctor का 7 दिन वाला बदलाव अब सिर्फ़ रविवार (IST) को; 1, 24, 48 घंटे वाले पहले जैसे। नकली तारीखों से टेस्ट।
- 2026-12-29: Title Doctor अब "Test & Compare" वाले वीडियो को छोड़कर आगे बढ़ता है (पहले पूरा रन fail होता था)।
