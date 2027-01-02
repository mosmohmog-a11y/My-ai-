"""
app.py - الواجهة (الدفعة الأولى). تعتمد على: llm.py و prompts.py و search.py و sources.py
"""
import base64
import copy
import io
import json
import re

import markdown as _md
import streamlit as st

import llm
import prompts as P
import search as Q
import sources as S

st.set_page_config(page_title="المساعد العلمي المعرفي", page_icon="🧠", layout="wide")
st.title("🧠 المساعد العلمي المعرفي")

DETAIL_WORDS = ["مفصل", "تفصيلي", "بالتفصيل", "شرح مفصل", "موسع", "detailed", "in detail",
                "in-depth", "elaborate", "comprehensive"]
DEFAULTS = dict(stage=1, original_query="", distilled_query="", query_ar="", clarification_question="",
                agent_analysis={}, detail_requested=False, main_answer="", chat_history=[],
                result={}, has_uploaded_file=False, detected_url="", search_cache={},
                scoutlet_failures=0, scoutlet_mode="active" if Q.search_sync else "offline",
                run=None, srcs=None, wide=False, agent_job=None, agent_fail=None,
                fu_job=None, file_info=None)
for _k, _v in DEFAULTS.items():
    st.session_state.setdefault(_k, copy.deepcopy(_v))


def reset():
    for k, v in DEFAULTS.items():
        if k != "search_cache":
            st.session_state[k] = copy.deepcopy(v)


# ---------- عرض ----------
def render_answer(text, is_arabic):
    if not text:
        return
    try:
        html = _md.markdown(text, extensions=["extra", "nl2br"])
    except Exception:
        html = text
    html = html.replace("<a href", '<a target="_blank" rel="noopener" href')
    st.markdown(f'<div dir="rtl" style="text-align: right;">{html}</div>' if is_arabic else html,
                unsafe_allow_html=True)


def extract_file_text(f):
    st.session_state.file_info = {"method": "نص مباشر من الملف", "pages": ""}
    name = (f.name or "").lower()
    try:
        if name.endswith(".txt"):
            return f.read().decode("utf-8", errors="ignore")
        if name.endswith(".pdf"):
            from pypdf import PdfReader
            pages = []
            all_pages = PdfReader(io.BytesIO(f.read())).pages
            for p in all_pages[:30]:
                try:
                    pages.append(p.extract_text() or "")
                except Exception:
                    pass
            st.session_state.file_info = {
                "method": "طبقة النص داخل PDF (دون نموذج رؤية)",
                "pages": f"صفحات فيها نص: {sum(1 for x in pages if x.strip())} من {len(all_pages)}"
                         + (" (يُقرأ أول 30 فقط)" if len(all_pages) > 30 else "")}
            return "\n".join(pages).strip()
        if name.endswith(".docx"):
            from docx import Document
            return "\n".join(p.text for p in Document(io.BytesIO(f.read())).paragraphs).strip()
        if name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")):
            if not llm.vision_available():
                return "__VISION_FAILED__"
            st.session_state.file_info = {"method": "نموذج الرؤية (قراءة الصورة)", "pages": "صورة واحدة"}
            ext = name.rsplit(".", 1)[-1]
            mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
            return llm.describe_image(base64.b64encode(f.read()).decode(), mime) or "__VISION_FAILED__"
    except Exception as e:
        return f"[تعذر استخراج نص الملف: {e}]"
    return ""


# ---------- الإعدادات: المنصة والنموذج ----------
OTHER = "✏️ اسم آخر…"


def pick_model(role, title, start_platform, start_model):
    """اختيار منصة ونموذج لدور (الكبير أو السريع). يبقى خلال الجلسة."""
    opts = llm.platform_options()
    ids = [p for p, _ in opts]
    labels = dict(opts)
    saved = st.session_state.setdefault("picked", {})
    st.markdown(f"**{title}**")
    plat = saved.get((role, "platform"), start_platform)
    plat = st.selectbox("المنصة:", ids, index=ids.index(plat) if plat in ids else 0,
                        format_func=lambda p: labels.get(p, p), key=f"plat_{role}")
    saved[(role, "platform")] = plat
    free = plat == "openrouter" and st.checkbox("المجانية فقط", value=True, key=f"free_{role}")
    default = saved.get((role, plat)) or (start_model if plat == start_platform
                                          else llm.default_model_for(plat))
    models = llm.list_models(plat, free)
    if models:
        choices = models + [OTHER]
        index = choices.index(default) if default in choices else len(choices) - 1
        model = st.selectbox("النموذج:", choices, index=index, key=f"list_{role}_{plat}_{int(free)}")
    else:
        st.caption("تعذر جلب قائمة النماذج من المنصة. اكتب الاسم يدوياً.")
        model = OTHER
    if model == OTHER:
        model = st.text_input("اكتب اسم النموذج:", value=default, key=f"text_{role}_{plat}").strip()
    model = model or default
    saved[(role, plat)] = model
    if llm.is_thinking_model(model):
        st.caption("⚠️ هذا النموذج يبدو من النوع الذي يفكّر (من اسمه): يستهلك حصة أكبر، "
                   "وقد ينتهي حد المخرجات قبل أن يكتب إجابة.")
    think_button(role)
    return plat, model


def think_button(role):
    """زر لكل دور: «يعمل» (لا يُرسَل شيء) أو «متوقف» (يُرسَل أمر إيقاف التفكير ويُفحص مسبقاً)."""
    off = llm.no_think(role)
    if st.button(f"🧠 تفكير النموذج: {'متوقف' if off else 'يعمل'}", key=f"think_{role}"):
        llm.set_no_think(role, not off)
        st.rerun()


# ---------- أوضاع الإجابة (للديني والطبي) ----------
MODE_LABELS = {"prev": "السابق (قواعد صارمة)", "free": "حر (قواعد العام)",
               "extract": "استخراج حرفي (تجريبي)"}


def modes_for(cat):
    """الأوضاع المتاحة: «حر» يظهر فقط عند تفعيل فرض السريع."""
    free = ["free"] if st.session_state.get("force_fast") else []
    if cat == "religious":
        return ["prev", "extract"] + free
    if cat == "medical":
        return ["prev"] + free
    return []


def current_mode(cat):
    saved = st.session_state.get("modes", {}).get(cat, "prev")
    return saved if saved in modes_for(cat) else "prev"


def mode_selectors():
    saved = st.session_state.setdefault("modes", {})
    st.markdown("**🎚️ وضع الإجابة**")
    for cat, title in (("religious", "الأسئلة الدينية"), ("medical", "الأسئلة الطبية")):
        ids = modes_for(cat)
        cur = current_mode(cat)
        saved[cat] = st.selectbox(f"{title}:", ids, index=ids.index(cur),
                                  format_func=lambda m: MODE_LABELS[m], key=f"mode_{cat}_{len(ids)}")
    if not st.session_state.get("force_fast"):
        st.caption("خيار «حر» يظهر عند تفعيل «فرض النموذج السريع».")


def groq_key_box():
    """مفتاح Groq يُكتب للجلسة فقط إن لم يكن في الأسرار."""
    if llm.secret_key_present("GROQ_API_KEY"):
        return
    st.markdown("**🔑 مفتاح Groq (للجلسة فقط)**")
    llm.set_session_key("groq", st.text_input("الصق مفتاح Groq هنا:", type="password", key="groq_session_key"))
    st.caption("يبقى في ذاكرة هذه الجلسة فقط ويضيع عند إعادة تحميل الصفحة. لا تشاركه مع أحد.")


def settings():
    """يُرجع (منصة الكبير، نموذجه، مراجعة العام؟)، ويحفظ اختيار السريع."""
    with st.expander("⚙️ الإعدادات (المنصة والنموذج)"):
        groq_key_box()
        first = llm.available_platforms()[0]
        plat, model = pick_model("big", "🧠 النموذج الكبير", first, llm.default_model_for(first))
        fp, fm = llm.fast_selection()
        fp, fm = pick_model("fast", "⚡ النموذج السريع", fp, fm)
        llm.set_fast(fp, fm)
        rp, rm = llm.reviewer_selection()
        rp, rm = pick_model("rev", "🔎 النموذج المراجع", rp, rm)
        llm.set_reviewer(rp, rm)
        st.divider()
        review_general = st.checkbox("مراجعة الإجابات العامة بنموذج آخر (تستهلك حصة إضافية)", value=False,
                                     key="review_general")
        if st.checkbox("⚡ فرض النموذج السريع لكل الأسئلة", value=False, key="force_fast"):
            st.warning("النموذج السريع قد يضعف في الأسئلة المعقدة. لا تصعيد تلقائياً.")
        mode_selectors()
        st.caption("🧠 لا يُرسَل أمر إيقاف التفكير إلا إذا جعلتَ زر الدور «متوقف»، ويُفحص قبل بدء البحث؛ "
                   "فإن لم يقبله النموذج أو لم يتوقف فعلاً أُلغيت العملية برسالة.")
        st.caption("قراءة الصور تبقى على Cloudflare.")
        for c in ("religious", "medical"):
            for p in dict.fromkeys((plat, fp, rp)):
                w = llm.training_data_warning(p, c)
                if w:
                    st.warning(w)
    return plat, model, review_general


def local_category(q):
    return Q.detect_category("", q or "")


# ---------- أرقام لا أصل لها في المصادر (فحص آلي للطبي) ----------
def _digits(s):
    return (s or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))


def unsupported_numbers(body, sources):
    txt = _digits(re.sub(r"\[\d+(?:\s*[,،]\s*\d+)*\]", " ", body or ""))
    txt = re.sub(r"(?m)^\s*\d+[.)]\s", " ", txt)
    found = set(re.findall(r"\d+(?:\.\d+)?", txt))
    ctx = _digits(" ".join((s.get("text") or "") + " " + (s.get("snippet") or "")
                           for s in sources if s.get("in_context")))
    have = set(re.findall(r"\d+(?:\.\d+)?", ctx))
    return sorted(n for n in found if n not in have)


# ---------- رسائل الفشل ----------
FAIL_TEXT = {
    "length": "انتهى حد المخرجات قبل اكتمال الإجابة. ارفع الحد.",
    "timeout": "انتهت المهلة. أعد المحاولة — أو جرّب نموذجاً أسرع.",
    "quota": "انتهت الحصة المجانية. جرّب غداً — أو اختر نموذجاً/منصة أخرى.",
    "auth": "المفتاح غير صالح. تحقق من الإعدادات.",
    "model": "النموذج غير متاح على هذه المنصة (ربما حُذف). اختر نموذجاً آخر.",
    "badreq": "رفضت المنصة الطلب. نصّ ردّها تحت هذه الرسالة وفي «تفاصيل تقنية».",
    "schema": "هذا النموذج لا يقبل صيغة المحادثة، فلا يصلح لهذا الدور. اختر نموذجاً آخر.",
    "nothink": "هذا النموذج لا يقبل إيقاف التفكير. اجعل زر «تفكير النموذج» على «يعمل» أو اختر نموذجاً آخر.",
    "network": "تعذر الاتصال. تحقق من الشبكة.",
    "empty": "استجابة فارغة. أعد المحاولة.",
    "other": "خطأ تقني. أعد المحاولة.",
}


def tech_details(r):
    with st.expander("تفاصيل تقنية"):
        st.code(f"model: {r.get('model')}\nfinish_reason: {r.get('finish_reason')}\n"
                f"max_tokens: {r.get('max_tokens')}\nusage: {r.get('usage')}\n"
                f"time: {r.get('elapsed')}s\nthinking_off_sent: {r.get('nothink')}\n"
                f"error: {r.get('error')}\nplatform_reply: {r.get('detail')}", language=None)


def fail_box(r, key):
    """يعرض سبب الفشل وزراً مناسباً. يُرجع حد المخرجات المطلوب عند الضغط، وإلا None."""
    kind = r.get("error_kind")
    st.error(f"لم تصل إجابة: {FAIL_TEXT.get(kind, 'خطأ من النموذج.')}"
             + (f" {r.get('error') or ''}" if kind in ("other", None) else ""))
    if r.get("detail") and kind in ("badreq", "schema", "nothink", "model", "auth", "quota"):
        st.caption(f"ردّ المنصة: `{r['detail']}`")
    if kind == "badreq" and r.get("nothink"):
        st.caption("كان زر «تفكير النموذج» على «متوقف»؛ إن كان ردّ المنصة يشير إليه "
                   "فاجعله «يعمل» أو اختر نموذجاً آخر.")
    tech_details(r)
    if kind == "length":
        if st.button("⬆️ أعد المحاولة بحد أكبر", key=key + "_big"):
            return llm.RETRY_MAX_TOKENS
    elif kind not in ("quota", "auth", "model", "badreq", "schema", "nothink"):
        if st.button("🔁 أعد المحاولة", key=key + "_again"):
            return r.get("max_tokens") or llm.BIG_MAX_TOKENS
    return None


def _timeout(mt):
    """مهلة الانتظار بحسب حد المخرجات."""
    return 240 if mt > llm.BIG_MAX_TOKENS else (150 if mt > llm.SMALL_MAX_TOKENS else 90)


def ask(msgs, plat, model, fast, max_tokens=None):
    """استدعاء واحد دون إعادة تلقائية."""
    if fast:
        fp, fm = llm.fast_selection()
        mt = max_tokens or llm.fast_limit(fm, fp)
        return llm.chat(msgs, fp, fm, 0.2, mt, _timeout(mt), role="fast")
    mt = max_tokens or llm.BIG_MAX_TOKENS
    return llm.chat(msgs, plat, model, max_tokens=mt, timeout=max(150, _timeout(mt)), role="big")


# ---------- المراحل ----------
def run_agent(plat, model, max_tokens):
    ss = st.session_state
    job = ss.agent_job
    eff, q = job["eff"], job["q"]
    with st.spinner("🧠 الوكيل المركزي يحلل السؤال..."):
        r = llm.chat([{"role": "system", "content": "أنت خبير هندسة استعلامات. تخرج JSON فقط."},
                      {"role": "user", "content": P.AGENT_PROMPT.replace("__Q__", eff[:3000])}],
                     plat, model, max_tokens=max_tokens, role="big")
    if not r["ok"]:
        ss.agent_fail = r
        st.rerun()
    ss.agent_fail = None
    try:
        m = re.search(r"\{.*\}", r["text"], re.DOTALL)
        data = json.loads(m.group(0)) if m else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        ss.agent_fail = dict(r, error="لم يتمكن الوكيل من صياغة الاستجابة.",
                             error_kind="length" if r["truncated"] else "other")
        st.rerun()
    for k in ("keywords_en", "keywords_ar"):
        v = data.get(k)
        data[k] = [str(x) for x in v] if isinstance(v, list) else []
    # الكلمات العربية من ألفاظ المستخدم فقط (يُسقط ما أضافه النموذج من عنده)
    data["keywords_ar"] = Q.own_keywords(data["keywords_ar"], eff)
    ss.agent_analysis = data
    if Q.detect_category(data.get("intent", ""), q) == "religious":
        ss.distilled_query = q or " ".join(data["keywords_ar"]) or "file analysis"
        ss.query_ar = ss.distilled_query
    else:
        ss.distilled_query = data.get("search_query") or q or "file analysis"
        ss.query_ar = ""
    clar = data.get("clarification_question")
    if data.get("requires_clarification") and clar and str(clar).strip().lower() not in ("", "null"):
        ss.clarification_question, ss.stage = clar, 2
    else:
        ss.stage = 3
    st.rerun()


def skip_agent():
    """عند فشل تحليل الوكيل: البحث مباشرة بنص السؤال، لتبقى المصادر ظاهرة حتى لو نفدت الحصة."""
    ss = st.session_state
    job = ss.agent_job
    q = (job.get("q") or "").strip() or job["eff"][:200]
    ss.agent_analysis, ss.agent_fail = {}, None
    ss.distilled_query = q
    ss.query_ar = q if Q.detect_category("", q) == "religious" else ""
    ss.stage = 3
    st.rerun()


def stage1(plat, model):
    ss = st.session_state
    st.write("### 1️⃣ اكتب استفسارك")
    user_input = st.text_area("📝 اكتب سؤالك هنا (بالعربية أو الإنجليزية) — أو الصق رابطاً مباشراً:", height=100)
    up = st.file_uploader("📎 أرفق ملفاً اختيارياً (PDF / TXT / DOCX / صورة):",
                          type=["pdf", "txt", "docx", "png", "jpg", "jpeg", "webp", "gif", "bmp"])
    detail_cb = st.checkbox("📖 أريد شرحاً تفصيلياً وموسعاً (Detailed Explanation)")
    q = user_input.strip()
    allow_train = True
    cat0 = local_category(q) if q else "general"
    # الديني والطبي والإجباري قد يذهبان إلى منصة السريع أيضاً
    warn = (llm.training_data_warning(plat, cat0)
            or llm.training_data_warning(llm.fast_selection()[0], cat0))
    if warn:
        st.error(warn)
        allow_train = st.checkbox("أفهم ذلك وأسمح بإرسال هذا السؤال إلى هذه المنصة", key="allow_train")
    if not st.button("🚀 تحليل السؤال"):
        if ss.agent_fail and ss.agent_job:
            mt = fail_box(ss.agent_fail, "agent")
            if mt:
                run_agent(plat, model, mt)
            if st.button("🔎 تخطَّ التحليل وابحث مباشرة", key="skip_agent"):
                skip_agent()
        return
    if not allow_train:
        st.warning("لم يُرسل السؤال. غيّر المنصة أو أكّد الإذن.")
        return
    with st.spinner("🧠 فحص إيقاف التفكير..."):
        bad = llm.preflight_all((plat, model))
    if bad:
        st.error("أُلغيت العملية قبل البحث:\n\n" + "\n\n".join(f"- {b}" for b in bad)
                 + "\n\nاختر نموذجاً آخر، أو اجعل زر «تفكير النموذج» على «يعمل».")
        return
    ss.agent_fail, ss.file_info = None, None
    ss.has_uploaded_file = False
    file_text = ""
    if up is not None:
        with st.spinner("📎 جاري استخراج محتوى الملف..."):
            raw = extract_file_text(up) or ""
        if raw == "__VISION_FAILED__":
            st.error("⚠️ تعذر قراءة الصورة. أعد المحاولة، أو تحقق من مفاتيح Cloudflare.")
            return
        if not raw.strip():
            st.error("⚠️ لم يُستخرج أي نص من الملف (قد يكون PDF مصوراً أو صورة بلا نص).")
            return
        file_text, ss.has_uploaded_file = raw, True
        ss.file_info = dict(ss.file_info or {}, text=raw, sent=min(len(raw), 4000))
        st.success(f"✅ تم استخراج {len(file_text)} حرفاً من الملف/الصورة.")
    if not q and not file_text:
        st.warning("الرجاء كتابة سؤال أو إرفاق ملف.")
        return
    ss.detected_url = (Q.extract_url(q) if q and not file_text else None) or ""
    note = "\n\n[ملاحظة للمساعد: تم استخراج النص من الملف/الصورة أعلاه، فلا تطلب الصورة مرة أخرى.]"
    if q and file_text:
        eff = f"{q}\n\n---\nمحتوى الملف المرفق:\n{file_text[:4000]}{note}"
    elif file_text:
        eff = f"حلل محتوى الملف التالي وأجب عن استفساراته:\n{file_text[:4000]}{note}"
    else:
        eff = q
    ss.original_query = eff
    ss.detail_requested = bool(detail_cb or any(k in eff.lower() for k in DETAIL_WORDS))
    ss.agent_job = {"eff": eff, "q": q}
    run_agent(plat, model, llm.BIG_MAX_TOKENS)


def stage2():
    ss = st.session_state
    st.write("### 2️⃣ توضيح إضافي")
    st.info(f"🤖 **الوكيل يسأل:** {ss.clarification_question}")
    ans = st.text_input("✍️ أجب لتوضيح ما تريده بالضبط:")
    if not st.button("✅ تأكيد والمتابعة") or not ans.strip():
        return
    if any(k in ans.lower() for k in DETAIL_WORDS):
        ss.detail_requested = True
    ss.original_query += f" | توضيح: {ans}"
    ss.distilled_query += f" | توضيح: {ans}"
    ss.stage = 3
    st.rerun()


# ---------- التقرير ----------
_POINT = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*)$")


def split_points(body):
    """يُرجع [(نقطة؟، النص)]."""
    out = []
    for line in (body or "").splitlines():
        m = _POINT.match(line)
        if m and line.strip().endswith((":", "：")) and not re.search(r"\[\d", line):
            out.append((False, line.strip()))  # سطر مرقّم ينتهي بنقطتين بلا مصدر: عنوان لا نقطة
        elif m:
            out.append((True, m.group(1).strip()))
        elif line.strip():
            # سطر مزاح تحت نقطة (مثل أرقام المصادر) يتبع النقطة نفسها
            if out and out[-1][0] and line[:1] in (" ", "\t"):
                out[-1] = (True, out[-1][1] + " " + line.strip())
            else:
                out.append((False, line.strip()))
    return out


def numbered_body(body):
    """نفس أرقام النقاط الظاهرة للمستخدم، ليشير إليها المراجع."""
    i, out = 0, []
    for is_point, text in split_points(body):
        if is_point:
            i += 1
            text = f"نقطة {i}: {text}"
        out.append(text)
    return "\n".join(out)


def run_review(res, question, max_tokens=None):
    with st.spinner("🔎 مراجعة الإجابة بنموذج آخر..."):
        body = numbered_body(res["answer"]) if res["category"] in ("religious", "medical") else res["answer"]
        res["review"] = llm.reviewer_warnings(question, body, res["context"], max_tokens)


def build_result(r, srcs, cat, review_general, question, used_fast, mode="prev"):
    """يفصل الاقتباسات ويفحصها، ويشغّل المراجع. في الوضع الحر لا قسم اقتباسات."""
    body, quotes = S.split_quotes(r["text"])
    sources = srcs["sources"]
    res = dict(answer=body, category=cat, sources=sources, notices=srcs["notices"],
               debug=srcs["debug"], context=srcs["context"], failures=srcs.get("failures", []),
               call=r, platform=r["platform"], model=r["model"], truncated=r["truncated"],
               finish=r["finish_reason"], usage=r["usage"], used_fast=used_fast, quote_checks=[],
               quotes_missing=False, bad_numbers=[], unverified=[], review=None,
               cited=S.cited_numbers(body), mode=mode, raw_extract=r.get("raw") or [],
               quotes_text=quotes, inline_quotes=[], edited=None, show_edited=False, edit_fail=None)
    if cat in ("religious", "medical") and mode == "free":
        res["inline_quotes"] = S.check_inline_quotes(body, sources)
    if cat in ("religious", "medical") and mode != "free":
        if quotes:
            res["quote_checks"] = S.verify_quotes(quotes, sources)
            res["unverified"] = S.unverified_points(body, res["quote_checks"])
        elif mode != "extract":
            res["quotes_missing"] = True
    if cat == "medical":
        res["bad_numbers"] = unsupported_numbers(body, sources)
    if cat in ("religious", "medical") or review_general:
        run_review(res, question)
    return res


def run_extraction(srcs, question, main_q, max_tokens=None):
    """ديني: النموذج السريع يستخلص جملاً حرفية من كل مصدر، والكود يتحقق منها ويصنفها.
    يُرجع استجابة بشكل llm.chat() نصها نقاط جاهزة."""
    fp, fm = llm.fast_selection()
    live = [s for s in srcs["sources"] if s.get("in_context") and s.get("text")][:8]
    mt = max_tokens or llm.fast_limit(fm, fp)

    def one(s):
        return llm.chat(P.build_extract(question, s.get("title", ""), s["text"]),
                        fp, fm, 0.0, mt, _timeout(mt), role="fast")

    results = Q._pool(one, live, 3)
    fails = [r for r in results if not r["ok"]]
    base = next((r for r in results if r["ok"]), fails[0] if fails else None)
    if base is None:
        return dict(ok=False, text=None, platform=fp, model=fm, error="لا مصادر مقروءة للاستخراج.",
                    finish_reason=None, truncated=None, usage=None, error_kind="empty",
                    max_tokens=mt, elapsed=0.0)
    if not any(r["ok"] for r in results):
        return fails[0]
    need = len(Q._words(main_q))
    main, near, bad, raw = [], [], [], []
    for s, r in zip(live, results):
        info = dict(n=s["n"], title=s.get("title", ""), text=r.get("text") or "", status="")
        raw.append(info)
        if not r["ok"]:
            info["status"] = f"فشل الطلب: {r.get('error')}"
            continue
        e = S.parse_extract(r["text"])
        if not e["ruling"]:
            info["status"] = "لا حكم في الرد (لم يلتزم بالصيغة، أو كتب «لا يوجد»)"
            continue
        item = dict(n=s["n"], title=s.get("title", ""), q=e["question"] or s.get("title", ""),
                    ruling=e["ruling"],
                    cond=e["condition"] if S.in_text(e["condition"], s["text"]) else "")
        if not S.in_text(e["ruling"], s["text"]):
            bad.append(item)
            info["status"] = "الحكم لا يطابق نص المصدر حرفياً (رُفض)"
            continue
        fr = max(Q.match_frac(item["q"], main_q), Q.match_frac(item["title"], main_q))
        if need == 0 or Q.match_level(fr, need) == "strong":
            main.append(item)
            info["status"] = "مقبول: يطابق سؤالك"
        else:
            near.append(item)
            info["status"] = "مقبول: سؤال قريب لا يطابق سؤالك تماماً"

    def point(it, show_q=False):
        t = f"- «{it['ruling']}»"
        if it["cond"]:
            t += f" — الشرط: «{it['cond']}»"
        if show_q:
            t += f" (سؤال المصدر: {it['q']})"
        return f"{t} [{it['n']}]"

    lines = []
    for it in main:
        lines += [f"### {it['q']}", point(it), ""]
    if near:
        lines += ["### أسئلة قريبة (لا تطابق سؤالك تماماً)"] + [point(i, True) for i in near] + [""]
    if bad:
        lines += ["### مقتطفات لم تُطابق نص المصدر حرفياً (لا يُعتمد عليها)"] + [point(i) for i in bad] + [""]
    if not (main or near or bad):
        lines = ["لم يجد الاستخراج في المصادر المقروءة حكماً يتعلق بسؤالك."]
    else:
        lines += ["## الاقتباسات المؤيدة"] + [f"[{i['n']}] «{i['ruling']}»" for i in main + near + bad]
    out = dict(base)
    out.update(ok=True, text="\n".join(lines), error=None, error_kind=None, raw=raw,
               truncated=True if any(r["truncated"] is True for r in results) else base["truncated"],
               elapsed=max((r.get("elapsed") or 0) for r in results))
    return out


def get_sources(data, cat, ar):
    ss = st.session_state
    with st.spinner("🌐 جاري البحث في المصادر..."):
        if ss.detected_url:
            srcs = Q.direct_source(ss.detected_url, data.get("keywords_en", []))
            if srcs["sources"]:
                return srcs
            st.warning("⚠️ تعذر قراءة الرابط المباشر. سيتم البحث في الويب بدلاً منه.")
            ss.detected_url = ""
        keys = data.get("keywords_ar") if cat == "religious" else data.get("keywords_en")
        return Q.search(ss.distilled_query, keys or [], data.get("intent", ""), ar, ss.detail_requested,
                        query_ar=(ss.query_ar or None), category=cat, wide=ss.wide)


def generate(data, cat, ar, plat, model, review_general):
    ss = st.session_state
    run, ss.run = ss.run or {}, None
    if ss.srcs is None:
        ss.srcs = get_sources(data, cat, ar)
    srcs = ss.srcs
    if not P.needs_model(cat, srcs["context"]):
        ss.result = dict(answer="", category=cat, sources=srcs["sources"], notices=srcs["notices"],
                         debug=srcs["debug"], context="", failures=srcs.get("failures", []), empty=True)
        return
    strict = cat in ("religious", "medical")
    mode = (run.get("mode") or current_mode(cat)) if strict else "prev"
    if mode not in modes_for(cat):
        mode = "prev"
    # «حر»: قواعد العام نفسها (جملة لكل معلومة، 🧠 لغير المسند)
    msgs = P.build_report("general" if mode == "free" else cat, ar, ss.original_query,
                          srcs["context"], ss.detail_requested, focus=data)
    forced = bool(ss.get("force_fast"))
    can_fast = llm.fast_available()
    fast = run.get("fast")
    if fast is None:  # الديني والطبي: السريع يكتب، وGemma يراجع
        fast = can_fast and (strict or llm.should_use_fast(
            ss.original_query, cat, ss.detail_requested, ss.has_uploaded_file, plat, forced))
    if mode == "extract" and not fast:  # الاستخراج للنموذج السريع فقط
        mode = "prev"
    with st.spinner("📝 جاري صياغة الإجابة..."):
        if mode == "extract" and srcs["context"]:
            r = run_extraction(srcs, ss.distilled_query, Q.main_question(ss.distilled_query),
                               run.get("max_tokens"))
        else:
            r = ask(msgs, plat, model, fast, run.get("max_tokens"))
        # التصعيد التلقائي للأسئلة العامة البسيطة فقط، ودون فرض
        if (fast and not strict and not forced and not run
                and (not r["ok"] or llm.is_weak(r["text"], r["truncated"]))):
            st.info("↗️ الإجابة غير كافية — تصعيد إلى النموذج الكبير.")
            fast, r = False, ask(msgs, plat, model, False)
    if not r["ok"]:
        ss.result = dict(failed=True, call=r, used_fast=fast, category=cat, sources=srcs["sources"],
                         notices=srcs["notices"], debug=srcs["debug"], context=srcs["context"],
                         failures=srcs.get("failures", []), answer="", mode=mode)
        return
    ss.result = build_result(r, srcs, cat, review_general, ss.original_query, fast, mode)
    ss.main_answer = ss.result["answer"]


def rerun_with(fast, max_tokens=None, mode=None):
    """إعادة الإجابة على المصادر نفسها (دون بحث جديد)."""
    ss = st.session_state
    ss.run, ss.result = {"fast": fast, "max_tokens": max_tokens, "mode": mode}, {}
    st.rerun()


def mode_buttons(res, cat):
    """أزرار الانتقال إلى وضع آخر بعد الإجابة، على المصادر نفسها."""
    if cat not in ("religious", "medical"):
        return
    for m in modes_for(cat):
        if m != res.get("mode"):
            if st.button(f"🔁 أعد الإجابة بوضع «{MODE_LABELS[m]}»", key=f"mode_btn_{m}"):
                rerun_with(None, None, m)


def view_of(res):
    """ما يُعرض الآن: الإجابة الأصلية، أو المعدّلة إن طُبّقت ملاحظات المراجع واختير عرضها."""
    ed = res.get("edited")
    if ed and res.get("show_edited"):
        return dict(res, answer=ed["answer"], quote_checks=ed["quote_checks"], unverified=ed["unverified"],
                    bad_numbers=ed["bad_numbers"], quotes_missing=ed["quotes_missing"], cited=ed["cited"],
                    inline_quotes=ed["inline_quotes"], review=None)
    return res


def apply_fixes(body, fixes, adds=None):
    """يستبدل النقاط التي لها تصحيح، ويُلحق «الإضافة» بعد النقطة (بوسم)، بالكود. بقية الأسطر كما هي حرفياً.
    التصحيح الفارغ يعني حذف النقطة. إن خلا التصحيح من رقم مصدر أُلحق رقم النقطة الأصلية."""
    adds = adds or {}
    orig = [t for is_point, t in split_points(body) if is_point]
    out, i, skipping, pend = [], 0, False, None

    def flush():
        nonlocal pend
        if pend is not None and adds.get(pend):
            out.append(f"  ➕ (إضافة المراجع: {adds[pend]})")
        pend = None

    for line in (body or "").splitlines():
        if _POINT.match(line):
            flush()
            i += 1
            skipping = i in fixes
            if skipping:
                fix = fixes[i]
                if fix:
                    if not S.cited_numbers(fix):
                        nums = S.cited_numbers(orig[i - 1])
                        if nums:
                            fix += " [" + ",".join(map(str, nums)) + "]"
                    out.append(line[:len(line) - len(line.lstrip())] + "- " + fix)
                continue
            out.append(line)
            pend = i if i in adds else None
        elif skipping and line.strip() and line[:1] in (" ", "\t"):
            continue  # سطر مزاح يتبع نقطة استُبدلت
        elif pend is not None and line.strip() and line[:1] in (" ", "\t"):
            out.append(line)  # سطر مزاح يتبع نقطة ستُلحق بها إضافة
        else:
            flush()
            skipping = False
            out.append(line)
    flush()
    return "\n".join(out)


def run_apply(res, question, max_tokens=None):
    """يطبّق تصحيحات المراجع وإضافاته بالكود دون استدعاء. وإن لم يقترح شيئاً، فاستدعاء إعادة كتابة.
    بطلب من المستخدم، والكود يعيد الفحص."""
    ss = st.session_state
    review = res.get("review") or {}
    notes = review.get("notes") or []
    n_points = sum(1 for is_point, _ in split_points(res["answer"]) if is_point)
    fixes = {k: v for k, v in (review.get("fixes") or {}).items() if 1 <= k <= n_points}
    adds = {k: v for k, v in (review.get("adds") or {}).items() if 1 <= k <= n_points and k not in fixes}
    keep = res.get("mode") != "free"
    call, applied, added, unfixed = None, [], [], []
    if fixes or adds:
        text = apply_fixes(res["answer"], fixes, adds)
        applied, added = sorted(fixes), sorted(adds)
        flagged = {n for n in map(llm.point_no, notes) if n}
        unfixed = sorted(flagged - set(fixes) - set(adds))
        quotes = res.get("quotes_text", "")
    else:
        with st.spinner("✍️ المراجع يعيد كتابة النقاط المنبَّه عليها..."):
            r = llm.reviewer_rewrite(question, numbered_body(res["answer"]), res.get("quotes_text", ""),
                                     res["context"], notes, keep, max_tokens)
        if not r["ok"]:
            res["edit_fail"] = r
            return
        call = r
        text = re.sub(r"(?m)^\s*(?:[-*•]\s*)?نقطة\s*\d+\s*[:：]\s*", "- ", r["text"])
        text, quotes = S.split_quotes(text)
    res["edit_fail"] = None
    body = text
    ed = dict(answer=body, quotes_text=quotes, call=call, quote_checks=[], unverified=[], bad_numbers=[],
              quotes_missing=False, cited=S.cited_numbers(body), inline_quotes=[],
              applied=applied, added=added, unfixed=unfixed)
    if keep:
        if quotes:
            ed["quote_checks"] = S.verify_quotes(quotes, res["sources"])
            ed["unverified"] = S.unverified_points(body, ed["quote_checks"])
        else:
            ed["quotes_missing"] = True
    else:
        ed["inline_quotes"] = S.check_inline_quotes(body, res["sources"])
    if res["category"] == "medical":
        ed["bad_numbers"] = unsupported_numbers(body, res["sources"])
    res["edited"], res["show_edited"] = ed, True
    ss.main_answer = body


def show_opinions(res, ar):
    """أقوال يراها المراجع مختلفة (تصنيف تقريبي). تحت كل قول نصوص المصادر الحرفية. بصمت إن لم توجد."""
    ops = (res.get("review") or {}).get("opinions") or []
    by_n = {s["n"]: s for s in res.get("sources", []) if s.get("n")}
    ops = [dict(o, sources=[n for n in o["sources"] if n in by_n]) for o in ops]
    ops = [o for o in ops if o["sources"]]
    if len(ops) < 2:
        return
    st.warning("🔎 **رأى المراجع اختلافاً في الأقوال** (تصنيف تقريبي منه، وليس حكماً. "
               "النصوص تحت كل قول منقولة من المصادر).")
    for o in ops:
        render_answer(f"**القول {o['id']}** — {o['label']}", ar)
        for n in o["sources"]:
            src = by_n[n]
            good = [c for c in res.get("quote_checks", []) if c["n"] == n and c["ok"]]
            txt = f"«{good[0]['quote']}»" if good else "(مقتطف) " + (src.get("text") or src.get("snippet") or "")[:300]
            render_answer(f"- **[{n}]** [{src.get('title') or src['url']}]({src['url']}): {txt}", ar)


def render_plain(body, ar):
    """عرض بسيط للإجابة الأصلية (دون expanders، لأنها تُعرض داخل expander)."""
    i = 0
    for is_point, text in split_points(body):
        if is_point:
            i += 1
            render_answer(f"**{i})** {text}", ar)
        else:
            render_answer(text, ar)


def apply_box(res, ar):
    """زر «طبّق ملاحظات المراجع» وما بعده. لا يظهر في وضع الاستخراج (أسطره منسوخة حرفياً)."""
    ss = st.session_state
    if res.get("category") not in ("religious", "medical") or res.get("mode") == "extract":
        return
    ed = res.get("edited")
    if ed:
        if res.get("show_edited"):
            with st.expander("📄 الإجابة الأصلية قبل التعديل"):
                render_plain(res["answer"], ar)
                for n in (res.get("review") or {}).get("notes", []):
                    st.warning("🔎 " + n)
            if st.button("↩️ ارجع إلى الأصلية", key="show_orig"):
                res["show_edited"], ss.main_answer = False, res["answer"]
                st.rerun()
        elif st.button("✍️ اعرض المعدّلة", key="show_edit"):
            res["show_edited"], ss.main_answer = True, ed["answer"]
            st.rerun()
        return
    if res.get("edit_fail"):
        mt = fail_box(res["edit_fail"], "edit")
        if mt:
            run_apply(res, ss.original_query, mt)
            st.rerun()
    if (res.get("review") or {}).get("notes") and st.button("✍️ طبّق ملاحظات المراجع", key="apply_review"):
        run_apply(res, ss.original_query)
        st.rerun()


def show_review(res):
    review = res.get("review")
    if not review:
        return
    status = review["status"]
    if status == "ok":
        st.caption("🔎 راجع نموذج آخر الإجابة ولم يجد ملاحظات (مراجعة تقريبية وليست ضماناً).")
    elif status == "failed":
        st.warning(f"🔎 **لم تُراجع هذه الإجابة** ({review.get('error')}).")
        if review.get("detail"):
            st.caption(f"ردّ المنصة: `{review['detail']}`")
    elif status == "unavailable":
        st.caption("🔎 لم تُراجع الإجابة: المراجع غير متاح.")
    if review.get("partial") and status in ("ok", "notes"):
        st.caption("روجع الجزء الأول فقط من الإجابة والمصادر لطولها.")
    if status == "failed" and review.get("error_kind") not in ("schema", "badreq", "nothink", "auth", "model") \
            and st.button("🔎 أعد المراجعة وحدها", key="rereview"):
        run_review(res, st.session_state.original_query, llm.RETRY_MAX_TOKENS)
        st.rerun()


def render_points(res, ar):
    """كل نقطة، وتحتها تنبيه المراجع ثم النص الأصلي مطوياً."""
    review = res.get("review") or {}
    by_point, general = {}, []
    for note in review.get("notes", []):
        n = llm.point_no(note)
        if n:
            by_point.setdefault(n, []).append(note)
        else:
            general.append(note)
    sources = {s["n"]: s for s in res["sources"] if s.get("n")}
    i = 0
    for is_point, text in split_points(res["answer"]):
        if not is_point:
            render_answer(text, ar)
            continue
        i += 1
        render_answer(f"**{i})** {text}", ar)
        for note in by_point.pop(i, []):
            st.warning("🔎 " + note)
        nums = [n for n in S.cited_numbers(text) if n in sources]
        if not nums:
            continue
        with st.expander(f"📄 النص الأصلي للنقطة {i}"):
            for n in nums:
                src = sources[n]
                render_answer(f"**[{n}]** [{src.get('title') or src['url']}]({src['url']})", ar)
                found = [c for c in res["quote_checks"] if c["n"] == n]
                for c in found:
                    mark = "✓" if c["ok"] else "⚠️ غير موجود حرفياً:"
                    render_answer(f"{mark} «{c['quote']}»", ar)
                if not any(c["ok"] for c in found):
                    render_answer((src.get("text") or src.get("snippet") or "")[:600], ar)
    rest = general + [n for notes in by_point.values() for n in notes]
    if rest:
        st.warning("🔎 ملاحظات المراجع (تحذير فقط، لم تُعدَّل الإجابة):\n\n" + "\n".join(f"- {n}" for n in rest))


def show_result(res, ar):
    cat = res.get("category")
    v = view_of(res)
    for n in res.get("notices") or []:
        st.caption("ℹ️ " + n)
    if res.get("failures"):
        with st.expander(f"📄 صفحات لم تُقرأ ({len(res['failures'])})"):
            for f in res["failures"]:
                render_answer(f"- [{f['title'] or f['url']}]({f['url']}) — {f['reason']}", ar)
    if res.get("failed"):
        mt = fail_box(res["call"], "report")
        if mt:
            rerun_with(res["used_fast"], mt, res.get("mode"))
        if res["used_fast"] and st.button("🧠 أجب بالنموذج الكبير", key="big_after_fail"):
            rerun_with(False, None, res.get("mode"))
        mode_buttons(res, cat)
        if res.get("sources"):
            st.info("📚 المصادر التي جُمعت معروضة أدناه، لكن لم تُكتب منها إجابة.")
    elif res.get("empty"):
        st.warning(P.none_found(cat, ar))
    else:
        if not res.get("sources"):
            st.info(P.none_found(cat, ar))
        st.success("✅ **النتيجة:**")
        who = f"{res['platform']} / {res['model']}" + (" (النموذج السريع)" if res.get("used_fast") else "")
        st.caption(f"أجاب: {who} · {res['call'].get('elapsed')} ث"
                   + (f" · الوضع: {MODE_LABELS.get(res.get('mode'), '')}" if cat in ("religious", "medical") else ""))
        if res.get("mode") == "free":
            st.warning("⚠️ **وضع حر:** كُتبت الإجابة بقواعد الأسئلة العامة، وقد يتضمن بعضها كلاماً من معرفة "
                       "النموذج (يبدأ بالرمز 🧠). الفحص الآلي يشمل ما يقتبسه النموذج بين « » فقط.")
        if res.get("truncated") is True:
            st.error("⚠️ **إجابة غير مكتملة**: قُطعت عند حد المخرجات، وقد ينقصها شرط أو تحذير.")
            tech_details(res["call"])
            if st.button("⬆️ أعد المحاولة بحد أكبر", key="report_more"):
                rerun_with(res["used_fast"], llm.RETRY_MAX_TOKENS, res.get("mode"))
        elif res.get("truncated") is None:
            st.caption("تعذّر التأكد من اكتمال الإجابة (المنصة لم تُرجع سبب الانتهاء).")
        if v.get("bad_numbers"):
            st.warning("🔢 أرقام في الإجابة لم تُوجد في نصوص المصادر المقروءة: "
                       + "، ".join(v["bad_numbers"]) + ". تحقق منها قبل الاعتماد عليها.")
        if cat in ("religious", "medical"):
            render_points(v, ar)
        else:
            render_answer(v["answer"], ar)
            notes = (res.get("review") or {}).get("notes")
            if notes:
                st.warning("🔎 ملاحظات المراجع:\n\n" + "\n".join(f"- {n}" for n in notes))
        qc = v.get("quote_checks") or []
        if v.get("mode") == "free" and cat in ("religious", "medical"):
            iq = v.get("inline_quotes") or []
            if iq:
                ok = sum(1 for q in iq if q["ok"])
                (st.caption if ok == len(iq) else st.warning)(
                    f"📌 اقتباسات حرفية: {ok} من {len(iq)} مطابقة لنص المصدر.")
                for q in iq:
                    if not q["ok"]:
                        render_answer(f"⚠️ غير موجود حرفياً في المصادر: «{q['quote']}»", ar)
            else:
                st.caption("📌 لم يقتبس النموذج نصاً حرفياً بين « »، فلا فحص آلي لهذه الإجابة.")
        if qc:
            ok = sum(1 for q in qc if q["ok"])
            (st.caption if ok == len(qc) else st.warning)(
                f"📌 الاقتباسات: {ok} من {len(qc)} موجودة حرفياً في نص المصدر.")
        elif v.get("quotes_missing"):
            st.warning("📌 لم يُدرج النموذج قسم الاقتباسات، فلا يمكن التحقق الآلي من الإسناد.")
        if v.get("unverified"):
            st.warning(f"📌 {len(v['unverified'])} نقطة ليس لها نص أصلي مطابق. راجع مصدرها.")
        if v is not res:
            ed = res["edited"]
            st.info("✍️ **عُدّلت هذه الإجابة بناءً على ملاحظات المراجع**، ولم يراجعها نموذج آخر."
                    + (f" النقاط المعدّلة: {'، '.join(map(str, ed['applied']))}." if ed.get("applied") else "")
                    + (f" إضافات المراجع على النقاط: {'، '.join(map(str, ed['added']))}." if ed.get("added") else "")
                    + (" (روجعت الإجابة الأصلية جزئياً لطولها.)" if (res.get("review") or {}).get("partial") else ""))
            if ed.get("unfixed"):
                st.warning("نقاط نبّه عليها المراجع دون تصحيح مقترح، فبقيت كما هي: "
                           + "، ".join(map(str, ed["unfixed"])))
        else:
            show_review(res)
        if cat in ("religious", "medical"):
            show_opinions(res, ar)
        apply_box(res, ar)
        if res.get("raw_extract"):
            with st.expander("🔬 ردّ الاستخراج الخام لكل مصدر"):
                for x in res["raw_extract"]:
                    st.markdown(f"**[{x['n']}] {x['title']}** — {x['status']}")
                    if x.get("text"):
                        st.text(x["text"])
        if res.get("used_fast") and st.button("🧠 أجب بالنموذج الكبير", key="big_answer"):
            rerun_with(False, None, res.get("mode"))
        mode_buttons(res, cat)
        note = P.disclaimer(cat, ar)
        if note:
            st.caption(note)
    if cat == "religious" and not st.session_state.wide and not st.session_state.detected_url:
        if st.button("🔎 وسّع البحث (كل المواقع)", key="widen"):
            st.session_state.wide, st.session_state.srcs = True, None
            st.session_state.run, st.session_state.result = None, {}
            st.rerun()
    srcs = res.get("sources") or []
    if srcs:
        st.markdown("#### 📚 " + ("المصادر" if ar else "Sources"))
        cited = None if res.get("failed") else set(v.get("cited") or [])
        render_answer(S.sources_markdown(srcs, cited, ar), ar)
        with st.expander("🔍 تفاصيل المصادر"):
            for s in srcs:
                if s.get("in_context"):
                    render_answer(S.details_markdown(s, v.get("quote_checks"), ar), ar)
                    st.divider()
    if v.get("answer"):
        with st.expander("📋 نسخ النص"):
            st.code(v["answer"], language=None)
        label = "⚠️ إجابة غير مكتملة\n\n" if res.get("truncated") is True else ""
        if v is not res:
            label += "✍️ عُدّلت بناءً على ملاحظات المراجع\n\n"
        full = label + v["answer"] + "\n\n---\n" + S.sources_markdown(srcs, set(v.get("cited") or []), ar)
        st.download_button("⬇️ تنزيل الإجابة والمصادر (Markdown)", data=full, file_name="ai_answer.md",
                           mime="text/markdown", key="dl_main_answer")


# ---------- المحادثة التكميلية ----------
def answer_followup(ar, cat, plat, model, max_tokens=None):
    ss = st.session_state
    job = ss.fu_job
    with st.spinner("🤔 جاري التفكير في الإجابة..."):
        r = ask(job["msgs"], plat, model, job["fast"], max_tokens)
    if not r["ok"]:
        job["fail"] = r
        st.rerun()
    body, quotes = S.split_quotes(r["text"])
    srcs = job["sources"]
    if r["truncated"] is True:
        body = "⚠️ **إجابة غير مكتملة** (قُطعت عند حد المخرجات)\n\n" + body
    if cat in ("religious", "medical") and srcs:
        checks = S.verify_quotes(quotes, srcs)
        ok = sum(1 for c in checks if c["ok"])
        body += f"\n\n📌 اقتباسات مطابقة حرفياً: {ok} من {len(checks)} (لم يراجعها نموذج آخر)."
    if srcs:
        body += "\n\n**" + ("المصادر:" if ar else "Sources:") + "**\n" + S.sources_markdown(
            srcs, set(S.cited_numbers(body)), ar)
    ss.chat_history.append({"role": "assistant", "content": body})
    ss.fu_job = None
    st.rerun()


def followup(ar, cat, plat, model):
    ss = st.session_state
    ui = P.UI["ar" if ar else "en"]
    st.divider()
    st.write("### 💬 محادثة تكميلية (بناءً على التقرير أعلاه)")
    for m in ss.chat_history:
        with st.chat_message(m["role"]):
            render_answer(m["content"], ar)
    if ss.fu_job and ss.fu_job.get("fail"):
        mt = fail_box(ss.fu_job["fail"], "followup")
        if mt:
            answer_followup(ar, cat, plat, model, mt)
    q = st.chat_input(ui["placeholder"])
    if not q:
        return
    ss.chat_history.append({"role": "user", "content": q})
    with st.chat_message("user"):
        render_answer(q, ar)
    strict = cat in ("religious", "medical")
    wants = strict or any(k in q.lower() for k in ["ابحث", "بحث", "مصادر", "search", "look up", "web search"])
    sr = {"sources": [], "context": "", "notices": [], "debug": []}
    if wants:
        with st.spinner("🌐 جاري البحث عن السؤال التكميلي..."):
            key = "keywords_ar" if cat == "religious" else "keywords_en"
            sr = Q.search_followup(q, cat, ar, ss.agent_analysis.get(key, []),
                                   query_ar=(q if cat == "religious" else None))
    if cat == "religious" and not P.needs_model(cat, sr["context"]):
        st.warning(P.none_found(cat, ar))
        return
    recent = "\n".join(f"{m['role']}: {m['content'][:500]}" for m in ss.chat_history[:-1][-4:])
    fast = llm.fast_available() and (strict or bool(ss.get("force_fast")))
    ss.fu_job = {"msgs": P.build_followup(cat, ar, q, sr["context"], ss.main_answer, recent),
                 "sources": sr["sources"], "fast": fast}
    answer_followup(ar, cat, plat, model)


def stage3(plat, model, review_general):
    ss = st.session_state
    data = ss.agent_analysis
    cat = Q.detect_category(data.get("intent", ""), ss.distilled_query)
    st.write("### 3️⃣ التقرير النهائي")
    with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
        st.write(f"**المجال:** {data.get('intent')}")
        st.write(f"**الفئة المكتشفة:** {cat}")
        key = "keywords_ar" if cat == "religious" else "keywords_en"
        st.write(f"**الكلمات المفتاحية (للبحث):** {', '.join(data.get(key, []))}")
        st.write(f"**السؤال المقطر:** `{ss.distilled_query}`")
        if data.get("topic") or data.get("wanted"):
            st.write(f"**الموضوع:** {data.get('topic')} · **المطلوب:** {data.get('wanted')}")
        st.write(f"**مستوى التفصيل المطلوب:** {'مفصل وموسع' if ss.detail_requested else 'عادي (مركز)'}")
        if ss.detected_url:
            st.write(f"**رابط مباشر مكتشف:** {ss.detected_url}")
    ar = bool(re.search(r"[\u0600-\u06FF]", ss.original_query))
    info = ss.file_info
    if info and info.get("text"):
        with st.expander("📎 النص المستخرج من الملف"):
            st.caption(f"الطريقة: {info['method']}. {info['pages']}")
            st.text(info["text"])
        if info["sent"] < len(info["text"]):
            st.warning(f"أُرسل للنموذج أول {info['sent']} حرف فقط من {len(info['text'])}.")
    if cat == "medical":
        note = P.emergency_note(ss.original_query, cat, ar)
        if note:
            st.error(note)
    if not ss.result:
        generate(data, cat, ar, plat, model, review_general)
    if ss.result:
        show_result(ss.result, ar)
    with st.expander("🛠️ (للمطورين) النصوص المجلوبة والتشخيص"):
        res = ss.result or {}
        if res.get("context"):
            st.text(res["context"])
        if res.get("debug"):
            st.markdown("**تشخيص قراءة الصفحات:**")
            st.text("\n".join(res["debug"]))
        st.text(S.kv_status())
        if res.get("usage"):
            st.text(f"usage: {res['usage']}")
        if res.get("finish"):
            st.text(f"finish_reason: {res['finish']}")
        errs = llm.get_errors(15)
        if errs:
            st.markdown("**سجل الأخطاء (آخر 15):**")
            st.text("\n".join(errs))
    if ss.main_answer:
        followup(ar, cat, plat, model)
    st.divider()
    if st.button("🔙 بدء بحث جديد"):
        reset()
        st.rerun()


# ---------- التشغيل ----------
if not llm.available_platforms():
    st.warning("⚠️ لم يتم إعداد مفاتيح API.")
else:
    _plat, _model, _rg = settings()
    _st = st.session_state.stage
    if _st == 1:
        stage1(_plat, _model)
    elif _st == 2:
        stage2()
    else:
        stage3(_plat, _model, _rg)