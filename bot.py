import asyncio
import html
import io
import json
import os
import re
import tempfile
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile
import edge_tts
from google import genai
from google.genai import types as gtypes

BOT_TOKEN = os.environ.get("BOT_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
PORT = int(os.environ.get("PORT", 10000))
MODEL_NAME = "gemini-3.5-flash-lite"

VOICES = {
    "female": "en-US-JennyNeural",
    "male": "en-US-GuyNeural",
}

ENG_SYLLABUS = {
    "A1": [
        "Verb 'to be' & Personal/Possessive Pronouns",
        "Present Simple & Adverbs of Frequency",
        "Articles (a / an / the) & Plurals",
        "There is / There are & Prepositions (in, on, at)",
        "Present Continuous vs Present Simple",
        "Past Simple (Regular, Irregular, was/were)",
        "Let's / Shall we / Can / Would like (Taklif va istak)",
        "Word Order & Basic Word Formation (A1)",
    ],
    "A2": [
        "Too / Enough / Very (Me'yor va daraja)",
        "May / Might / Could / Should / Must / Have to",
        "Past Continuous vs Past Simple",
        "Present Perfect (already, yet, just, ever, never, for, since)",
        "Future: will vs be going to vs Present Continuous",
        "Comparatives, Superlatives & as...as",
        "Some / Any / Much / Many / A lot of / A few / A little",
        "So / Because / But / Although / However (Bog'lovchilar)",
        "Word Formation: Prefixes & Suffixes (A2)",
    ],
    "B1": [
        "So...that / Such...that / Too...to / Enough...to",
        "Either...or / Neither...nor / Both...and",
        "Used to / Be used to / Get used to",
        "Conditionals (Zero, First, Second) & Unless",
        "Passive Voice (Present, Past, Future)",
        "Reported Speech (say/tell, ask, commands)",
        "Relative Clauses (who, which, that, whose, where)",
        "Gerund (-ing) vs Infinitive (to + V)",
        "Word Formation: Noun / Verb / Adj / Adv families",
    ],
    "B2": [
        "Had better / Would rather / It's time",
        "Third & Mixed Conditionals / As long as / Provided that",
        "Despite / In spite of / Even though / Whereas",
        "Past Perfect & Past Perfect Continuous",
        "Modals of Deduction (must/might/can't have + V3)",
        "Causative (have / get something done)",
        "Wish / If only (Past & Present regrets)",
        "Phrasal Verbs & Dependent Prepositions",
        "Word Formation: Academic & Negative Prefixes (B2)",
    ],
    "C1": [
        "Inversion (Not only..., Never have I..., Little did...)",
        "Cleft Sentences (It was... / What I need is...)",
        "Participle Clauses (Having done..., Seen from...)",
        "Subjunctive & Formal Structures (suggest that he be...)",
        "Advanced Discourse Markers (Furthermore, Albeit, Hence)",
        "No matter what / Whichever / Whenever / However",
        "Word Formation: C1 Compound & Nuanced Forms",
    ],
    "C2": [
        "Ellipsis & Substitution (so, neither, do so, one)",
        "Fronting & Stylistic Inversion",
        "Nuanced Modality & Hedging (would seem, might well)",
        "Complex Concessive Clauses (Much as..., Try as I might)",
        "Idiomatic & Academic Register Mastery",
        "Word Formation: Rare Affixes & Precision (C2)",
    ],
}

user_cfg = {}             # uid -> {gender, rate}
eng_stats = {}            # uid -> {points, done_grammar: set, listening: int, writing: int}
eng_listening_wait = {}   # uid -> {level, topic, transcript, translation}
eng_writing_wait = {}     # uid -> {level, task}
eng_grammar_wait = {}     # uid -> {level, topic}
eng_lesson_cache = {}     # uid -> {level, topic, examples_en}

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def clear_states(uid: int):
    eng_listening_wait.pop(uid, None)
    eng_writing_wait.pop(uid, None)
    eng_grammar_wait.pop(uid, None)


def get_cfg(uid: int) -> dict:
    return user_cfg.setdefault(uid, {"gender": "female", "rate": "+0%"})


def get_stats(uid: int) -> dict:
    return eng_stats.setdefault(uid, {"points": 0, "done_grammar": set(), "listening": 0, "writing": 0})


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🟢 A1 (Beginner)", callback_data="eng:lvl:A1"),
            InlineKeyboardButton(text="🟢 A2 (Elementary)", callback_data="eng:lvl:A2"),
        ],
        [
            InlineKeyboardButton(text="🟡 B1 (Intermediate)", callback_data="eng:lvl:B1"),
            InlineKeyboardButton(text="🟡 B2 (Upper-Int)", callback_data="eng:lvl:B2"),
        ],
        [
            InlineKeyboardButton(text="🔴 C1 (Advanced)", callback_data="eng:lvl:C1"),
            InlineKeyboardButton(text="🔴 C2 (Proficiency)", callback_data="eng:lvl:C2"),
        ],
        [
            InlineKeyboardButton(text="🏆 Reytingim", callback_data="eng:rating"),
            InlineKeyboardButton(text="⚙️ Ovoz / Tezlik", callback_data="eng:settings"),
        ],
    ])


def level_menu_kb(lvl: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📖 Grammatika & Gap qurish ({lvl})", callback_data=f"eng:gramlist:{lvl}")],
        [
            InlineKeyboardButton(text=f"🎧 Listening ({lvl})", callback_data=f"eng:listen:{lvl}"),
            InlineKeyboardButton(text=f"✍️ Writing ({lvl})", callback_data=f"eng:write:{lvl}"),
        ],
        [InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="eng:home")],
    ])


def settings_kb(uid: int) -> InlineKeyboardMarkup:
    c = get_cfg(uid)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=("✅ " if c["gender"] == "female" else "") + "👩 Jenny (US)", callback_data="cfg:gender:female"),
            InlineKeyboardButton(text=("✅ " if c["gender"] == "male" else "") + "👨 Guy (US)", callback_data="cfg:gender:male"),
        ],
        [
            InlineKeyboardButton(text=("✅ " if c["rate"] == "-15%" else "") + "0.85x (Sekin)", callback_data="cfg:rate:-15%"),
            InlineKeyboardButton(text=("✅ " if c["rate"] == "+0%" else "") + "1x (Normal)", callback_data="cfg:rate:+0%"),
            InlineKeyboardButton(text=("✅ " if c["rate"] == "+15%" else "") + "1.15x (Tez)", callback_data="cfg:rate:+15%"),
        ],
        [InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="eng:home")],
    ])


async def tts_to_bytes(text: str, voice: str, rate: str = "+0%") -> bytes:
    buf = io.BytesIO()
    comm = edge_tts.Communicate(text, voice=voice, rate=rate)
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf.write(chunk["data"])
    return buf.getvalue()


async def send_audio(message: types.Message, audio_bytes: bytes, title: str):
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name
    try:
        await message.answer_audio(audio=FSInputFile(tmp_path, filename=f"{title}.mp3"), title=title, performer="English AI Master")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


async def send_long(message: types.Message, text: str, reply_markup=None):
    parts = [text[i : i + 3900] for i in range(0, len(text), 3900)] or [text]
    for idx, part in enumerate(parts):
        rm = reply_markup if idx == len(parts) - 1 else None
        try:
            await message.answer(part, parse_mode="HTML", reply_markup=rm)
        except Exception:
            await message.answer(re.sub(r"<[^>]+>", "", part), reply_markup=rm)


async def ask_gemini(prompt: str, extra_parts: list = None) -> str:
    if not genai_client:
        raise RuntimeError("GEMINI_API_KEY ulanmagan!")
    resp = await asyncio.to_thread(
        genai_client.models.generate_content,
        model=MODEL_NAME,
        contents=[prompt] + (extra_parts or []),
    )
    return (resp.text or "").strip()


def parse_json(raw: str):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    return json.loads(cleaned)


@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    clear_states(message.from_user.id)
    await message.answer(
        "🇬🇧 <b>English AI Master (A1 → C2) botiga xush kelibsiz!</b>\n\n"
        "• 📖 <b>Grammatika & Gap qurish:</b> A1–C2 barcha qoidalar + <i>let's, may, too, enough, so/such, either/neither</i> va boshqalar\n"
        "• 🎧 <b>Listening:</b> Audio eshitasiz → ovozli/matnli aytib berasiz → tekshiruv + asl matn chiqadi\n"
        "• ✍️ <b>Writing & Quiz:</b> Amaliyot, xato tuzatish va 🏆 <b>Reyting</b>\n"
        "• 🔍 <b>Tezkor qidiruv:</b> Istalgan inglizcha so'z yoki qoidani (masalan, <code>enough</code> yoki <code>let's</code>) shunchaki yozib yuboring!\n\n"
        "Darajangizni tanlang:",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


@dp.callback_query(F.data.startswith("cfg:"))
async def cb_cfg(cb: types.CallbackQuery):
    _, k, v = cb.data.split(":", 2)
    get_cfg(cb.from_user.id)[k] = v
    await cb.message.edit_reply_markup(reply_markup=settings_kb(cb.from_user.id))
    await cb.answer("Saqlandi ✅")


@dp.callback_query(F.data.startswith("eng:"))
async def cb_eng(cb: types.CallbackQuery):
    parts = cb.data.split(":")
    action = parts[1]
    uid = cb.from_user.id
    cfg = get_cfg(uid)

    if action == "home":
        clear_states(uid)
        await cb.message.answer("🇬🇧 <b>Darajangizni tanlang:</b>", parse_mode="HTML", reply_markup=main_menu_kb())
        await cb.answer()

    elif action == "settings":
        await cb.message.answer("⚙️ <b>Ovoz va tezlik sozlamalari:</b>", parse_mode="HTML", reply_markup=settings_kb(uid))
        await cb.answer()

    elif action == "rating":
        st = get_stats(uid)
        pts = st["points"]
        rank = (
            "🥉 Beginner" if pts < 50 else
            "🥈 Elementary+" if pts < 150 else
            "🥇 Intermediate" if pts < 300 else
            "💎 Advanced Master"
        )
        total = sum(len(v) for v in ENG_SYLLABUS.values())
        await cb.message.answer(
            f"🏆 <b>Sizning English Reytingingiz</b>\n\n"
            f"⭐ Umumiy ball: <b>{pts}</b>\n"
            f"🎖️ Unvon: <b>{rank}</b>\n"
            f"📖 Yopilgan mavzular: <b>{len(st['done_grammar'])} / {total}</b>\n"
            f"🎧 Listening: <b>{st['listening']}</b> | ✍️ Writing: <b>{st['writing']}</b>",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
        await cb.answer()

    elif action == "lvl":
        lvl = parts[2]
        await cb.message.answer(f"🇬🇧 <b>{lvl} darajasi</b> — bo'limni tanlang:", parse_mode="HTML", reply_markup=level_menu_kb(lvl))
        await cb.answer()

    elif action == "gramlist":
        lvl = parts[2]
        done = get_stats(uid)["done_grammar"]
        rows = [
            [InlineKeyboardButton(
                text=("✅ " if f"{lvl}:{i}" in done else "📘 ") + topic,
                callback_data=f"eng:gtopic:{lvl}:{i}",
            )]
            for i, topic in enumerate(ENG_SYLLABUS.get(lvl, []))
        ]
        rows.append([InlineKeyboardButton(text=f"⬅️ {lvl} menyusi", callback_data=f"eng:lvl:{lvl}")])
        await cb.message.answer(
            f"📖 <b>{lvl} — Grammatika va gap quruvchi so'zlar:</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await cb.answer()

    elif action == "gtopic":
        lvl, idx = parts[2], int(parts[3])
        topic = ENG_SYLLABUS[lvl][idx]
        await cb.answer()
        st_msg = await cb.message.answer(f"📖 <b>{lvl}: {topic}</b> tayyorlanmoqda...", parse_mode="HTML")
        try:
            prompt = (
                f"Sen ingliz tili ustozisan. {lvl} daraja uchun '{topic}' mavzusini O'zbek tilida juda aniq, "
                "tizimli darslik qilib tushuntir.\nFaqat JSON obyekt qaytar:\n"
                "{\"lesson\": \"1) Qoida va gap tuzish formulasi\\n2) Qachon va qaysi so'zlar bilan ishlatiladi\\n"
                "3) Muhim istisnolar / so'z yasash\\n4) 5 ta inglizcha misol va o'zbekcha tarjimasi\\n"
                "5) Eng ko'p qilinadigan 2 ta xato\", "
                "\"examples_en\": \"5 ta inglizcha misol gap, nuqta bilan ajratilgan.\"}"
            )
            data = parse_json(await ask_gemini(prompt))
            eng_lesson_cache[uid] = {"level": lvl, "topic": topic, "examples_en": data.get("examples_en", "")}
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔊 Misollar audiosi", callback_data="eng:gaudio"),
                    InlineKeyboardButton(text="🧠 5 ta Quiz", callback_data=f"eng:gquiz:{lvl}:{idx}"),
                ],
                [
                    InlineKeyboardButton(text="✍️ Gap tuzib tekshirish", callback_data=f"eng:gprac:{lvl}:{idx}"),
                    InlineKeyboardButton(text="✅ Yopildi (+10 ball)", callback_data=f"eng:gdone:{lvl}:{idx}"),
                ],
                [InlineKeyboardButton(text=f"⬅️ {lvl} mavzulari", callback_data=f"eng:gramlist:{lvl}")],
            ])
            await st_msg.delete()
            await send_long(cb.message, f"📘 <b>{lvl} — {html.escape(topic)}</b>\n\n{html.escape(data.get('lesson', ''))}", kb)
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Xatolik: {e}")

    elif action == "gaudio":
        cache = eng_lesson_cache.get(uid)
        if not cache or not cache.get("examples_en"):
            await cb.answer("Avval mavzuni oching.", show_alert=True)
            return
        await cb.answer()
        st_msg = await cb.message.answer("🔊 Inglizcha Native audio yozilmoqda...")
        try:
            audio = await tts_to_bytes(cache["examples_en"], VOICES[cfg["gender"]], cfg["rate"])
            await send_audio(cb.message, audio, f"{cache['level']} - {cache['topic'][:25]}")
            await st_msg.delete()
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Audio xatoligi: {e}")

    elif action == "gquiz":
        lvl, idx = parts[2], int(parts[3])
        topic = ENG_SYLLABUS[lvl][idx]
        await cb.answer()
        st_msg = await cb.message.answer("🧠 5 ta test tuzilmoqda...")
        try:
            prompt = (
                f"Ingliz tili {lvl} daraja, '{topic}' bo'yicha 5 ta test tuz. Faqat JSON massiv qaytar: "
                "[{\"q\": \"Inglizcha savol (250 belgigacha)\", \"options\": [\"A\", \"B\", \"C\", \"D\"], "
                "\"correct\": 0, \"exp\": \"O'zbekcha qisqa izoh (180 belgigacha)\"}]"
            )
            for q in parse_json(await ask_gemini(prompt))[:5]:
                opts = [str(o)[:95] for o in q.get("options", [])[:4]]
                if len(opts) >= 2:
                    corr = int(q.get("correct", 0))
                    corr = corr if 0 <= corr < len(opts) else 0
                    await cb.message.answer_poll(
                        question=str(q.get("q", ""))[:290],
                        options=opts,
                        type="quiz",
                        correct_option_id=corr,
                        explanation=str(q.get("exp", ""))[:195] or None,
                        is_anonymous=False,
                    )
            await st_msg.delete()
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Quiz xatoligi: {e}")

    elif action == "gprac":
        lvl, idx = parts[2], int(parts[3])
        topic = ENG_SYLLABUS[lvl][idx]
        clear_states(uid)
        eng_grammar_wait[uid] = {"level": lvl, "topic": topic}
        await cb.answer()
        await cb.message.answer(
            f"✍️ <b>Amaliyot — {lvl}: {html.escape(topic)}</b>\n\n"
            "Shu qoida bo'yicha 2–3 ta inglizcha gap yozing (yoki <b>Voice</b> qilib ayting) — tekshirib ball beraman!",
            parse_mode="HTML",
        )

    elif action == "gdone":
        lvl, idx = parts[2], int(parts[3])
        st = get_stats(uid)
        key = f"{lvl}:{idx}"
        if key not in st["done_grammar"]:
            st["done_grammar"].add(key)
            st["points"] += 10
            await cb.answer("✅ Yopildi! +10 ball", show_alert=True)
        else:
            await cb.answer("Allaqachon yopilgan ✅")

    elif action == "listen":
        lvl = parts[2]
        await cb.answer()
        clear_states(uid)
        st_msg = await cb.message.answer(f"🎧 <b>{lvl}</b> Listening audiosi tayyorlanmoqda...", parse_mode="HTML")
        try:
            prompt = (
                f"Create an engaging English Listening passage for {lvl} level (50-85 words for A1-A2, "
                "90-140 words for B1-C2). Natural spoken English. "
                "Return ONLY JSON: {\"topic\": \"Short title\", \"transcript\": \"English text\", "
                "\"translation\": \"O'zbekcha tarjimasi\"}"
            )
            data = parse_json(await ask_gemini(prompt))
            transcript = data["transcript"].strip()
            eng_listening_wait[uid] = {
                "level": lvl,
                "topic": data.get("topic", "Listening"),
                "transcript": transcript,
                "translation": data.get("translation", ""),
            }
            audio = await tts_to_bytes(transcript, VOICES[cfg["gender"]], cfg["rate"])
            await send_audio(cb.message, audio, f"Listening {lvl} - {data.get('topic', '')[:20]}")
            await st_msg.delete()
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📄 Matnni hozir ko'rish", callback_data="eng:show_trans")],
                [InlineKeyboardButton(text=f"🔄 Yangi Listening ({lvl})", callback_data=f"eng:listen:{lvl}")],
            ])
            await cb.message.answer(
                f"🎧 <b>Listening ({lvl}) — {html.escape(data.get('topic', ''))}</b>\n\n"
                "Audioni tinglang. Matn hozircha <b>yashirin</b>!\n"
                "🎙️ Eshitganingizni <b>ovozli xabar (Voice)</b> yoki <b>matn</b> qilib aytib bering — "
                "shundan so'ng <b>tekshiruv natijasi</b> va <b>asl matn (Transcript)</b> chiqadi!",
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Listening xatoligi: {e}")

    elif action == "show_trans":
        data = eng_listening_wait.pop(uid, None)
        await cb.answer()
        if not data:
            await cb.message.answer("Faol Listening topilmadi.")
            return
        await send_long(
            cb.message,
            f"📄 <b>Asl matn ({data['level']}):</b>\n{html.escape(data['transcript'])}\n\n"
            f"🇺🇿 <b>Tarjimasi:</b>\n{html.escape(data['translation'])}",
            level_menu_kb(data["level"]),
        )

    elif action == "write":
        lvl = parts[2]
        await cb.answer()
        clear_states(uid)
        st_msg = await cb.message.answer(f"✍️ <b>{lvl}</b> Writing topshirig'i tuzilmoqda...", parse_mode="HTML")
        try:
            prompt = (
                f"Ingliz tili {lvl} daraja uchun 1 ta qiziqarli Writing topshirig'i ber "
                "(O'zbek tilida tushuntirib, nechta so'z yozish kerakligini ham ayt)."
            )
            task = await ask_gemini(prompt)
            eng_writing_wait[uid] = {"level": lvl, "task": task}
            await st_msg.delete()
            await send_long(
                cb.message,
                f"✍️ <b>Writing ({lvl}):</b>\n\n{html.escape(task)}\n\n📝 <i>Javobingizni ingliz tilida yozib yuboring!</i>",
            )
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Writing xatoligi: {e}")


async def check_listening(message: types.Message, answer_text: str = None, audio_part=None):
    uid = message.from_user.id
    data = eng_listening_wait.pop(uid, None)
    if not data:
        return
    st_msg = await message.answer("🔍 Listening javobingiz tekshirilmoqda...")
    try:
        user_ans = f"TALABA JAVOBI: {answer_text}" if answer_text else "TALABA JAVOBI: (ovozli xabarda)"
        prompt = (
            f"Talaba {data['level']} darajadagi inglizcha Listening audiosini eshitib aytib berdi. "
            "Asl matn bilan solishtirib O'zbek tilida baho ber:\n"
            "1) 📊 Tushunish foizi (0-100%)\n2) ✅ To'g'ri ilg'agan joylari\n"
            "3) ⚠️ O'tkazib yuborgan joylari\n4) 💡 1 ta maslahat\n\n"
            f"ASL TRANSCRIPT:\n{data['transcript']}\n\n{user_ans}"
        )
        feedback = await ask_gemini(prompt, extra_parts=[audio_part] if audio_part else None)
        st = get_stats(uid)
        st["listening"] += 1
        st["points"] += 15
        await st_msg.delete()
        await send_long(
            message,
            f"🎧 <b>Listening tekshiruvi ({data['level']}) — +15 ball!</b>\n\n{html.escape(feedback)}\n\n"
            f"━━━━━━━━━━━━━━\n📄 <b>ASL MATN (Transcript):</b>\n{html.escape(data['transcript'])}\n\n"
            f"🇺🇿 <b>Tarjimasi:</b>\n{html.escape(data['translation'])}",
            level_menu_kb(data["level"]),
        )
    except Exception as e:
        await st_msg.edit_text(f"⚠️ Xatolik: {e}")


@dp.message(F.voice)
async def handle_voice(message: types.Message):
    uid = message.from_user.id
    buf = io.BytesIO()
    await bot.download(message.voice, destination=buf)
    audio_part = gtypes.Part.from_bytes(data=buf.getvalue(), mime_type="audio/ogg")

    if uid in eng_listening_wait:
        await check_listening(message, audio_part=audio_part)
        return
    if uid in eng_grammar_wait:
        data = eng_grammar_wait.pop(uid)
        st_msg = await message.answer("🔍 Ovozli gaplaringiz tekshirilmoqda...")
        try:
            prompt = (
                f"Talaba {data['level']} darajadagi '{data['topic']}' mavzusi bo'yicha ovozli xabarda inglizcha gaplar aytdi. "
                "O'zbek tilida grammatika va talaffuzini tekshirib, to'g'ri variantini yozib ber."
            )
            fb = await ask_gemini(prompt, extra_parts=[audio_part])
            get_stats(uid)["points"] += 10
            await st_msg.delete()
            await send_long(message, f"✅ <b>Tekshiruv (+10 ball):</b>\n\n{html.escape(fb)}", level_menu_kb(data["level"]))
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Xatolik: {e}")
        return

    await message.answer("🎧 Avval Listening yoki Grammatika amaliyotini tanlang.", reply_markup=main_menu_kb())


@dp.message(F.text)
async def handle_text(message: types.Message):
    if message.text.startswith("/"):
        return
    uid = message.from_user.id
    txt = message.text.strip()

    if uid in eng_listening_wait:
        await check_listening(message, answer_text=txt)
        return

    if uid in eng_writing_wait:
        data = eng_writing_wait.pop(uid)
        st_msg = await message.answer("✍️ Writing ishingiz tekshirilmoqda...")
        try:
            prompt = (
                f"Talaba {data['level']} Writing topshirig'ini bajardi. O'zbek tilida bahola:\n"
                "1) 📊 Baho (10 ballik)\n2) ❌ Xatolar (xato -> to'g'ri)\n3) ✨ Yaxshilangan (Improved) matn\n\n"
                f"TOPSHIRIQ: {data['task']}\n\nMATN:\n{txt}"
            )
            fb = await ask_gemini(prompt)
            st = get_stats(uid)
            st["writing"] += 1
            st["points"] += 15
            await st_msg.delete()
            await send_long(message, f"✍️ <b>Writing tekshiruvi (+15 ball):</b>\n\n{html.escape(fb)}", level_menu_kb(data["level"]))
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Xatolik: {e}")
        return

    if uid in eng_grammar_wait:
        data = eng_grammar_wait.pop(uid)
        st_msg = await message.answer("🔍 Gaplaringiz tekshirilmoqda...")
        try:
            prompt = (
                f"Talaba {data['level']} '{data['topic']}' bo'yicha gaplar yozdi. "
                f"O'zbek tilida xatolarini tuzatib, to'g'ri variantini ko'rsat.\n\nGAPLAR:\n{txt}"
            )
            fb = await ask_gemini(prompt)
            get_stats(uid)["points"] += 10
            await st_msg.delete()
            await send_long(message, f"✅ <b>Tekshiruv (+10 ball):</b>\n\n{html.escape(fb)}", level_menu_kb(data["level"]))
        except Exception as e:
            await st_msg.edit_text(f"⚠️ Xatolik: {e}")
        return

    # Tezkor qidiruv: foydalanuvchi istalgan inglizcha so'z yoki qoidani (masalan: enough, may, let's) yozsa
    st_msg = await message.answer(f"🔍 <b>{html.escape(txt)}</b> bo'yicha qoida tayyorlanmoqda...", parse_mode="HTML")
    try:
        prompt = (
            f"Foydalanuvchi ingliz tilidagi '{txt}' so'zi/iborasi/qoidasi qanday ishlatilishini so'radi. "
            "O'zbek tilida qisqa, aniq darslik qilib tushuntir.\nFaqat JSON obyekt qaytar:\n"
            "{\"lesson\": \"1) Ma'nosi va darajasi (A1-C2)\\n2) Gapda ishlatilish formulasi\\n"
            "3) O'xshash so'zlardan farqi\\n4) 4 ta inglizcha misol va tarjimasi\", "
            "\"examples_en\": \"4 ta inglizcha misol gap, nuqta bilan ajratilgan.\"}"
        )
        data = parse_json(await ask_gemini(prompt))
        eng_lesson_cache[uid] = {"level": "Custom", "topic": txt[:25], "examples_en": data.get("examples_en", "")}
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔊 Misollar audiosi", callback_data="eng:gaudio")],
            [InlineKeyboardButton(text="⬅️ Asosiy menyu", callback_data="eng:home")],
        ])
        await st_msg.delete()
        await send_long(message, f"🔍 <b>{html.escape(txt)}</b>\n\n{html.escape(data.get('lesson', ''))}", kb)
    except Exception as e:
        await st_msg.edit_text(f"⚠️ Xatolik: {e}")


async def start_health_server():
    app = web.Application()
    app.router.add_get("/", lambda req: web.Response(text="English AI Master Bot ishlayapti!"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN topilmadi!")
    await start_health_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
