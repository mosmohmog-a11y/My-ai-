import streamlit as st
import requests
import json

st.set_page_config(page_title="My AI Project", page_icon="🤖")
st.title("My AI Assistant")
st.write("Welcome! Type your question below.")

ACCOUNT_ID = st.secrets.get("CLOUDFLARE_ACCOUNT_ID", "")
API_TOKEN = st.secrets.get("CLOUDFLARE_API_TOKEN", "")

if not ACCOUNT_ID or not API_TOKEN:
    st.warning("API keys are not configured.")
else:
    user_input = st.text_area("Enter your question here:", height=100)
    
    if st.button("Send Request"):
        if user_input.strip() == "":
            st.warning("Please enter a question.")
        else:
            with st.spinner("Analyzing..."):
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
                    
                    if "result" in result and "choices" in result["result"]:
                        answer = result["result"]["choices"][0]["message"]["content"]
                        st.success("Response:")
                        st.info(answer)
                    else:
                        st.error("No response found.")
                        st.json(result)
                        
                except Exception as e:
                    st.error(f"Error: {e}")
