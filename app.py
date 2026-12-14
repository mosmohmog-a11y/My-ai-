import streamlit as st
import requests
import json
import re
from scoutlet import search_sync

# إعدادات الصفحة
st.set_page_config(page_title="المساعد العلمي المعرفي", page_icon="🧠", layout="wide")
st.title("🧠 المساعد العلمي المعرفي")

# مواقع أخبار الشرق الأوسط ذات الأولوية
MIDDLE_EAST_NEWS_SITES = [
    "site:aljazeera.net",
    "site:bbc.com/arabic",
    "site:alarabiya.net",
    "site:reuters.com",
    "site:aawsat.com",
    "site:al-monitor.com",
    "site:ahram.org.eg",
    "site:skynewsarabia.com",
    "site:middleeasteye.net",
]

# --- تهيئة حالة الجلسة ---
if 'stage' not in st.session_state: st.session_state.stage = 1
if 'original_query' not in st.session_state: st.session_state.original_query = ""
if 'distilled_query' not in st.session_state: st.session_state.distilled_query = ""
if 'clarification_question' not in st.session_state: st.session_state.clarification_question = ""
if 'agent_analysis' not in st.session_state: st.session_state.agent_analysis = {}
if 'last_payload' not in st.session_state: st.session_state.last_payload = ""
if 'detail_requested' not in st.session_state: st.session_state.detail_requested = False

ACCOUNT_ID = st.secrets.get("CLOUDFLARE_ACCOUNT_ID", "")
API_TOKEN = st.secrets.get("CLOUDFLARE_API_TOKEN", "")
MODEL_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/zai-org/glm-4.7-flash"


def call_glm(messages, temperature=0.2):
    """استدعاء نموذج GLM عبر Cloudflare Workers AI"""
    headers = {
        "Authorization": f"Bearer {API_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {"messages": messages, "temperature": temperature}
    st.session_state.last_payload = json.dumps(payload, ensure_ascii=False, indent=2)

    try:
        response = requests.post(MODEL_URL, headers=headers, json=payload, timeout=60)
        response.raise_for_status()
        data = response.json()

        result = data.get("result", {})
        if isinstance(result, dict):
            choices = result.get("choices")
            if choices:
                return choices[0].get("message", {}).get("content")
            if "response" in result:
                return result["response"]
        return None
    except Exception as e:
        st.error(f"خطأ في الاتصال بالنموذج: {e}")
        return None


def _get_field(obj, *names):
    """استخراج حقل من كائن أو قاموس بأمان"""
    if isinstance(obj, dict):
        for n in names:
            if n in obj and obj[n] is not None:
                return obj[n]
    else:
        for n in names:
            val = getattr(obj, n, None)
            if val is not None:
                return val
    return ""


def _get_results(response):
    """استخراج قائمة النتائج من استجابة scoutlet"""
    if response is None:
        return []
    if isinstance(response, dict):
        results = response.get("results", [])
        return results if isinstance(results, list) else []
    results = getattr(response, "results", [])
    return results if isinstance(results, list) else []


def _scoutlet_search(query, categories=None, time_range=None, language=None):
    """استدعاء scoutlet مع محاولة احتياطية حسب إصدار المكتبة"""
    kwargs = {}
    if categories:
        kwargs["categories"] = categories
    if time_range:
        kwargs["time_range"] = time_range
    if language:
        kwargs["language"] = language

    try:
        return search_sync(query, **kwargs)
    except TypeError:
        try:
            if categories:
                return search_sync(query, categories=categories)
            return search_sync(query)
        except TypeError:
            return search_sync(query)


def search_web(query, keywords, intent="", is_arabic=False, detail_requested=False):
    """بحث ويب ذكي مع دعم الأخبار وتوجيه الشرق الأوسط واستخراج الجمل المهمة"""
    try:
        intent_lower = (intent or "").lower()
        query_lower = (query or "").lower()

        news_keywords = [
            "news", "أخبار", "breaking", "عاجل", "عاجلة",
            "آخر الأخبار", "أخبار اليوم", "latest news", "today's news"
        ]
        is_news = any(k in intent_lower or k in query_lower for k in news_keywords)

        if is_news:
            categories = ["news"]
            time_range = "day"
            sites_query = " OR ".join(MIDDLE_EAST_NEWS_SITES)
            full_query = f"({query}) ({sites_query})"
            language = "ar" if is_arabic else "en"
        else:
            categories = ["general", "news", "science"]
            time_range = None
            full_query = query
            language = None

        response = _scoutlet_search(
            full_query,
            categories=categories,
            time_range=time_range,
            language=language
        )

        results = _get_results(response)
        if not results:
            return None

        max_sentences = 5 if detail_requested else 4
        fallback_len = 800 if detail_requested else 600

        context = ""
        for i, res in enumerate(results[:5], 1):
            title = _get_field(res, "title")
            url = _get_field(res, "url", "href", "link")
            text = _get_field(res, "content", "body", "snippet", "description")

            if not isinstance(text, str):
                text = str(text)
            text = text.strip()

            sentences = re.split(r'(?<=[.!?؟])\s+', text)

            scored_sentences = []
            for sentence in sentences:
                sentence = sentence.strip()
                if len(sentence) < 15:
                    continue

                score = sum(
                    1 for kw in keywords
                    if kw and kw.lower() in sentence.lower()
                )
                scored_sentences.append((score, sentence))

            scored_sentences.sort(key=lambda x: x[0], reverse=True)
            top_sentences = [s[1] for s in scored_sentences[:max_sentences]]
            core_text = " ".join(top_sentences).strip()

            if not core_text:
                core_text = text[:fallback_len]

            context += (
                f"Source {i}:\n"
                f"Title: {title}\n"
                f"URL: {url}\n"
                f"Core Snippet: {core_text}\n\n"
            )

        return context

    except Exception as e:
        return f"Search error: {e}"


if not ACCOUNT_ID or not API_TOKEN:
    st.warning("⚠️ لم يتم إعداد مفاتيح API.")
else:
    # المرحلة 1: استقبال السؤال
    if st.session_state.stage == 1:
        st.write("### 1️⃣ اكتب استفسارك")
        user_input = st.text_area(
            "📝 اكتب سؤالك هنا (بالعربية أو الإنجليزية):",
            height=100
        )

        detail_checkbox = st.checkbox(
            "📖 أريد شرحاً تفصيلياً وموسعاً (Detailed Explanation)"
        )

        if st.button("🚀 تحليل السؤال"):
            if user_input.strip() == "":
                st.warning("الرجاء كتابة سؤال أولاً.")
            else:
                st.session_state.original_query = user_input

                detail_keywords = [
                    "مفصل", "تفصيلي", "بالتفصيل", "شرح مفصل",
                    "موسع", "detailed", "in detail", "in-depth",
                    "elaborate", "comprehensive"
                ]
                auto_detail = any(k in user_input.lower() for k in detail_keywords)
                st.session_state.detail_requested = bool(detail_checkbox or auto_detail)

                with st.spinner("🧠 الوكيل المركزي يحلل السؤال..."):
                    prompt = f"""
                    أنت "الوكيل المركزي". المستخدم سأل: "{user_input}"
                    إذا كان السؤال غامضاً، صغ سؤالاً توضيحياً واحداً. إذا كان واضحاً، ضع null.
                    أخرج JSON فقط بهذا الشكل:
                    {{
                        "requires_clarification": true,
                        "clarification_question": "السؤال هنا أو null",
                        "intent": "المجال",
                        "search_query": "البحث الدقيق بالإنجليزية",
                        "keywords_en": ["k1", "k2"]
                    }}
                    """
                    response = call_glm([
                        {
                            "role": "system",
                            "content": "أنت خبير هندسة استعلامات. تخرج JSON فقط."
                        },
                        {"role": "user", "content": prompt}
                    ])

                    if not response:
                        st.error("لم يتم الحصول على استجابة من النموذج.")
                    else:
                        try:
                            match = re.search(r'\{.*\}', response, re.DOTALL)
                            if match:
                                clean_json = match.group(0)
                                agent_data = json.loads(clean_json)

                                st.session_state.agent_analysis = agent_data
                                st.session_state.distilled_query = (
                                    agent_data.get("search_query") or user_input
                                )

                                clar_q = agent_data.get("clarification_question")
                                requires = agent_data.get("requires_clarification")

                                if (
                                    requires
                                    and clar_q
                                    and str(clar_q).lower() != "null"
                                    and str(clar_q).strip() != ""
                                ):
                                    st.session_state.clarification_question = clar_q
                                    st.session_state.stage = 2
                                else:
                                    st.session_state.stage = 3
                                st.rerun()
                            else:
                                st.error("لم يتمكن الوكيل من صياغة الاستجابة بشكل صحيح.")
                        except Exception:
                            st.error("خطأ في فهم استجابة الوكيل المركزي.")
                            with st.expander("عرض الاستجابة الخام (للمطورين)"):
                                st.text(response)

    # المرحلة 2: التوضيح
    elif st.session_state.stage == 2:
        st.write("### 2️⃣ توضيح إضافي")
        st.info(f"🤖 **الوكيل يسأل:** {st.session_state.clarification_question}")

        user_clarification = st.text_input("✍️ أجب لتوضيح ما تريده بالضبط:")

        if st.button("✅ تأكيد والمتابعة"):
            if user_clarification.strip() != "":
                detail_keywords = [
                    "مفصل", "تفصيلي", "بالتفصيل",
                    "detailed", "in detail", "elaborate"
                ]
                if any(k in user_clarification.lower() for k in detail_keywords):
                    st.session_state.detail_requested = True

                st.session_state.original_query += f" | توضيح: {user_clarification}"
                st.session_state.distilled_query += f" | توضيح: {user_clarification}"
                st.session_state.stage = 3
                st.rerun()

    # المرحلة 3: التقرير النهائي
    elif st.session_state.stage == 3:
        st.write("### 3️⃣ التقرير النهائي (إثراء معرفي + بحث)")
        agent_data = st.session_state.agent_analysis

        with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
            st.write(f"**المجال:** {agent_data.get('intent')}")
            st.write(
                f"**الكلمات المفتاحية (للبحث):** "
                f"{', '.join(agent_data.get('keywords_en', []))}"
            )
            st.write(f"**السؤال المقطر:** `{st.session_state.distilled_query}`")
            st.write(
                f"**مستوى التفصيل المطلوب:** "
                f"{'مفصل وموسع' if st.session_state.detail_requested else 'عادي (مركز)'}"
            )

        is_arabic = bool(re.search(r'[\u0600-\u06FF]', st.session_state.original_query))

        with st.spinner("🌐 جاري البحث في الإنترنت وجلب المصادر..."):
            search_context = search_web(
                st.session_state.distilled_query,
                agent_data.get('keywords_en', []),
                intent=agent_data.get('intent', ''),
                is_arabic=is_arabic,
                detail_requested=st.session_state.detail_requested
            )

        if (
            not search_context
            or (isinstance(search_context, str) and search_context.startswith("Search error:"))
        ):
            st.warning(
                "لم يتم العثور على نتائج بحث ويب كافية. "
                "سيتم الاعتماد على الإضافة المعرفية مع توضيح ذلك."
            )
            search_context = "NO_SEARCH_RESULTS"

        with st.spinner("📝 جاري تحليل المصادر وصياغة التقرير..."):
            is_detailed = st.session_state.detail_requested

            if is_arabic:
                if is_detailed:
                    detail_rule = """
                    ⚠️ قاعدة الطول والتفصيل: المستخدم طلب شرحاً تفصيلياً موسعاً.
                    قدّم إجابة مطولة وشاملة ومفصلة جداً تشمل التعريفات والآليات
                    والأسباب والأمثلة والفروق الدقيقة.
                    """
                else:
                    detail_rule = """
                    ⚠️ قاعدة الطول: المستخدم لم يطلب شرحاً موسعاً.
                    قدّم إجابة واضحة ودقيقة ومركزة تغطي جوهر السؤال مباشرة
                    بدون حشو أو إطالة غير ضرورية.
                    """

                prompt = f"""
                أنت باحث علمي محترف ودقيق جداً.
                سؤال المستخدم: "{st.session_state.original_query}"

                ⚠️ قاعدة صارمة: يجب أن تكتب إجابتك باللغة **العربية** فقط.
                لا تستخدم أي لغة أخرى.

                {detail_rule}

                سياق البحث من الويب:
                --------------------
                {search_context}
                --------------------

                **القسم الأول: 🧠 إضافة معرفية من المساعد**
                - قدّم الشرح العلمي الذي يجيب على سؤال المستخدم.
                - كن دقيقاً جداً في المصطلحات العلمية.

                **القسم الثاني: الإجابة بناءً على البحث**
                - استعرض النتائج المستخلصة من النصوص المرفقة أعلاه بشكل مترابط.
                - إذا كان سياق البحث NO_SEARCH_RESULTS فاكتب:
                  "لم يتم العثور على نتائج بحث ويب كافية."
                - إذا كانت النصوص المرفقة محدودة، وضّح ذلك بجملة موجزة
                  ثم استخرج كل ما فيها من تفاصيل.
                - أضف قسم "📚 المصادر:" واذكر فيه الروابط (URLs) المستخدمة.
                - تأكد ألا تتعارض المعلومات هنا مع القسم الأول.

                استخدم تنسيق Markdown (عناوين ## أو ###، نقاط، خط عريض).
                """

                system_msg = (
                    "أنت باحث علمي دقيق. تلتزم باللغة العربية وتنسيق Markdown "
                    "وتتبع مستوى التفصيل المطلوب."
                )

            else:
                if is_detailed:
                    detail_rule = """
                    ⚠️ DETAIL & LENGTH RULE: The user requested a detailed explanation.
                    Provide a long, comprehensive, and thorough answer covering
                    definitions, mechanisms, causes, examples, and nuances.
                    """
                else:
                    detail_rule = """
                    ⚠️ LENGTH RULE: The user did not request an extended explanation.
                    Provide a clear, accurate, and focused answer covering the core
                    directly without unnecessary padding.
                    """

                prompt = f"""
                You are a highly accurate scientific researcher.
                User's Query: "{st.session_state.original_query}"

                ⚠️ STRICT RULE: You MUST write your entire response in **English**.
                Do not use any other language.

                {detail_rule}

                Search Context:
                --------------------
                {search_context}
                --------------------

                **Section 1: 🧠 Assistant's Knowledge Add-on**
                - Provide the scientific explanation answering the user's question.
                - Be strictly accurate with scientific terms.

                **Section 2: Answer based on Web Search**
                - Present findings from the provided context in a cohesive manner.
                - If the context is NO_SEARCH_RESULTS, state:
                  "No sufficient web search results were found."
                - If the provided context is limited, state that briefly and
                  extract all available details.
                - Add a "📚 Sources:" section at the end with the URLs used.
                - Ensure this section does not contradict Section 1.

                Use Markdown formatting (##, ###, bold, bullet points).
                """

                system_msg = (
                    "You are a strict scientific researcher. Answer in English "
                    "with Markdown following the requested detail level."
                )

            final_answer = call_glm([
                {"role": "system", "content": system_msg},
                {"role": "user", "content": prompt}
            ])

            if final_answer:
                st.success("✅ **النتيجة:**")
                st.markdown(final_answer)
            else:
                st.error("لم يتم الحصول على إجابة نهائية من النموذج.")

            with st.expander("🛠️ (للمطورين) عرض النصوص التي تم جلبها من البحث"):
                st.text(search_context)

        st.divider()
        if st.button("🔙 بدء بحث جديد"):
            st.session_state.stage = 1
            st.session_state.original_query = ""
            st.session_state.distilled_query = ""
            st.session_state.clarification_question = ""
            st.session_state.agent_analysis = {}
            st.session_state.last_payload = ""
            st.session_state.detail_requested = False
            st.rerun()
