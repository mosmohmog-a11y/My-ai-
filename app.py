"""
app.py - الواجهة (الخطوة 4). تعتمد على: llm.py و prompts.py و search.py و sources.py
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
                scoutlet_failures=0, scoutlet_mode="active" if Q.search_sync else "offline")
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
    if not is_arabic:
        try:
            html = _md.markdown(text, extensions=["extra", "nl2br"])
        except Exception:
            html = text
        st.markdown(html.replace("<a href", '<a target="_blank" rel="noopener" href'),
                    unsafe_allow_html=True)
        return
    try:
        html = _md.markdown(text, extensions=["extra", "nl2br"])
    except Exception:
        html = text
    html = html.replace("<a href", '<a target="_blank" rel="noopener" href')
    st.markdown(f'<div dir="rtl" style="text-align: right;">{html}</div>', unsafe_allow_html=True)


def extract_file_text(f):
    name = (f.name or "").lower()
    try:
        if name.endswith(".txt"):
            return f.read().decode("utf-8", errors="ignore")
        if name.endswith(".pdf"):
            from pypdf import PdfReader
            pages = []
            for p in PdfReader(io.BytesIO(f.read())).pages[:30]:
                try:
                    pages.append(p.extract_text() or "")
                except Exception:
                    pass
            return "\n".join(pages).strip()
        if name.endswith(".docx"):
            from docx import Document
            return "\n".join(p.text for p in Document(io.BytesIO(f.read())).paragraphs).strip()
        if name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")):
            if not llm.vision_available():
                return "__VISION_FAILED__"
            ext = name.rsplit(".", 1)[-1]
            mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
            return llm.describe_image(base64.b64encode(f.read()).decode(), mime) or "__VISION_FAILED__"
    except Exception as e:
        return f"[تعذر استخراج نص الملف: {e}]"
    return ""


# ---------- الإعدادات: المنصة والنموذج ----------
def settings():
    """يُرجع (المنصة، النموذج، مراجعة العام؟)."""
    opts = llm.platform_options()
    ids = [p for p, _ in opts]
    labels = dict(opts)
    with st.expander("⚙️ الإعدادات (المنصة والنموذج)"):
        plat = st.selectbox("المنصة:", ids, format_func=lambda p: labels.get(p, p), key="platform_sel")
        model = st.text_input("اسم النموذج (قابل للتعديل):", value=llm.default_model_for(plat),
                              key=f"model_{plat}").strip()
        review_general = st.checkbox("مراجعة الإجابات العامة بنموذج آخر (تستهلك حصة إضافية)", value=False,
                                     key="review_general")
        if plat != "cloudflare":
            st.caption("النموذج السريع والمراجع والصور تبقى على Cloudflare.")
        for c in ("religious", "medical"):
            w = llm.training_data_warning(plat, c)
            if w:
                st.warning(w)
    return plat, (model or llm.default_model_for(plat)), review_general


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


# ---------- المراحل ----------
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
    warn = llm.training_data_warning(plat, cat0)
    if warn:
        st.error(warn)
        allow_train = st.checkbox("أفهم ذلك وأسمح بإرسال هذا السؤال إلى هذه المنصة", key="allow_train")
    if not st.button("🚀 تحليل السؤال"):
        return
    if not allow_train:
        st.warning("لم يُرسل السؤال. غيّر المنصة أو أكّد الإذن.")
        return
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
    with st.spinner("🧠 الوكيل المركزي يحلل السؤال..."):
        r = llm.chat([{"role": "system", "content": "أنت خبير هندسة استعلامات. تخرج JSON فقط."},
                      {"role": "user", "content": P.AGENT_PROMPT.replace("__Q__", eff[:3000])}],
                     plat, model, max_tokens=1500)
    if not r["ok"]:
        st.error(f"لم يتم الحصول على استجابة من النموذج: {r['error']}")
        return
    try:
        m = re.search(r"\{.*\}", r["text"], re.DOTALL)
        data = json.loads(m.group(0)) if m else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        st.error("لم يتمكن الوكيل من صياغة الاستجابة بشكل صحيح.")
        return
    data["keywords_en"] = [str(k) for k in (data.get("keywords_en") or [])]
    ss.agent_analysis = data
    if Q.detect_category(data.get("intent", ""), q) == "religious":
        ss.distilled_query = q or "file analysis"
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


def stage2():
    ss = st.session_state
    st.write("### 2️⃣ توضيح إضافي")
    st.info(f"🤖 **الوكيل يسأل:** {ss.clarification_question}")
    ans = st.text_input("✍️ أجب لتوضيح ما تريده بالضبط:")
    if not st.button("✅ تأكيد والمتابعة") or not ans.strip():
        return
    if any(k in ans.lower() for k in ["مفصل", "تفصيلي", "بالتفصيل", "detailed", "in detail", "elaborate"]):
        ss.detail_requested = True
    ss.original_query += f" | توضيح: {ans}"
    ss.distilled_query += f" | توضيح: {ans}"
    if ss.query_ar:
        ss.query_ar += f" {ans}"
    ss.stage = 3
    st.rerun()


# ---------- التقرير ----------
def build_result(answer_res, srcs_res, cat, ar, review_general, question, used_fast=False):
    """يعالج إجابة النموذج: يفصل الاقتباسات ويفحصها، ويشغّل المراجع."""
    text = answer_res["text"]
    body, quotes = S.split_quotes(text)
    sources = srcs_res["sources"]
    res = dict(answer=body, category=cat, sources=sources, notices=srcs_res["notices"],
               debug=srcs_res["debug"], context=srcs_res["context"],
               platform=answer_res["platform"], model=answer_res["model"],
               truncated=answer_res["truncated"], finish=answer_res["finish_reason"],
               usage=answer_res["usage"], used_fast=used_fast, quote_checks=[],
               quotes_missing=False, bad_numbers=[], review=None,
               cited=S.cited_numbers(body))
    if cat in ("religious", "medical"):
        if quotes:
            res["quote_checks"] = S.verify_quotes(quotes, sources)
        else:
            res["quotes_missing"] = True
    if cat == "medical":
        res["bad_numbers"] = unsupported_numbers(body, sources)
    if cat in ("religious", "medical") or review_general:
        with st.spinner("🔎 مراجعة الإجابة بنموذج آخر..."):
            res["review"] = llm.reviewer_warnings(question, body, srcs_res["context"])
    return res


def generate(data, cat, ar, plat, model, review_general):
    ss = st.session_state
    if cat == "medical":
        note = P.emergency_note(ss.original_query, cat, ar)
        if note:
            st.error(note)
    with st.spinner("🌐 جاري البحث في المصادر..."):
        if ss.detected_url:
            srcs = Q.direct_source(ss.detected_url, data.get("keywords_en", []))
            if not srcs["sources"]:
                st.warning("⚠️ تعذر قراءة الرابط المباشر. سيتم البحث في الويب بدلاً منه.")
                ss.detected_url = ""
        if not ss.detected_url:
            srcs = Q.search(ss.distilled_query, data.get("keywords_en", []), data.get("intent", ""),
                            ar, ss.detail_requested, query_ar=(ss.query_ar or None), category=cat)
    for n in srcs["notices"]:
        st.warning("⚠️ " + n)
    if not P.needs_model(cat, srcs["context"]):
        st.warning(P.none_found(cat, ar))
        ss.result = dict(answer="", category=cat, sources=srcs["sources"], notices=srcs["notices"],
                         debug=srcs["debug"], context="", empty=True)
        return
    if not srcs["sources"]:
        st.info(P.none_found(cat, ar))
    msgs = P.build_report(cat, ar, ss.original_query, srcs["context"], ss.detail_requested)
    ans, used_fast = None, False
    with st.spinner("📝 جاري صياغة التقرير..."):
        if llm.should_use_fast(ss.original_query, cat, ss.detail_requested, ss.has_uploaded_file, plat):
            st.info("⚡ سؤال بسيط — استخدام النموذج السريع لتوفير الحصة.")
            fr = llm.call_fast(msgs)
            if fr["ok"] and not llm.is_weak(fr["text"], fr["truncated"]):
                ans, used_fast = fr, True
            else:
                st.info("↗️ الإجابة غير كافية — تصعيد إلى النموذج الكبير.")
        if ans is None:
            ans = llm.chat(msgs, plat, model)
    if not ans["ok"]:
        st.error(f"لم يتم الحصول على إجابة نهائية من النموذج: {ans['error']}")
        return
    ss.result = build_result(ans, srcs, cat, ar, review_general, ss.original_query, used_fast)
    ss.main_answer = ss.result["answer"]


def show_review(review, ar):
    if not review:
        return
    st_ = review["status"]
    if st_ == "ok":
        st.caption("🔎 راجع نموذج آخر الإجابة ولم يجد ملاحظات (مراجعة تقريبية وليست ضماناً).")
    elif st_ == "notes":
        st.warning("🔎 ملاحظات المراجع (تحذير فقط، لم تُعدَّل الإجابة):\n\n" + "\n".join(f"- {n}" for n in review["notes"]))
    elif st_ == "failed":
        st.warning(f"🔎 تعذّرت المراجعة ({review.get('error')}). الإجابة لم تُراجع.")
    else:
        st.caption("🔎 المراجع غير متاح (لا مفاتيح Cloudflare).")
    if review.get("partial") and st_ in ("ok", "notes"):
        st.caption("روجع الجزء الأول فقط من الإجابة والمصادر لطولها.")


def show_result(res, ar):
    cat = res.get("category")
    if res.get("empty"):
        pass
    else:
        st.success("✅ **النتيجة:**")
        who = f"{res['platform']} / {res['model']}" + (" (النموذج السريع)" if res.get("used_fast") else "")
        st.caption(f"أجاب: {who}")
        if res.get("truncated") is True:
            st.warning("⚠️ الإجابة قُطعت بسبب حد المخرجات؛ قد تكون ناقصة.")
        elif res.get("truncated") is None:
            st.caption("تعذّر التأكد من اكتمال الإجابة (المنصة لم تُرجع سبب الانتهاء).")
        if res.get("bad_numbers"):
            st.warning("🔢 أرقام في الإجابة لم تُوجد في نصوص المصادر المقروءة: "
                       + "، ".join(res["bad_numbers"]) + ". تحقق منها قبل الاعتماد عليها.")
        render_answer(res["answer"], ar)
        qc = res.get("quote_checks") or []
        if qc:
            ok = sum(1 for q in qc if q["ok"])
            (st.caption if ok == len(qc) else st.warning)(
                f"📌 الاقتباسات: {ok} من {len(qc)} موجودة حرفياً في نص المصدر."
                + ("" if ok == len(qc) else " الباقي ⚠️ في «تفاصيل المصادر»."))
        elif res.get("quotes_missing"):
            st.warning("📌 لم يُدرج النموذج قسم الاقتباسات، فلا يمكن التحقق الآلي من الإسناد.")
        show_review(res.get("review"), ar)
        note = P.disclaimer(cat, ar)
        if note:
            st.caption(note)
    srcs = res.get("sources") or []
    if srcs:
        st.markdown("#### 📚 " + ("المصادر" if ar else "Sources"))
        cited = set(res.get("cited") or [])
        render_answer(S.sources_markdown(srcs, cited, ar), ar)
        with st.expander("🔍 تفاصيل المصادر"):
            for s in srcs:
                if s.get("in_context"):
                    render_answer(S.details_markdown(s, res.get("quote_checks"), ar), ar)
                    st.divider()
    if not res.get("empty"):
        with st.expander("📋 نسخ النص"):
            st.code(res["answer"], language=None)
        full = res["answer"] + "\n\n---\n" + S.sources_markdown(srcs, set(res.get("cited") or []), ar)
        st.download_button("⬇️ تنزيل الإجابة والمصادر (Markdown)", data=full, file_name="ai_answer.md",
                           mime="text/markdown", key="dl_main_answer")


# ---------- المحادثة التكميلية ----------
def followup(ar, cat, plat, model):
    ss = st.session_state
    ui = P.UI["ar" if ar else "en"]
    st.divider()
    st.write("### 💬 محادثة تكميلية (بناءً على التقرير أعلاه)")
    for m in ss.chat_history:
        with st.chat_message(m["role"]):
            render_answer(m["content"], ar)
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
            sr = Q.search_followup(q, cat, ar, ss.agent_analysis.get("keywords_en", []),
                                   query_ar=(q if cat == "religious" else None))
    if cat == "religious" and not P.needs_model(cat, sr["context"]):
        st.warning(P.none_found(cat, ar))
        return
    recent = "\n".join(f"{m['role']}: {m['content'][:500]}" for m in ss.chat_history[:-1][-4:])
    msgs = P.build_followup(cat, ar, q, sr["context"], ss.main_answer, recent)
    with st.spinner("🤔 جاري التفكير في الإجابة..."):
        r = llm.chat(msgs, plat, model)
    if not r["ok"]:
        st.error(f"حدث خطأ أثناء الرد على السؤال التكميلي: {r['error']}")
        return
    body, _ = S.split_quotes(r["text"])
    if r["truncated"] is True:
        body += "\n\n⚠️ (الإجابة قُطعت بسبب حد المخرجات)"
    if sr["sources"]:
        body += "\n\n**" + ("المصادر:" if ar else "Sources:") + "**\n" + S.sources_markdown(
            sr["sources"], set(S.cited_numbers(body)), ar)
    ss.chat_history.append({"role": "assistant", "content": body})
    with st.chat_message("assistant"):
        render_answer(body, ar)


def stage3(plat, model, review_general):
    ss = st.session_state
    data = ss.agent_analysis
    cat = Q.detect_category(data.get("intent", ""), ss.distilled_query)
    st.write("### 3️⃣ التقرير النهائي")
    with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
        st.write(f"**المجال:** {data.get('intent')}")
        st.write(f"**الفئة المكتشفة:** {cat}")
        st.write(f"**الكلمات المفتاحية (للبحث):** {', '.join(data.get('keywords_en', []))}")
        st.write(f"**السؤال المقطر:** `{ss.distilled_query}`")
        st.write(f"**مستوى التفصيل المطلوب:** {'مفصل وموسع' if ss.detail_requested else 'عادي (مركز)'}")
        if ss.detected_url:
            st.write(f"**رابط مباشر مكتشف:** {ss.detected_url}")
    ar = bool(re.search(r"[\u0600-\u06FF]", ss.original_query))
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
    if ss.detail_requested and ss.main_answer:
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
