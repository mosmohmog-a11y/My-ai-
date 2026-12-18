import streamlit as st
import requests
import json
import re
import time
import base64
from concurrent.futures import ThreadPoolExecutor
import markdown as _md

from scoutlet import search_sync

DDGS = None
try:
    from ddgs import DDGS as _DDGS
    DDGS = _DDGS
except ImportError:
    try:
        from duckduckgo_search import DDGS as _DDGS
        DDGS = _DDGS
    except ImportError:
        DDGS = None

trafilatura = None
try:
    import trafilatura as _trafilatura
    trafilatura = _trafilatura
except ImportError:
    trafilatura = None

st.set_page_config(page_title="المساعد العلمي المعرفي", page_icon="🧠", layout="wide")
st.title("🧠 المساعد العلمي المعرفي")

MIDDLE_EAST_NEWS_SITES = [
    "aljazeera.net", "bbc.com/arabic", "alarabiya.net",
    "reuters.com", "aawsat.com", "al-monitor.com",
    "ahram.org.eg", "skynewsarabia.com", "middleeasteye.net",
]

TRUSTED_SOURCES = {
    "medical": [
        "pubmed.ncbi.nlm.nih.gov", "who.int", "cdc.gov",
        "clevelandclinic.org", "mayoclinic.org", "drugs.com",
        "fda.gov", "webmd.com", "msdmanuals.com"
    ],
    "science": [
        "arxiv.org", "nature.com", "science.org",
        "sciencedirect.com", "ncbi.nlm.nih.gov", "jstor.org"
    ],
    "news": MIDDLE_EAST_NEWS_SITES,
}

RELIGIOUS_PRIORITY_SOURCES = ["islamweb.net", "dar-alifta.org", "azhar.eg"]

RELIGIOUS_KEYWORDS = [
    "حكم", "فتوى", "يجوز", "لا يجوز", "حلال", "حرام", "مكروه",
    "صلاة", "صوم", "زكاة", "حج", "عمرة", "طلاق", "نكاح", "زواج",
    "وضوء", "طهارة", "عبادة", "فقه", "شريعة", "حديث", "قرآن",
    "تفسير", "مذهب", "مذاهب", "ديني", "دين", "إسلام", "إسلامي",
    "islamic", "islam", "fiqh", "sharia", "fatwa", "halal",
    "haram", "religion", "religious"
]

NEWS_KEYWORDS = ["news", "أخبار", "breaking", "عاجل", "عاجلة", "آخر الأخبار", "latest news", "أخبار اليوم"]
MEDICAL_KEYWORDS = ["medical", "medicine", "disease", "symptom", "treatment", "drug", "medication", "patient", "clinical", "health", "diagnosis", "therapy", "dose", "dosage", "دواء", "مرض", "علاج", "جرعة", "طبي", "صحة", "أعراض"]
SCIENCE_KEYWORDS = ["physics", "chemistry", "biology", "research", "study", "science", "scientific", "paper", "journal", "experiment", "theory", "فيزياء", "كيمياء", "أحياء", "بحث علمي", "دراسة", "علمي", "نظرية", "تجربة"]

VET_ANIMAL_KEYWORDS = [
    "piglet", "piglets", "swine", "porcine", "rat", "rats",
    "mouse", "mice", "murine", "rabbit", "cattle", "bovine",
    "poultry", "broiler", "veterinary", "animal model",
    "weaning pigs", "pig model"
]

if 'stage' not in st.session_state: st.session_state.stage = 1
if 'original_query' not in st.session_state: st.session_state.original_query = ""
if 'distilled_query' not in st.session_state: st.session_state.distilled_query = ""
if 'clarification_question' not in st.session_state: st.session_state.clarification_question = ""
if 'agent_analysis' not in st.session_state: st.session_state.agent_analysis = {}
if 'last_payload' not in st.session_state: st.session_state.last_payload = ""
if 'detail_requested' not in st.session_state: st.session_state.detail_requested = False
if 'main_answer' not in st.session_state: st.session_state.main_answer = ""
if 'chat_history' not in st.session_state: st.session_state.chat_history = []
if 'search_context' not in st.session_state: st.session_state.search_context = ""
if 'fetch_debug' not in st.session_state: st.session_state.fetch_debug = ""
if 'scoutlet_failures' not in st.session_state: st.session_state.scoutlet_failures = 0
if 'scoutlet_mode' not in st.session_state: st.session_state.scoutlet_mode = "active"
if 'has_uploaded_file' not in st.session_state: st.session_state.has_uploaded_file = False
if 'detected_url' not in st.session_state: st.session_state.detected_url = ""
if 'search_cache' not in st.session_state: st.session_state.search_cache = {}

ACCOUNT_ID = st.secrets.get("CLOUDFLARE_ACCOUNT_ID", "")
API_TOKEN = st.secrets.get("CLOUDFLARE_API_TOKEN", "")
MODEL_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/zai-org/glm-4.7-flash"
VISION_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/meta/llama-3.2-11b-vision-instruct"
GRANITE_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/ibm-granite/granite-4.0-h-micro"


def call_glm(messages, temperature=0.2, max_retries=2):
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}
    payload = {"messages": messages, "temperature": temperature}
    st.session_state.last_payload = json.dumps(payload, ensure_ascii=False, indent=2)
    for attempt in range(max_retries):
        try:
            response = requests.post(MODEL_URL, headers=headers, json=payload, timeout=180)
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
        except requests.exceptions.Timeout:
            if attempt < max_retries - 1:
                time.sleep(2)
                continue
            else:
                st.error("⏳ الخادم المجاني يستغرق وقتاً طويلاً للرد. يرجى المحاولة مرة أخرى.")
                return None
        except Exception as e:
            st.error(f"خطأ في الاتصال: {e}")
            return None
    return None


def call_small_model(messages, temperature=0.2):
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}
    payload = {"messages": messages, "temperature": temperature}
    try:
        response = requests.post(GRANITE_URL, headers=headers, json=payload, timeout=90)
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
    except Exception:
        return None


def describe_image(b64_string, mime_type="image/jpeg"):
    if not API_TOKEN or not ACCOUNT_ID:
        return None
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}
    prompt = (
        "اقرأ كل النصوص الظاهرة في الصورة حرفياً وبدقة، مع الحفاظ على ترتيبها. "
        "أعد النص المستخرج فقط، دون شرح أو تعليق أو ترجمة أو وصف مشهد. "
        "إذا كانت الصورة بلا نص، فاكتب: [لا يوجد نص في الصورة]."
    )
    data_uri = f"data:{mime_type};base64,{b64_string}"
    payload = {
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_uri}}
            ]
        }],
        "max_tokens": 1200
    }
    for attempt in range(3):
        try:
            r = requests.post(VISION_URL, headers=headers, json=payload, timeout=90)
            if r.status_code == 200:
                data = r.json()
                res = data.get("result", {})
                if isinstance(res, dict):
                    ch = res.get("choices")
                    if ch:
                        out = ch[0].get("message", {}).get("content") or ""
                        if out.strip():
                            return out.strip()
                    if "response" in res and str(res["response"]).strip():
                        return str(res["response"]).strip()
        except Exception:
            pass
        time.sleep(2)
    return None


def extract_file_text(uploaded_file):
    name = (uploaded_file.name or "").lower()
    try:
        if name.endswith(".txt"):
            data = uploaded_file.read()
            try:
                return data.decode("utf-8")
            except Exception:
                return data.decode("utf-8", errors="ignore")
        if name.endswith(".pdf"):
            import io
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(uploaded_file.read()))
            pages = []
            for p in reader.pages[:30]:
                try:
                    pages.append(p.extract_text() or "")
                except Exception:
                    pass
            return "\n".join(pages).strip()
        if name.endswith(".docx"):
            import io
            from docx import Document
            doc = Document(io.BytesIO(uploaded_file.read()))
            return "\n".join(par.text for par in doc.paragraphs).strip()
        if any(name.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")):
            raw = uploaded_file.read()
            b64 = base64.b64encode(raw).decode("utf-8")
            ext = name.rsplit(".", 1)[-1]
            mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
            out = describe_image(b64, mime)
            if not out:
                return "__VISION_FAILED__"
            return out
    except Exception as e:
        return f"[تعذر استخراج نص الملف: {e}]"
    return ""


def render_answer(text, is_arabic):
    if not text:
        return
    if is_arabic:
        try:
            html = _md.markdown(text, extensions=["extra", "nl2br"])
        except Exception:
            html = text
        st.markdown(
            f'<div dir="rtl" style="text-align: right;">{html}</div>',
            unsafe_allow_html=True
        )
    else:
        st.markdown(text)


def _get_field(obj, *names):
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
    if response is None:
        return []
    if isinstance(response, dict):
        results = response.get("results", [])
        return results if isinstance(results, list) else []
    results = getattr(response, "results", [])
    return results if isinstance(results, list) else []


def _scoutlet_search(query, categories=None, time_range=None, language=None):
    kwargs = {}
    if categories: kwargs["categories"] = categories
    if time_range: kwargs["time_range"] = time_range
    if language: kwargs["language"] = language
    try:
        return search_sync(query, timeout=15, **kwargs)
    except TypeError:
        try:
            if categories:
                return search_sync(query, categories=categories)
            return search_sync(query)
        except TypeError:
            return search_sync(query)


def _normalize_results(raw_results):
    out = []
    for r in raw_results:
        title = _get_field(r, "title")
        url = _get_field(r, "url", "href", "link")
        content = _get_field(r, "content", "body", "snippet", "description")
        if not isinstance(content, str):
            content = str(content)
        if url:
            out.append({"title": str(title), "url": str(url), "content": content})
    return out


def _scoutlet_results(query, categories, time_range, language):
    if st.session_state.scoutlet_mode == "offline":
        return []
    try:
        response = _scoutlet_search(query, categories=categories, time_range=time_range, language=language)
        raw = _get_results(response)
        results = _normalize_results(raw)
        if results:
            st.session_state.scoutlet_failures = 0
            if st.session_state.scoutlet_mode != "active":
                st.session_state.scoutlet_mode = "active"
        return results
    except Exception:
        st.session_state.scoutlet_failures += 1
        if st.session_state.scoutlet_failures >= 2:
            st.session_state.scoutlet_mode = "offline"
        elif st.session_state.scoutlet_failures >= 1:
            st.session_state.scoutlet_mode = "degraded"
        return []


def _ddgs_results(query, max_results=8, is_arabic=False, category="general"):
    out = []
    if DDGS is None:
        return out
    region = "xa-ar" if is_arabic else "us-en"
    try:
        with DDGS() as ddgs:
            if category == "news":
                it = ddgs.news(query, region=region, timelimit="d", max_results=max_results)
                for r in it:
                    title = r.get("title", "")
                    url = r.get("url") or r.get("href", "")
                    body = r.get("body", "")
                    if url:
                        out.append({
                            "title": title, "url": url, "content": body,
                            "date": r.get("date", ""), "source": r.get("source", "")
                        })
            else:
                it = ddgs.text(
                    query,
                    backend="google, brave, yahoo",
                    region=region,
                    max_results=max_results
                )
                for r in it:
                    title = r.get("title", "")
                    url = r.get("href") or r.get("url", "")
                    body = r.get("body") or r.get("snippet", "")
                    if url:
                        out.append({"title": title, "url": url, "content": body})
    except Exception:
        pass

    return out
    def _dedupe_results(results):
        seen = set()
        out = []
        for r in results:
            url = str(r.get("url", "")).strip()
        if not url:
            continue
        norm = url.split("#")[0].rstrip("/")
        if norm in seen:
            continue
        seen.add(norm)
        out.append(r)
    return out


def detect_category(intent, query):
    text = f"{intent} {query}".lower()
    if any(k in text for k in RELIGIOUS_KEYWORDS):
        return "religious"
    if any(k in text for k in NEWS_KEYWORDS):
        return "news"
    if any(k in text for k in MEDICAL_KEYWORDS):
        return "medical"
    if any(k in text for k in SCIENCE_KEYWORDS):
        return "science"
    return "general"


def _is_animal_study(r):
    text = (str(r.get("title", "")) + " " + str(r.get("content", ""))).lower()
    return any(v in text for v in VET_ANIMAL_KEYWORDS)


def _score_result(r, keywords, category):
    text = (str(r.get("title", "")) + " " + str(r.get("content", ""))).lower()
    score = sum(1 for kw in keywords if kw and kw.lower() in text)
    url = str(r.get("url", ""))
    if any(d in url for d in TRUSTED_SOURCES.get(category, [])):
        score += 3
    if category == "medical":
        if any(v in text for v in VET_ANIMAL_KEYWORDS):
            score -= 4
    if category == "religious":
        for i, src in enumerate(RELIGIOUS_PRIORITY_SOURCES):
            if src in url:
                score += (20 - i * 5)
                break
    return score


def _build_query_variants(query, keywords):
    variants = [query]
    kw = [k for k in (keywords or []) if k][:3]
    if kw:
        kw_phrase = " ".join(kw)
        if kw_phrase.lower() not in query.lower():
            variants.append(f"{query} {kw_phrase}".strip())
    q_lower = (query or "").lower()
    if not any(t in q_lower for t in ["review", "guideline", "clinical", "systematic"]):
        variants.append(f"{query} review OR guideline OR systematic review")
    seen = set()
    out = []
    for v in variants:
        k = v.lower().strip()
        if k and k not in seen:
            seen.add(k)
            out.append(v)
    return out[:3]


def _rrf_merge(result_lists, keywords, category, k=60):
    scores = {}
    kw_scores = {}
    results_map = {}
    for results in result_lists:
        sorted_results = sorted(
            results,
            key=lambda r: _score_result(r, keywords, category),
            reverse=True
        )
        for rank, r in enumerate(sorted_results, 1):
            url = str(r.get("url", "")).strip()
            if not url:
                continue
            norm = url.split("#")[0].rstrip("/")
            rrf_add = 1 / (k + rank)
            if norm in scores:
                scores[norm] += rrf_add
            else:
                scores[norm] = rrf_add
                results_map[norm] = r
                kw_scores[norm] = _score_result(r, keywords, category)
    combined = {n: scores[n] + (kw_scores.get(n, 0) * 0.01) for n in scores}
    sorted_norms = sorted(combined.keys(), key=lambda x: combined[x], reverse=True)
    return [results_map[n] for n in sorted_norms]


def _extract_url(text):
    if not text:
        return None
    m = re.findall(r'https?://[^\s<>"\')\]]+', text)
    if m:
        return m[0]
    m = re.findall(r'(?:^|\s)(www\.[^\s<>"\')\]]+)', text)
    if m:
        return 'https://' + m[0]
    return None


def _is_weak_answer(answer):
    if not answer or len(answer.strip()) < 100:
        return True
    weak_phrases = [
        "لا أعرف", "لا أعلم", "لا تتوفر",
        "لا توجد معلومات كافية", "I don't know",
        "I'm not sure", "not enough information"
    ]
    if any(p in answer for p in weak_phrases):
        return True
    return False


def _should_use_small_model(query, category, is_detailed, has_file):
    if is_detailed or has_file:
        return False
    if category != "general":
        return False
    if len(query) > 120:
        return False
    complex_kw = ["قارن", "حلل", "compare", "analyze", "detailed", "in detail", "explain"]
    if any(k in query.lower() for k in complex_kw):
        return False
    return True


def get_web_results(query, keywords, intent="", is_arabic=False):
    cache_key = f"{(query or '').strip().lower()}|{(intent or '').strip().lower()}|{is_arabic}"
    if cache_key in st.session_state.search_cache:
        r_list, r_news, r_cat = st.session_state.search_cache[cache_key]
        return r_list, r_news, r_cat

    category = detect_category(intent, query)
    is_news = category == "news"

    if category == "religious":
        other_sources = ["islamqa.info", "binbaz.org.sa", "alukah.net", "kalemtayeb.com"]
        results = []
        for src in RELIGIOUS_PRIORITY_SOURCES:
            results.extend(_ddgs_results(f"site:{src} {query}", max_results=3, is_arabic=is_arabic, category="religious"))
        others_q = " OR ".join(f"site:{s}" for s in other_sources)
        results.extend(_ddgs_results(f"({query}) ({others_q})", max_results=4, is_arabic=is_arabic, category="religious"))
        if len(results) < 3:
            results.extend(_scoutlet_results(query, ["general"], None, "ar" if is_arabic else "en"))
        results = _dedupe_results(results)
        results.sort(key=lambda r: _score_result(r, keywords, "religious"), reverse=True)
        result_tuple = (results[:5], False, "religious")
        st.session_state.search_cache[cache_key] = result_tuple
        return result_tuple

    if is_news:
        sites = " OR ".join(f"site:{d}" for d in TRUSTED_SOURCES["news"])
        full_query = f"({query}) ({sites})"
        results = _scoutlet_results(full_query, ["news"], "day", "ar" if is_arabic else "en")
        if not results:
            news_query = f"{query} أخبار" if is_arabic else f"{query} news"
            results = _ddgs_results(news_query, max_results=8, is_arabic=is_arabic, category="news")
            if not results:
                results = _ddgs_results(query, max_results=8, is_arabic=is_arabic, category="news")
        results = _dedupe_results(results)
        results.sort(key=lambda r: _score_result(r, keywords, "news"), reverse=True)
        result_tuple = (results[:5], True, "news")
        st.session_state.search_cache[cache_key] = result_tuple
        return result_tuple

    result_lists = []
    variants = _build_query_variants(query, keywords)
    if st.session_state.scoutlet_mode == "offline":
        extras = [f"{query} explained", f"{query} 2025"]
        variants = list(dict.fromkeys(variants + extras))[:4]

    try:
        with ThreadPoolExecutor(max_workers=len(variants)) as ex:
            fs = [ex.submit(_ddgs_results, v, 6, is_arabic, category) for v in variants]
            for f in fs:
                try:
                    r = f.result() or []
                    if r:
                        result_lists.append(r)
                except Exception:
                    pass
    except Exception:
        pass

    categories = ["general", "science"] if category in ("medical", "science") else ["general", "news", "science"]
    scoutlet_res = _scoutlet_results(query, categories, None, None)
    if scoutlet_res:
        result_lists.append(scoutlet_res)

    if category in ("medical", "science"):
        trusted = " OR ".join(f"site:{d}" for d in TRUSTED_SOURCES[category])
        trusted_query = f"({query}) ({trusted})"
        trusted_res = _ddgs_results(trusted_query, max_results=5, is_arabic=is_arabic, category=category)
        if trusted_res:
            result_lists.append(trusted_res)

    total = sum(len(rl) for rl in result_lists)
    if total < 2:
        fallback = _ddgs_results(query, max_results=8, is_arabic=is_arabic, category=category)
        if fallback:
            result_lists.append(fallback)

    if len(result_lists) > 1:
        merged = _rrf_merge(result_lists, keywords, category)
    elif result_lists:
        merged = result_lists[0]
    else:
        merged = []

    merged = _dedupe_results(merged)
    result_tuple = (merged[:5], is_news, category)
    st.session_state.search_cache[cache_key] = result_tuple
    return result_tuple


def fetch_page_content(url, max_chars=1500):
    text = ""
    status_parts = []
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"}
    if trafilatura is not None:
        try:
            r = requests.get(url, headers=headers, timeout=20)
            if r.status_code == 200:
                extracted = trafilatura.extract(r.text, include_comments=False, include_tables=False)
                if extracted and len(extracted.strip()) >= 300:
                    text = extracted.strip()
                    status_parts.append("trafilatura: OK")
                else:
                    status_parts.append("trafilatura: short")
            else:
                status_parts.append(f"trafilatura: HTTP {r.status_code}")
        except Exception:
            status_parts.append("trafilatura: error")
    else:
        status_parts.append("trafilatura: not installed")
    if len(text) < 300:
        try:
            jr = requests.get("https://r.jina.ai/" + url, timeout=25)
            if jr.status_code == 200:
                jtext = jr.text.strip()
                if len(jtext) > len(text):
                    text = jtext
                    status_parts.append("jina: OK" if len(text) >= 300 else "jina: short")
                else:
                    status_parts.append("jina: no improvement")
            else:
                status_parts.append(f"jina: HTTP {jr.status_code}")
        except Exception:
            status_parts.append("jina: error")
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) < 50:
        text = ""
    return text[:max_chars], " | ".join(status_parts)


def search_web(query, keywords, intent="", is_arabic=False, detail_requested=False):
    results, is_news, category = get_web_results(query, keywords, intent, is_arabic)
    if not results:
        st.session_state.fetch_debug = ""
        return None
    context = ""
    total_len = 0
    debug_records = []
    for i, res in enumerate(results[:5], 1):
        title = res.get("title", "")
        url = res.get("url", "")
        text = res.get("content", "")
        if not isinstance(text, str):
            text = str(text)
        text = text.strip()
        sentences = re.split(r'(?<=[.!?؟])\s+', text)
        scored = []
        for s in sentences:
            s = s.strip()
            if len(s) < 15:
                continue
            score = sum(1 for kw in keywords if kw and kw.lower() in s.lower())
            scored.append((score, s))
        scored.sort(key=lambda x: x[0], reverse=True)
        max_sent = 5 if detail_requested else 4
        top_sent = [s[1] for s in scored[:max_sent]]
        core = " ".join(top_sent).strip()
        if not core:
            core = text[: (800 if detail_requested else 600)]
        page_text = ""
        if not is_news and i <= (2 if detail_requested else 1):
            page_text, fetch_status = fetch_page_content(url, 1500)
            debug_records.append(f"Source {i}: {fetch_status}")
        block = f"Source {i}:\nTitle: {title}\nURL: {url}\nCore Snippet: {core}\n"
        if page_text:
            block += f"Page Excerpt: {page_text}\n"
        if category == "medical" and _is_animal_study(res):
            block += "Note: This appears to be an animal study.\n"
        block += "\n"
        if total_len + len(block) > 8000:
            break
        context += block
        total_len += len(block)
    st.session_state.fetch_debug = "\n".join(debug_records)
    return context


def quick_search(query, max_results=3, is_arabic=False):
    res = _ddgs_results(query, max_results=max_results, is_arabic=is_arabic, category="general")
    if not res:
        res = _scoutlet_results(query, ["general", "news", "science"], None, None)
    res = _dedupe_results(res)
    context = ""
    for i, r in enumerate(res[:max_results], 1):
        context += (
            f"Source {i}:\nTitle: {r.get('title','')}\n"
            f"URL: {r.get('url','')}\nSnippet: {str(r.get('content',''))[:400]}\n\n"
        )
    return context
    if not ACCOUNT_ID or not API_TOKEN:
        st.warning("⚠️ لم يتم إعداد مفاتيح API.")
    else:
        if st.session_state.stage == 1:
            st.write("### 1️⃣ اكتب استفسارك")
        user_input = st.text_area("📝 اكتب سؤالك هنا (بالعربية أو الإنجليزية) — أو الصق رابطاً مباشراً:", height=100)
        uploaded_file = st.file_uploader(
            "📎 أرفق ملفاً اختيارياً (PDF / TXT / DOCX / صورة):",
            type=["pdf", "txt", "docx", "png", "jpg", "jpeg", "webp", "gif", "bmp"]
        )
        if st.session_state.scoutlet_mode != "active":
            st.info("ℹ️ البحث الأساسي (scoutlet) غير متاح حالياً؛ يُستخدم ddgs كبديل مجاني تلقائياً.")
        detail_checkbox = st.checkbox("📖 أريد شرحاً تفصيلياً وموسعاً (Detailed Explanation)")
        if st.button("🚀 تحليل السؤال"):
            st.session_state.has_uploaded_file = False
            file_text = ""
            if uploaded_file is not None:
                with st.spinner("📎 جاري استخراج محتوى الملف..."):
                    raw_text = extract_file_text(uploaded_file) or ""
                if raw_text == "__VISION_FAILED__":
                    st.error("⚠️ تعذر قراءة الصورة (فشلت 3 محاولات). أعد رفع الصورة أو حاول مجدداً.")
                    st.stop()
                if not raw_text.strip():
                    st.error("⚠️ لم يُستخرج أي نص من الملف (قد يكون PDF مصوراً أو صورة بلا نص).")
                    st.stop()
                file_text = raw_text
                st.session_state.has_uploaded_file = True
                st.success(f"✅ تم استخراج {len(file_text)} حرفاً من الملف/الصورة.")
            q_text = user_input.strip()
            if q_text == "" and not file_text:
                st.warning("الرجاء كتابة سؤال أو إرفاق ملف.")
            else:
                detected_url = _extract_url(q_text) if q_text and not file_text else None
                st.session_state.detected_url = detected_url or ""
                note = "\n\n[ملاحظة للمساعد: تم استخراج النص من الملف/الصورة أعلاه، فلا تطلب الصورة مرة أخرى.]"
                if q_text and file_text:
                    effective_query = f"{q_text}\n\n---\nمحتوى الملف المرفق:\n{file_text[:4000]}{note}"
                elif file_text:
                    effective_query = f"حلل محتوى الملف التالي وأجب عن استفساراته:\n{file_text[:4000]}{note}"
                else:
                    effective_query = q_text
                st.session_state.original_query = effective_query
                detail_keywords = ["مفصل", "تفصيلي", "بالتفصيل", "شرح مفصل", "موسع", "detailed", "in detail", "in-depth", "elaborate", "comprehensive"]
                auto_detail = any(k in effective_query.lower() for k in detail_keywords)
                st.session_state.detail_requested = bool(detail_checkbox or auto_detail)
                with st.spinner("🧠 الوكيل المركزي يحلل السؤال..."):
                    prompt = f"""
                    أنت "الوكيل المركزي". المستخدم سأل: "{effective_query[:3000]}"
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
                    if not response:
                        st.error("لم يتم الحصول على استجابة من النموذج.")
                    else:
                        try:
                            match = re.search(r'\{.*\}', response, re.DOTALL)
                            if match:
                                clean_json = match.group(0)
                                agent_data = json.loads(clean_json)
                                st.session_state.agent_analysis = agent_data
                                _intent = agent_data.get("intent", "")
                                _initial_cat = detect_category(_intent, q_text)
                                if _initial_cat == "religious":
                                    st.session_state.distilled_query = q_text or "file analysis"
                                else:
                                    st.session_state.distilled_query = agent_data.get("search_query") or q_text or "file analysis"
                                clar_q = agent_data.get("clarification_question")
                                requires = agent_data.get("requires_clarification")
                                if requires and clar_q and str(clar_q).lower() != "null" and str(clar_q).strip() != "":
                                    st.session_state.clarification_question = clar_q
                                    st.session_state.stage = 2
                                else:
                                    st.session_state.stage = 3
                                st.rerun()
                            else:
                                st.error("لم يتمكن الوكيل من صياغة الاستجابة بشكل صحيح.")
                        except Exception:
                            st.error("خطأ في فهم استجابة الوكيل المركزي.")
    elif st.session_state.stage == 2:
        st.write("### 2️⃣ توضيح إضافي")
        st.info(f"🤖 **الوكيل يسأل:** {st.session_state.clarification_question}")
        user_clarification = st.text_input("✍️ أجب لتوضيح ما تريده بالضبط:")
        if st.button("✅ تأكيد والمتابعة"):
            if user_clarification.strip() != "":
                detail_keywords = ["مفصل", "تفصيلي", "بالتفصيل", "detailed", "in detail", "elaborate"]
                if any(k in user_clarification.lower() for k in detail_keywords):
                    st.session_state.detail_requested = True
                st.session_state.original_query += f" | توضيح: {user_clarification}"
                st.session_state.distilled_query += f" | توضيح: {user_clarification}"
                st.session_state.stage = 3
                st.rerun()
    elif st.session_state.stage == 3:
        st.write("### 3️⃣ التقرير النهائي (إثراء معرفي + بحث)")
        agent_data = st.session_state.agent_analysis
        category = detect_category(agent_data.get('intent', ''), st.session_state.distilled_query)
        with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
            st.write(f"**المجال:** {agent_data.get('intent')}")
            st.write(f"**الفئة المكتشفة:** {category}")
            st.write(f"**الكلمات المفتاحية (للبحث):** {', '.join(agent_data.get('keywords_en', []))}")
            st.write(f"**السؤال المقطر:** `{st.session_state.distilled_query}`")
            st.write(f"**مستوى التفصيل المطلوب:** {'مفصل وموسع' if st.session_state.detail_requested else 'عادي (مركز)'}")
            if st.session_state.detected_url:
                st.write(f"**رابط مباشر مكتشف:** {st.session_state.detected_url}")
        is_arabic = bool(re.search(r'[\u0600-\u06FF]', st.session_state.original_query))
        if not st.session_state.main_answer:
            search_context = None
            if st.session_state.detected_url:
                with st.spinner("📄 جاري قراءة الصفحة المباشرة..."):
                    page_text, fetch_status = fetch_page_content(st.session_state.detected_url, 4000)
                if page_text and len(page_text) > 200:
                    search_context = f"Source 1 (Direct URL - user provided):\nURL: {st.session_state.detected_url}\nPage Excerpt: {page_text}\n\n"
                    st.session_state.fetch_debug = f"Direct URL: {fetch_status}"
                else:
                    st.warning(f"⚠️ تعذر قراءة الرابط المباشر ({fetch_status}). سيتم البحث في الويب بدلاً منه.")
                    st.session_state.detected_url = ""
            if not search_context:
                with st.spinner("🌐 جاري البحث في الإنترنت (متعدد المصادر)..."):
                    search_context = search_web(
                        st.session_state.distilled_query,
                        agent_data.get('keywords_en', []),
                        intent=agent_data.get('intent', ''),
                        is_arabic=is_arabic,
                        detail_requested=st.session_state.detail_requested
                    )
            if not search_context or (isinstance(search_context, str) and search_context.startswith("Search error:")):
                st.warning("لم يتم العثور على نتائج بحث ويب كافية. سيتم الاعتماد على الإضافة المعرفية.")
                search_context = "NO_SEARCH_RESULTS"
            st.session_state.search_context = search_context
            with st.spinner("📝 جاري صياغة التقرير..."):
                is_detailed = st.session_state.detail_requested
                if is_arabic:
                    detail_rule = "⚠️ قاعدة الطول: المستخدم طلب شرحاً تفصيلياً موسعاً. قدّم إجابة مطولة وشاملة ومفصلة جداً." if is_detailed else "⚠️ قاعدة الطول: المستخدم لم يطلب شرحاً موسعاً. قدّم إجابة واضحة ودقيقة ومركزة."
                    religious_hint = """
                    ⚠️ توجيه خاص للأسئلة الدينية:
                    - أجب وفق الفهم الشرعي المعتمد عند أهل العلم المعتبرين.
                    - استند إلى المصادر الموثوقة المرفقة (إسلام ويب، دار الإفتاء، الأزهر...).
                    - إذا كان في المسألة خلاف فقهي، فاذكره بإيجاز.
                    """ if category == "religious" else ""
                    prompt = f"""
                    أنت باحث علمي محترف ودقيق جداً.
                    سؤال المستخدم: "{st.session_state.original_query}"
                    ⚠️ قاعدة صارمة: يجب أن تكتب إجابتك باللغة **العربية** فقط.
                    {detail_rule}
                    {religious_hint}
                    سياق البحث من الويب:
                    --------------------
                    {search_context}
                    --------------------
                    **القسم الأول: 🧠 إضافة معرفية من المساعد**
                    - قدّم الشرح العلمي الذي يجيب على سؤال المستخدم.
                    - كن دقيقاً جداً في المصطلحات العلمية (أو الشرعية للأسئلة الدينية).
                    **القسم الثاني: الإجابة بناءً على البحث**
                    - استعرض النتائج المستخلصة من النصوص المرفقة أعلاه بشكل مترابط.
                    - إذا كان سياق البحث NO_SEARCH_RESULTS فاكتب: "لم يتم العثور على نتائج بحث ويب كافية."
                    - أضف قسم "📚 المصادر:" واذكر فيه الروابط (URLs) المستخدمة.
                    - تأكد ألا تتعارض المعلومات هنا مع القسم الأول.
                    - إذا ظهر في المصادر تنبيه (animal study)، فأضف في نهاية الإجابة قسماً قصيراً بعنوان "🧪 دراسات حيوانية (للاستئناس)" واذكرها بإيجاز.
                    استخدم تنسيق Markdown (عناوين ## أو ###، نقاط، خط عريض).
                    """
                    system_msg = "أنت باحث علمي دقيق. تلتزم باللغة العربية وتنسيق Markdown وتتبع مستوى التفصيل المطلوب."
                else:
                    detail_rule = "⚠️ DETAIL & LENGTH RULE: The user requested a detailed explanation. Provide a long, comprehensive, and thorough answer." if is_detailed else "⚠️ LENGTH RULE: The user did not request an extended explanation. Provide a clear, accurate, and focused answer."
                    religious_hint = """
                    ⚠️ Special guidance for religious questions:
                    - Answer according to mainstream scholarly understanding.
                    - Rely on the provided trusted sources (IslamWeb, Dar al-Ifta, Al-Azhar...).
                    - If there is a juristic disagreement, mention it briefly.
                    """ if category == "religious" else ""
                    prompt = f"""
                    You are a highly accurate scientific researcher.
                    User's Query: "{st.session_state.original_query}"
                    ⚠️ STRICT RULE: You MUST write your entire response in **English**.
                    {detail_rule}
                    {religious_hint}
                    Search Context:
                    --------------------
                    {search_context}
                    --------------------
                    **Section 1: 🧠 Assistant's Knowledge Add-on**
                    - Provide the scientific explanation answering the user's question.
                    **Section 2: Answer based on Web Search**
                    - Present findings from the provided context in a cohesive manner.
                    - If the context is NO_SEARCH_RESULTS, state: "No sufficient web search results were found."
                    - Add a "📚 Sources:" section at the end with the URLs used.
                    - Ensure this section does not contradict Section 1.
                    - If any source is marked as an animal study, add a short section at the end titled "🧪 Animal Studies (for context)" and summarize them briefly.
                    Use Markdown formatting (##, ###, bold, bullet points).
                    """
                    system_msg = "You are a strict scientific researcher. Answer in English with Markdown following the requested detail level."
                use_small = _should_use_small_model(
                    st.session_state.original_query,
                    category,
                    st.session_state.detail_requested,
                    st.session_state.has_uploaded_file
                )
                final_answer = None
                if use_small:
                    st.info("⚡ سؤال بسيط — استخدام النموذج السريع لتوفير الحصة.")
                    final_answer = call_small_model([
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": prompt}
                    ])
                    if final_answer is None or _is_weak_answer(final_answer):
                        st.info("↗️ الإجابة غير كافية — تصعيد إلى النموذج الكبير.")
                        final_answer = call_glm([
                            {"role": "system", "content": system_msg},
                            {"role": "user", "content": prompt}
                        ])
                else:
                    final_answer = call_glm([
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": prompt}
                    ])
                if final_answer:
                    st.session_state.main_answer = final_answer
                    st.success("✅ **النتيجة:**")
                    render_answer(final_answer, is_arabic)
                else:
                    st.error("لم يتم الحصول على إجابة نهائية من النموذج.")
        else:
            st.success("✅ **النتيجة:**")
            render_answer(st.session_state.main_answer, is_arabic)
        if st.session_state.main_answer:
            st.download_button(
                label="⬇️ تنزيل الإجابة (Markdown)",
                data=st.session_state.main_answer,
                file_name="ai_answer.md",
                mime="text/markdown",
                key="dl_main_answer"
            )
        with st.expander("🛠️ (للمطورين) عرض النصوص التي تم جلبها من البحث"):
            if st.session_state.scoutlet_mode != "active":
                st.warning(f"⚠️ حالة scoutlet: {st.session_state.scoutlet_mode} (عدد الإخفاقات: {st.session_state.scoutlet_failures})")
            if st.session_state.search_context:
                st.text(st.session_state.search_context)
                if st.session_state.fetch_debug:
                    st.markdown("**تشخيص قراءة الصفحات (Fetch diagnostics):**")
                    st.text(st.session_state.fetch_debug)
            else:
                st.text("لا توجد نصوص بحث محفوظة.")
        if st.session_state.detail_requested and st.session_state.main_answer:
            st.divider()
            st.write("### 💬 محادثة تكميلية (بناءً على التقرير أعلاه)")
            for message in st.session_state.chat_history:
                with st.chat_message(message["role"]):
                    render_answer(message["content"], is_arabic)
            placeholder = "اكتب سؤالاً تكميلياً هنا..." if is_arabic else "Type a follow-up question..."
            chat_prompt = st.chat_input(placeholder)
            if chat_prompt:
                st.session_state.chat_history.append({"role": "user", "content": chat_prompt})
                with st.chat_message("user"):
                    render_answer(chat_prompt, is_arabic)
                search_requested = any(k in chat_prompt.lower() for k in ["ابحث", "بحث", "مصادر", "search", "look up", "web search"])
                new_search_context = ""
                if search_requested:
                    with st.spinner("🌐 جاري البحث في الويب عن السؤال التكميلي..."):
                        new_search_context = quick_search(chat_prompt, is_arabic=is_arabic)
                recent_lines = []
                for msg in st.session_state.chat_history[:-1][-4:]:
                    content = msg["content"]
                    if len(content) > 500:
                        content = content[:500] + "..."
                    recent_lines.append(f"{msg['role']}: {content}")
                recent_chat = "\n".join(recent_lines)
                main_for_chat = st.session_state.main_answer
                if len(main_for_chat) > 6000:
                    main_for_chat = main_for_chat[:6000] + "\n...(تم اختصار التقرير)"
                with st.spinner("🤔 جاري التفكير في الإجابة..."):
                    if is_arabic:
                        sys = "أنت مساعد علمي خبير. تجيب بالعربية."
                        if search_requested and new_search_context:
                            search_part = f"\nنتائج بحث ويب جديدة عن السؤال التكميلي:\n{new_search_context}\n"
                            instr = """أجب على السؤال التكميلي. إن وجدت الإجابة في نتائج البحث الجديدة فاعتمد عليها واذكر مصادرها، وإلا فاعتمد على التقرير السابق، وإن لم تجد فأجب من معرفتك العلمية الذاتية مع توضيح أن ذلك خارج التقرير."""
                        else:
                            search_part = ""
                            instr = """أجب على السؤال التكميلي. أولاً اعتمد على التقرير السابق. إذا لم تجد الإجابة فيه، أجب من معرفتك العلمية الذاتية مع توضيح صراحة: (من المعرفة الذاتية خارج التقرير). استخدم Markdown."""
                        chat_prompt_text = f"التقرير السابق:\n\"\"\"{main_for_chat}\"\"\"\n\nآخر الرسائل:\n{recent_chat}\n{search_part}\nالسؤال التكميلي: \"{chat_prompt}\"\n\n{instr}"
                    else:
                        sys = "You are an expert scientific assistant. Answer in English."
                        if search_requested and new_search_context:
                            search_part = f"\nNew web search results for the follow-up:\n{new_search_context}\n"
                            instr = """Answer the follow-up question. If the new search results contain the answer, rely on them and cite sources; otherwise rely on the previous report; if not found, answer from your internal scientific knowledge and clearly state that it is outside the report."""
                        else:
                            search_part = ""
                            instr = """Answer the follow-up question. First rely on the previous report. If not found there, answer from your internal scientific knowledge and clearly state: (From internal knowledge, outside the report). Use Markdown."""
                        chat_prompt_text = f"Previous report:\n\"\"\"{main_for_chat}\"\"\"\n\nRecent messages:\n{recent_chat}\n{search_part}\nFollow-up question: \"{chat_prompt}\"\n\n{instr}"
                    chat_response = call_glm([
                        {"role": "system", "content": sys},
                        {"role": "user", "content": chat_prompt_text}
                    ])
           if chat_response:
    st.session_state.chat_history.append({"role": "assistant", "content": chat_response})
    with st.chat_message("assistant"):
        render_answer(chat_response, is_arabic)
           else:
    st.error("حدث خطأ أثناء الرد على السؤال التكميلي.")         
                        
                                    
                    
            
                
st.divider()
if st.button("🔙 بدء بحث جديد"):
    st.session_state.stage = 1
    st.session_state.original_query = ""
    st.session_state.distilled_query = ""
    st.session_state.clarification_question = ""
    st.session_state.agent_analysis = {}
    st.session_state.last_payload = ""
    st.session_state.detail_requested = False
    st.session_state.main_answer = ""
    st.session_state.chat_history = []
    st.session_state.search_context = ""
    st.session_state.fetch_debug = ""
    st.session_state.scoutlet_failures = 0
    st.session_state.scoutlet_mode = "active"
    st.session_state.has_uploaded_file = False
    st.session_state.detected_url = ""
    st.rerun()
    
