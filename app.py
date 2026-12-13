import streamlit as st
import requests
import json

st.set_page_config(page_title="My AI Project", page_icon="🤖")
st.title("🤖 مساعدي الذكي")
st.write("مرحباً بك! اكتب سؤالك وسيقوم الذكاء الاصطناعي بالإجابة عليه.")

ACCOUNT_ID = st.secrets.get("CLOUDFLARE_ACCOUNT_ID", "")
API_TOKEN = st.secrets.get("CLOUDFLARE_API_TOKEN", "")

if not ACCOUNT_ID or not API_TOKEN:
    st.warning("⚠️ لم يتم إعداد مفاتيح API. يرجى إضافتها في إعدادات المنصة.")
else:
    user_input = st.text_area("اكتب سؤالك أو موضوع البحث هنا:", height=100)
    
    if st.button("🚀 إرسال الطلب"):
        if user_input.strip() == "":
            st.warning("الرجاء كتابة سؤال أولاً.")
        else:
            with st.spinner("جاري تحليل الطلب..."):
                url = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/zai-org/glm-4.7-flash"
                headers = {
                    "Authorization": f"Bearer {API_TOKEN}",
                    "Content-Type": "application/json"
                }
                payload = {
                    "messages": [
                        {"role": "user", "content": user_input}
                    ]
                }
                
                try:
                    response = requests.post(url, headers=headers, json=payload)
                    response.raise_for_status()
                    result = response.json()
                    
                    if "result" in result and "response" in result["result"]:
                        answer = result["result"]["response"]
                        st.success("✅ تم الرد:")
                        st.info(answer)
                    else:
                        st.error("لم يتم العثور على إجابة. قد يكون النموذج مشغولاً حالياً.")
                        st.json(result)
                        
                except Exception as e:
                    st.error(f"حدث خطأ أثناء الاتصال: {e}")
