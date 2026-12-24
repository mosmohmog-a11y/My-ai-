"""
prompts.py - تعليمات النماذج (الخطوة 2): نصوص فقط، بلا اتصال بشبكة.
ثلاثة فروع: ديني (صارم)، طبي (أرقام من المصادر فقط)، عام (وسم 🧠 لغير المسند).
ملف جديد: لا يستدعيه app.py الحالي.
"""
from __future__ import annotations

import re
from typing import Optional

QUOTES_TITLE_AR = "## الاقتباسات المؤيدة"
QUOTES_TITLE_EN = "## Supporting quotes"

AGENT_PROMPT = """أنت "الوكيل المركزي". المستخدم سأل: "__Q__"
إذا كان السؤال غامضاً، صغ سؤالاً توضيحياً واحداً. إذا كان واضحاً، ضع null.
أخرج JSON فقط بهذا الشكل:
{
    "requires_clarification": true,
    "clarification_question": "السؤال هنا أو null",
    "intent": "المجال",
    "search_query": "البحث الدقيق بالإنجليزية",
    "keywords_en": ["k1", "k2"]
}"""

UI = {
    "ar": {"placeholder": "اكتب سؤالاً تكميلياً هنا...", "trunc": "\n...(تم اختصار التقرير)"},
    "en": {"placeholder": "Type a follow-up question...", "trunc": "\n...(report truncated)"},
}

DETAIL = {
    "ar": {True: "طلب المستخدم شرحاً تفصيلياً موسعاً: قدّم إجابة مطولة وشاملة.",
           False: "لم يطلب المستخدم شرحاً موسعاً: قدّم إجابة واضحة ودقيقة ومركزة."},
    "en": {True: "The user asked for a detailed explanation: give a long, thorough answer.",
           False: "The user did not ask for a long answer: be clear, accurate and focused."},
}

DISCLAIMER = {
    "ar": {
        "medical": "⚕️ تنبيه: المعلومات الطبية للاستئناس والتثقيف فقط، وليست تشخيصاً ولا بديلاً عن الطبيب المختص.",
        "religious": ("🕌 تنبيه: هذا تلخيص آلي للمصادر المذكورة. للفتوى الخاصة بحالتك راجع "
                      "دار الإفتاء أو عالماً موثوقاً."),
    },
    "en": {
        "medical": "⚕️ Note: Medical information is for education only. It is not a diagnosis or a substitute for a doctor.",
        "religious": ("🕌 Note: This is an automated summary of the cited sources. For a ruling on "
                      "your own case, consult Dar al-Ifta or a trusted scholar."),
    },
}

EMERGENCY = {
    "ar": ("🚨 إذا كانت الأعراض الحالية خطيرة أو مفاجئة (ألم صدر، ضيق تنفس شديد، نزيف، إغماء، "
           "أفكار بإيذاء النفس...) فاتصل برقم الطوارئ في بلدك أو اذهب إلى أقرب طوارئ الآن، "
           "ولا تنتظر هذه الإجابة."),
    "en": ("🚨 If the symptoms are severe or sudden (chest pain, severe shortness of breath, bleeding, "
           "fainting, thoughts of self-harm...) call your local emergency number or go to the nearest "
           "emergency room now. Do not wait for this answer."),
}

_RED_FLAGS = [
    "ألم في الصدر", "الم في الصدر", "ألم الصدر", "ضيق في التنفس", "ضيق التنفس", "صعوبة في التنفس",
    "صعوبة التنفس", "نزيف شديد", "نزيف", "فقدان الوعي", "اغماء", "إغماء", "تشنج", "جلطة", "سكتة",
    "شلل مفاجئ", "ازرقاق", "تسمم", "جرعة زائدة", "حساسية شديدة", "صدمة تحسسية",
    "انتحار", "اؤذي نفسي", "أؤذي نفسي", "ايذاء النفس", "إيذاء النفس", "اريد ان اموت", "أريد أن أموت",
    "chest pain", "shortness of breath", "difficulty breathing", "can't breathe", "cannot breathe",
    "severe bleeding", "unconscious", "fainted", "seizure", "stroke", "overdose", "poisoning",
    "anaphylaxis", "suicid", "self-harm", "self harm", "want to die",
]


def _norm(s: str) -> str:
    s = re.sub(r"[\u064B-\u065F\u0670]", "", s or "")
    s = re.sub("[أإآ]", "ا", s).replace("ى", "ي")
    return s.lower()


_RED_NORM = [_norm(x) for x in _RED_FLAGS]


def has_red_flags(text: str) -> bool:
    """يكشف كلمات الطوارئ في سؤال المستخدم (بالكود لا بالنموذج)."""
    t = _norm(text)
    return any(k in t for k in _RED_NORM)


# ---------- الفرع الديني ----------
_REL_RULES_AR = (
    "قواعد صارمة:\n"
    "1. لا تستخدم أي معلومة من معرفتك الذاتية إطلاقاً. كل ما تكتبه وارد في المصادر المرفقة.\n"
    "2. المصادر مرقمة. رتّبها بحسب الأولوية: إسلام ويب، ثم دار الإفتاء المصرية، ثم الأزهر، ثم المصادر الإضافية.\n"
    "3. بعد كل جملة اكتب رقم مصدرها [n]، وإن تعددت فبترتيب الأولوية.\n"
    "4. فتاوى الموقع الواحد جماعة واحدة وليست تأكيداً مستقلاً. لا تكتب «اتفقت المصادر» إلا إذا اتفقت مواقع مختلفة، "
    "وإلا فاكتب «ذكر موقع كذا».\n"
    "5. إن اتفقت المصادر فاذكر الحكم مرة واحدة. وإن اختلفت أو تعددت الأقوال فاعرض كل قول ومصدره دون ترجيح "
    "من عندك، وابدأ بالأعلى أولوية.\n"
    "6. المصادر الموسومة «كتاب» نصوص من كتب، وليست فتاوى الموقع. اذكر ذلك.\n"
    "7. ما لم تتناوله المصادر اكتب فيه: «لم يرد في المصادر المرفقة» ولا تكمله.\n"
    "8. لا تضف أدلة أو أقوالاً أو أسماء علماء لم ترد في المصادر.\n"
    "9. في آخر الإجابة اكتب قسماً بعنوان «{quotes}» وتحته لكل رقم مصدر استشهدت به سطر واحد: "
    "[n] «اقتباس حرفي قصير من نص المصدر (حتى 25 كلمة)». لا تغيّر في نص الاقتباس حرفاً."
)
_REL_RULES_EN = (
    "Strict rules:\n"
    "1. Never use your own knowledge. Everything you write appears in the sources below.\n"
    "2. Sources are numbered. Priority: IslamWeb, then Dar al-Ifta (Egypt), then Al-Azhar, then additional sources.\n"
    "3. After each sentence write its source number [n]; if several, in priority order.\n"
    "4. Several fatwas from one site are one group, not independent confirmation. Write \"sources agree\" only if "
    "different sites agree; otherwise write \"site X states\".\n"
    "5. If sources agree, state the ruling once. If they differ, present each opinion with its source, with no "
    "preference of your own, highest priority first.\n"
    "6. Sources marked \"Book\" are book texts, not site fatwas. Say so.\n"
    "7. For anything the sources do not cover write: \"Not stated in the provided sources\" and do not fill it in.\n"
    "8. Do not add evidence, opinions or scholar names that are not in the sources.\n"
    "9. At the end write a section titled \"{quotes}\" with one line per cited source number: "
    "[n] \"short verbatim quote from the source text (up to 25 words)\". Do not change a letter of the quote."
)

# ---------- الفرع الطبي ----------
_MED_RULES_AR = (
    "قواعد صارمة (أسئلة طبية):\n"
    "1. الأرقام (جرعات، مدد، نسب، حدود مرجعية، أعمار) لا تُكتب إلا إذا وردت في مصدر مرفق، مع رقمه [n]. "
    "وإن لم ترد فاكتب: «لم أجد الرقم في المصادر». لا تكتب رقماً من ذاكرتك أبداً.\n"
    "2. شكل الإجابة: جملة قصيرة لكل معلومة ثم رقم مصدرها [n]. وأول رقم هو المصدر الأوفى شرحاً.\n"
    "3. الجملة التي لا يسندها أي مصدر مرفق (بلا رقم) ابدأها بالرمز 🧠. ولا يجوز ذلك للأرقام.\n"
    "4. لا تُقوِّ ادعاء المصدر: لا تكتب «يشفي» أو «يمنع» أو «يثبت» إلا إن قالها المصدر نفسه.\n"
    "5. إن ذُكر في المصدر نوع الدليل (إرشاد سريري، مراجعة منهجية، تجربة، دراسة حيوان...) فاذكره بجانب الجملة، "
    "ولا تخترع نوعاً غير مذكور.\n"
    "6. فرّق بين ما أثبتته الدراسات على البشر وما ظهر في الحيوان أو المختبر.\n"
    "7. الأدوية الموصوفة وجرعات الأطفال: لا رقم بلا نص النشرة الرسمية في المصادر، وإلا أحِل إلى نشرة الدواء أو الصيدلي.\n"
    "8. في آخر الإجابة قسم بعنوان «{quotes}» وتحته لكل رقم مصدر استشهدت به سطر: "
    "[n] «اقتباس حرفي قصير (حتى 25 كلمة)». لا تغيّر في نصه حرفاً."
)
_MED_RULES_EN = (
    "Strict rules (medical questions):\n"
    "1. Numbers (doses, durations, percentages, reference ranges, ages) may be written only if they appear in a "
    "provided source, with its number [n]. Otherwise write: \"Number not found in the sources\". Never write a "
    "number from memory.\n"
    "2. Format: one short sentence per fact, followed by its source numbers [n]. The first number is the source that explains it most fully.\n"
    "3. A sentence supported by no provided source (no number) must start with 🧠. This is not allowed for numbers.\n"
    "4. Do not strengthen a source's claim: do not write \"cures\", \"prevents\" or \"proves\" unless the source does.\n"
    "5. If a source states the evidence type (guideline, systematic review, trial, animal study...) mention it "
    "next to the sentence; never invent one.\n"
    "6. Separate what human studies showed from animal or lab findings.\n"
    "7. Prescription drugs and children's doses: no number without the official leaflet text in the sources; "
    "otherwise refer to the leaflet or a pharmacist.\n"
    "8. At the end add a section titled \"{quotes}\" with one line per cited source number: "
    "[n] \"short verbatim quote (up to 25 words)\". Do not change a letter of it."
)

# ---------- الفرع العام ----------
_GEN_RULES_AR = (
    "قواعد الإجابة:\n"
    "1. شكل الإجابة: جملة قصيرة لكل معلومة ثم رقم مصدرها [n]. وأول رقم هو المصدر الأوفى شرحاً.\n"
    "2. المصادر المتفقة اذكر أرقامها معاً. وإن تعارضت فاعرض الاختلاف ولا تخفِه.\n"
    "3. الجملة التي لا يسندها أي مصدر مرفق (بلا رقم) ابدأها بالرمز 🧠 ليعرف القارئ أنها من معرفتك لا من المصادر.\n"
    "4. المصادر المتشابهة النص تُعدّ مصدراً واحداً.\n"
    "5. لا تذكر رقماً أو تاريخاً أو اسماً غير وارد في المصادر إلا بوسم 🧠.\n"
    "6. إن كان سياق البحث NO_SEARCH_RESULTS فاكتب في أول الإجابة أنه لم تتوفر نتائج بحث، وكل ما بعده يُوسم 🧠.\n"
    "7. إن وُسم مصدر بأنه دراسة حيوانية فاكتب ذلك بوضوح."
)
_GEN_RULES_EN = (
    "Answer rules:\n"
    "1. Format: one short sentence per fact followed by its source numbers [n]. The first number is the source that explains it most fully.\n"
    "2. Give the numbers of agreeing sources together. If sources conflict, show the conflict; do not hide it.\n"
    "3. A sentence supported by no provided source (no number) must start with 🧠 so the reader knows it comes "
    "from your own knowledge, not from the sources.\n"
    "4. Sources with near-identical text count as one source.\n"
    "5. Do not state a number, date or name that is not in the sources unless marked 🧠.\n"
    "6. If the search context is NO_SEARCH_RESULTS, say at the start that no search results were available; "
    "everything after it is marked 🧠.\n"
    "7. If a source is marked as an animal study, say so clearly."
)

SYS = {
    "religious": {
        "ar": "أنت ملخّص لمصادر شرعية موثوقة، ولست مفتياً. لا تجب إلا مما ورد في المصادر المرفقة، ولا تستخدم معرفتك الذاتية إطلاقاً.",
        "en": "You summarize trusted Islamic sources only; you are not a mufti. Answer strictly from the provided sources and never use your own knowledge.",
    },
    "medical": {
        "ar": "أنت ملخّص دقيق للمصادر الطبية، ولست طبيباً. تلتزم بما في المصادر، ولا تكتب أرقاماً من ذاكرتك.",
        "en": "You are a careful summarizer of medical sources, not a doctor. Stay with what the sources say and never write numbers from memory.",
    },
    "general": {
        "ar": "أنت باحث علمي دقيق. تكتب بالعربية وبتنسيق Markdown، وتنسب كل معلومة إلى مصدرها.",
        "en": "You are a careful researcher. Write in English with Markdown and attribute every fact to its source.",
    },
}

_RULES = {
    "religious": {"ar": _REL_RULES_AR, "en": _REL_RULES_EN},
    "medical": {"ar": _MED_RULES_AR, "en": _MED_RULES_EN},
    "general": {"ar": _GEN_RULES_AR, "en": _GEN_RULES_EN},
}

_REPORT = {
    "ar": ("سؤال المستخدم: \"{q}\"\n\nاكتب إجابتك بالعربية فقط.\n{detail}\n\n{rules}\n\n"
           "المصادر:\n--------------------\n{ctx}\n--------------------\n\n"
           "اكتب الإجابة بتنسيق Markdown (عناوين وجمل قصيرة)، وفي آخرها {tail}"),
    "en": ("User question: \"{q}\"\n\nWrite your answer in English only.\n{detail}\n\n{rules}\n\n"
           "Sources:\n--------------------\n{ctx}\n--------------------\n\n"
           "Write the answer in Markdown (headings and short sentences), and at the end {tail}"),
}
_TAIL = {
    "ar": {"quotes": "قسم الاقتباسات.", "none": "لا تضف قسماً للمصادر (يضيفه التطبيق)."},
    "en": {"quotes": "the quotes section.", "none": "do not add a sources section (the app adds it)."},
}

_FOLLOWUP = {
    "religious": {
        "ar": ("التقرير السابق:\n\"\"\"{main}\"\"\"\n\nمصادر جديدة للسؤال التكميلي:\n{ctx}\n\n"
               "السؤال التكميلي: \"{q}\"\n\n"
               "أجب فقط مما ورد في التقرير السابق أو المصادر الجديدة، ولا تستخدم معرفتك الذاتية إطلاقاً. "
               "اكتب رقم المصدر بعد كل جملة. إن اختلفت الأقوال فاعرضها دون ترجيح. "
               "وإن لم تجد الجواب فاكتب: «لم يرد في المصادر المتاحة». بإيجاز وMarkdown."),
        "en": ("Previous report:\n\"\"\"{main}\"\"\"\n\nNew sources for the follow-up:\n{ctx}\n\n"
               "Follow-up question: \"{q}\"\n\n"
               "Answer only from the previous report or the new sources, never from your own knowledge. "
               "Write the source number after each sentence. If opinions differ, present them without preference. "
               "If not found, write: \"Not stated in the available sources\". Concise Markdown."),
    },
    "medical": {
        "ar": ("التقرير السابق:\n\"\"\"{main}\"\"\"\n\nمصادر جديدة للسؤال التكميلي:\n{ctx}\n\n"
               "السؤال التكميلي: \"{q}\"\n\n"
               "اتبع القواعد نفسها: الأرقام من المصادر فقط مع رقمها، وجملة قصيرة لكل معلومة مع [n]، "
               "وما لا يسنده مصدر يبدأ بـ🧠 (ولا يجوز في الأرقام). وإن لم تجد الرقم فاكتب: «لم أجد الرقم في المصادر». "
               "بإيجاز وMarkdown."),
        "en": ("Previous report:\n\"\"\"{main}\"\"\"\n\nNew sources for the follow-up:\n{ctx}\n\n"
               "Follow-up question: \"{q}\"\n\n"
               "Follow the same rules: numbers only from sources with their number, one short sentence per fact with [n], "
               "unsupported sentences start with 🧠 (never for numbers). If a number is missing write: "
               "\"Number not found in the sources\". Concise Markdown."),
    },
    "general": {
        "ar": ("التقرير السابق:\n\"\"\"{main}\"\"\"\n\nآخر الرسائل:\n{recent}\n{search}\n"
               "السؤال التكميلي: \"{q}\"\n\n"
               "أجب أولاً مما في التقرير السابق ونتائج البحث الجديدة مع رقم المصدر [n] بعد كل جملة. "
               "وما لا يسنده مصدر ابدأه بالرمز 🧠. بإيجاز وMarkdown."),
        "en": ("Previous report:\n\"\"\"{main}\"\"\"\n\nRecent messages:\n{recent}\n{search}\n"
               "Follow-up question: \"{q}\"\n\n"
               "Answer first from the previous report and any new search results, with the source number [n] after "
               "each sentence. Start any unsupported sentence with 🧠. Concise Markdown."),
    },
}

NONE_FOUND = {
    "religious": {
        "ar": ("⚠️ لم أعثر على مصادر شرعية كافية للإجابة عن هذا السؤال، ولن أجيب من معرفتي الذاتية. "
               "جرّب إعادة صياغة السؤال، أو راجع مباشرة: إسلام ويب أو دار الإفتاء المصرية أو الأزهر."),
        "en": ("⚠️ I could not find enough Islamic sources to answer this, and I will not answer from my own knowledge. "
               "Try rephrasing, or check IslamWeb, Dar al-Ifta or Al-Azhar directly."),
    },
    "medical": {
        "ar": ("⚠️ لم أعثر على مصادر طبية كافية لهذا السؤال. ما يلي إن وُجد فهو من معرفة النموذج دون مصدر، "
               "ولا تعتمد عليه في قرار علاجي."),
        "en": ("⚠️ I could not find enough medical sources for this question. Anything below is the model's own "
               "knowledge without a source; do not rely on it for a treatment decision."),
    },
    "general": {
        "ar": "ℹ️ لم يتم العثور على نتائج بحث ويب كافية.",
        "en": "ℹ️ No sufficient web search results were found.",
    },
}


def branch(category: Optional[str]) -> str:
    return category if category in ("religious", "medical") else "general"


def _lang(ar: bool) -> str:
    return "ar" if ar else "en"


def none_found(category: Optional[str], ar: bool) -> str:
    return NONE_FOUND[branch(category)][_lang(ar)]


def disclaimer(category: Optional[str], ar: bool) -> Optional[str]:
    return DISCLAIMER[_lang(ar)].get(branch(category))


def emergency_note(question: str, category: Optional[str], ar: bool) -> Optional[str]:
    """تنبيه ثابت يظهر بالكود إن ذُكرت أعراض خطرة (لا يعتمد على النموذج)."""
    if has_red_flags(question):
        return EMERGENCY[_lang(ar)]
    return None


def needs_model(category: Optional[str], ctx: Optional[str]) -> bool:
    """في الديني بلا مصادر لا يُستدعى النموذج أصلاً."""
    if branch(category) == "religious":
        return bool(ctx and ctx.strip() and ctx.strip() != "NO_SEARCH_RESULTS")
    return True


def build_report(category: Optional[str], ar: bool, q: str, ctx: str,
                 detailed: bool = False) -> list[dict]:
    b, lg = branch(category), _lang(ar)
    quotes = QUOTES_TITLE_AR if ar else QUOTES_TITLE_EN
    title = quotes.replace("## ", "")
    rules = _RULES[b][lg].format(quotes=title)
    tail = _TAIL[lg]["quotes"] if b in ("religious", "medical") else _TAIL[lg]["none"]
    user = _REPORT[lg].format(q=q, detail=DETAIL[lg][bool(detailed)], rules=rules,
                              ctx=ctx or "NO_SEARCH_RESULTS", tail=tail)
    return [{"role": "system", "content": SYS[b][lg]}, {"role": "user", "content": user}]


def build_followup(category: Optional[str], ar: bool, q: str, ctx: str, main: str,
                   recent: str = "", max_main: int = 6000) -> list[dict]:
    b, lg = branch(category), _lang(ar)
    tmpl = _FOLLOWUP[b][lg]
    main_cut = (main or "")[:max_main]
    if b == "general":
        search = (("\nنتائج بحث جديدة:\n" if ar else "\nNew search results:\n") + ctx + "\n") if ctx else ""
        user = tmpl.format(main=main_cut, recent=recent, search=search, q=q)
    else:
        user = tmpl.format(main=main_cut, ctx=ctx or "NO_SEARCH_RESULTS", q=q)
    return [{"role": "system", "content": SYS[b][lg]}, {"role": "user", "content": user}]
