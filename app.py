import streamlit as st
import requests
import json
import re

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
        st.error(f"خطأ في الاتصال: {e}")
        return None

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
                            st.error("لم يتمكن الوكيل من صياغة الاستجابة بشكل صحيح. حاول مرة أخرى.")
                    except Exception as e:
                        st.error("خطأ في فهم الاستجابة. حاول مرة أخرى.")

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
        st.write("### 3️⃣ التقرير النهائي")
        
        agent_data = st.session_state.agent_analysis
        with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
            st.write(f"**المجال:** {agent_data.get('intent')}")
            st.write(f"**الكلمات المفتاحية (للبحث):** {', '.join(agent_data.get('keywords_en', []))}")
            st.write(f"**السؤال المقطر:** `{st.session_state.distilled_query}`")
        
        with st.spinner("📝 جاري صياغة التقرير..."):
            prompt = f"""
            أنت باحث علمي محترف ودقيق.
            
            سؤال المستخدم الأصلي (لتحديد لغة الإجابة): "{st.session_state.original_query}"
            السؤال العلمي المقطر (للبحث): "{st.session_state.distilled_query}"
            
            المجال: {agent_data.get('intent')}
            الكلمات المفتاحية للبحث العلمي (استخدمها لضمان الدقة): {', '.join(agent_data.get('keywords_en', []))}
            
            قواعد صارمة جداً:
            1. حدد لغة "سؤال المستخدم الأصلي". إذا كان عربياً، أجب بالعربية الفصحى. إذا كان إنجليزياً، أجب بالإنجليزية.
            2. اعتمد على الكلمات المفتاحية الإنجليزية لضمان دقة المعلومات العلمية.
            3. استخدم تنسيق Markdown (عناوين بحجم ## أو ###، نقاط، خط عريض). يُمنع منعاً باتاً استخدام عناوين ضخمة.
            4. لا تخترع معلومات.
            5. أضف قسم في النهاية بعنوان "📚 المصادر المقترحة".
            """
            
            final_answer = call_glm([
                {"role": "system", "content": "أنت باحث علمي دقيق. تلتزم بلغة المستخدم وتنسيق Markdown."},
                {"role": "user", "content": prompt}
            ])
            
            st.success("✅ **النتيجة:**")
            st.markdown(final_answer)
            
            with st.expander("🛠️ (للمطورين) عرض ما تم إرساله للنموذج (Payload)"):
                st.code(st.session_state.last_payload, language="json")
        
        st.divider()
        if st.button("🔙 بدء بحث جديد"):
            st.session_state.stage = 1
            st.session_state.original_query = ""
            st.session_state.distilled_query = ""
            st.session_state.clarification_question = ""
            st.session_state.agent_analysis = {}
            st.rerun()
