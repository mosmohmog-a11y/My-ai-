import streamlit as st
import requests
import json
import re
from scoutlet import search_sync

# إعدادات الصفحة
st.set_page_config(page_title="المساعد العلمي المعرفي", page_icon="🧠", layout="wide")
st.title("🧠 المساعد العلمي المعرفي")

# --- تهيئة حالة الجلسة ---
if 'stage' not in st.session_state: st.session_state.stage = 1
if 'original_query' not in st.session_state: st.session_state.original_query = ""
if 'distilled_query' not in st.session_state: st.session_state.distilled_query = ""
if 'clarification_question' not in st.session_state: st.session_state.clarification_question = ""
if 'agent_analysis' not in st.session_state: st.session_state.agent_analysis = {}
if 'last_payload' not in st.session_state: st.session_state.last_payload = ""

ACCOUNT_ID = st.secrets.get("CLOUDFLARE_ACCOUNT_ID", "")
API_TOKEN = st.secrets.get("CLOUDFLARE_API_TOKEN", "")
MODEL_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/zai-org/glm-4.7-flash"

def call_glm(messages):
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}
    payload = {"messages": messages, "temperature": 0.1}
    st.session_state.last_payload = json.dumps(payload, ensure_ascii=False, indent=2)
    
    try:
        response = requests.post(MODEL_URL, headers=headers, json=payload)
        response.raise_for_status()
        result = response.json()
        if "result" in result and "choices" in result["result"]:
            return result["result"]["choices"][0]["message"]["content"]
        return None
    except Exception as e:
        st.error(f"خطأ في الاتصال بالنموذج: {e}")
        return None

# --- دالة البحث الجديدة باستخدام scoutlet ---
def search_web(query):
    try:
        # نطلب البحث في الفئات العامة والأخبار والعلوم
        response = search_sync(query, categories=["general", "news", "science"])
        
        if not response or not response.results:
            return None
        
        context = ""
        # نأخذ أفضل 5 نتائج (مرتبة مسبقاً بواسطة scoutlet)
        for i, res in enumerate(response.results[:5], 1):
            context += f"Source {i}:\nTitle: {res.title}\nURL: {res.url}\nSnippet: {res.content[:500]}\n\n"
        return context
    except Exception as e:
        return f"Search error: {e}"

if not ACCOUNT_ID or not API_TOKEN:
    st.warning("⚠️ لم يتم إعداد مفاتيح API.")
else:
    if st.session_state.stage == 1:
        st.write("### 1️⃣ اكتب استفسارك")
        user_input = st.text_area("📝 اكتب سؤالك هنا (بالعربية أو الإنجليزية):", height=100)
        
        if st.button("🚀 تحليل السؤال"):
            if user_input.strip() == "":
                st.warning("الرجاء كتابة سؤال أولاً.")
            else:
                st.session_state.original_query = user_input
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
                        {"role": "system", "content": "أنت خبير هندسة استعلامات. تخرج JSON فقط."},
                        {"role": "user", "content": prompt}
                    ])
                    try:
                        match = re.search(r'\{.*\}', response, re.DOTALL)
                        if match:
                            clean_json = match.group(0)
                            agent_data = json.loads(clean_json)
                            st.session_state.agent_analysis = agent_data
                            st.session_state.distilled_query = agent_data.get("search_query", user_input)
                            
                            if agent_data.get("requires_clarification") and agent_data.get("clarification_question") and str(agent_data.get("clarification_question")).lower() != "null":
                                st.session_state.clarification_question = agent_data["clarification_question"]
                                st.session_state.stage = 2
                            else:
                                st.session_state.stage = 3
                            st.rerun()
                        else:
                            st.error("لم يتمكن الوكيل من صياغة الاستجابة بشكل صحيح.")
                    except Exception as e:
                        st.error("خطأ في فهم الاستجابة.")

    elif st.session_state.stage == 2:
        st.write("### 2️⃣ توضيح إضافي")
        st.info(f"🤖 **الوكيل يسأل:** {st.session_state.clarification_question}")
        user_clarification = st.text_input("✍️ أجب لتوضيح ما تريده بالضبط:")
        if st.button("✅ تأكيد والمتابعة"):
            if user_clarification.strip() != "":
                st.session_state.original_query += f" | توضيح: {user_clarification}"
                st.session_state.distilled_query += f" | توضيح: {user_clarification}"
                st.session_state.stage = 3
                st.rerun()

    elif st.session_state.stage == 3:
        st.write("### 3️⃣ التقرير النهائي (بحث + إثراء معرفي)")
        agent_data = st.session_state.agent_analysis
        with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
            st.write(f"**المجال:** {agent_data.get('intent')}")
            st.write(f"**الكلمات المفتاحية (للبحث):** {', '.join(agent_data.get('keywords_en', []))}")
            st.write(f"**السؤال المقطر:** `{st.session_state.distilled_query}`")
        
        with st.spinner("🌐 جاري البحث في الإنترنت وجلب المصادر..."):
            search_context = search_web(st.session_state.distilled_query)
        
        if not search_context:
            st.error("لم يتم العثور على نتائج بحث.")
        else:
            with st.spinner("📝 جاري تحليل المصادر وصياغة التقرير..."):
                is_arabic = bool(re.search(r'[\u0600-\u06FF]', st.session_state.original_query))
                
                if is_arabic:
                    prompt = f"""
                    أنت باحث علمي محترف ودقيق جداً.
                    سؤال المستخدم: "{st.session_state.original_query}"
                    
                    ⚠️ قاعدة صارمة جداً: يجب أن تكتب إجابتك باللغة **العربية** فقط. لا تستخدم أي لغة أخرى.
                    
                    سياق البحث من الويب:
                    --------------------
                    {search_context}
                    --------------------
                    
                    **القسم الأول: 🧠 إضافة معرفية من المساعد**
                    - استخدم معرفتك العلمية الخاصة لتوسيع الشرح والإجابة على سؤال المستخدم.
                    - كن دقيقاً جداً في المصطلحات العلمية.
                    
                    **القسم الثاني: الإجابة بناءً على البحث**
                    - أجب على سؤال المستخدم **بناءً على النصوص المرفقة أعلاه فقط**.
                    - إذا لم تجد إجابة، اكتب فقط: "عذراً، لم أجد معلومات مباشرة في المصادر."
                    - أضف قسم بعنوان "📚 المصادر:" واذكر فيه الروابط المستخدمة.
                    - تأكد ألا تتعارض المعلومات هنا مع القسم الأول.
                    
                    استخدم تنسيق Markdown (عناوين ## أو ###، نقاط، خط عريض).
                    """
                    system_msg = "أنت باحث علمي دقيق. تلتزم باللغة العربية وتنسيق Markdown."
                else:
                    prompt = f"""
                    You are a highly accurate scientific researcher.
                    User's Query: "{st.session_state.original_query}"
                    
                    ⚠️ STRICT RULE: You MUST write your entire response in **English**. Do not use any other language.
                    
                    Search Context:
                    --------------------
                    {search_context}
                    --------------------
                    
                    **Section 1: 🧠 Assistant's Knowledge Add-on**
                    - Use your internal scientific knowledge to expand on the topic and answer the user's question.
                    - Be strictly accurate with scientific terms.
                    
                    **Section 2: Answer based on Web Search**
                    - Answer using ONLY the provided search context.
                    - If no answer is found, write ONLY: "Sorry, I could not find direct information in the sources."
                    - Add a "📚 Sources:" section at the end with the URLs used.
                    - Ensure this section does not contradict Section 1.
                    
                    Use Markdown formatting (##, ###, bold, bullet points).
                    """
                    system_msg = "You are a strict scientific researcher. You must answer in English and use Markdown."

                final_answer = call_glm([
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": prompt}
                ])
                
                st.success("✅ **النتيجة:**")
                st.markdown(final_answer)
                
                with st.expander("🛠️ (للمطورين) عرض النصوص التي تم جلبها من البحث"):
                    st.text(search_context)
        
        st.divider()
        if st.button("🔙 بدء بحث جديد"):
            st.session_state.stage = 1
            st.session_state.original_query = ""
            st.session_state.distilled_query = ""
            st.session_state.clarification_question = ""
            st.session_state.agent_analysis = {}
            st.rerun()
