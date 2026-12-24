import base64, copy, io, json, re, time
from concurrent.futures import ThreadPoolExecutor

import markdown as _md
import requests
import streamlit as st

try:
    from scoutlet import search_sync
except ImportError:
    search_sync = None
try:
    from ddgs import DDGS
except ImportError:
    try:
        from duckduckgo_search import DDGS
    except ImportError:
        DDGS = None
try:
    import trafilatura
except ImportError:
    trafilatura = None

st.set_page_config(page_title="المساعد العلمي المعرفي", page_icon="🧠", layout="wide")
st.title("🧠 المساعد العلمي المعرفي")

# ───────────── الإعدادات والثوابت ─────────────
NEWS_SITES = ["aljazeera.net", "bbc.com/arabic", "alarabiya.net", "reuters.com", "aawsat.com",
              "al-monitor.com", "ahram.org.eg", "skynewsarabia.com", "middleeasteye.net"]
TRUSTED = {
    "medical": ["pubmed.ncbi.nlm.nih.gov", "who.int", "cdc.gov", "clevelandclinic.org",
                "mayoclinic.org", "drugs.com", "fda.gov", "webmd.com", "msdmanuals.com"],
    "science": ["arxiv.org", "nature.com", "science.org", "sciencedirect.com",
                "ncbi.nlm.nih.gov", "jstor.org"],
    "news": NEWS_SITES,
}
RELIGIOUS_PRIORITY = ["islamweb.net", "dar-alifta.org", "azhar.eg"]  # الترتيب مهم
RELIGIOUS_OTHER = ["islamqa.info", "binbaz.org.sa", "alukah.net", "kalemtayeb.com"]
KEYWORDS = {
    "religious": ["حكم", "فتوى", "يجوز", "لا يجوز", "حلال", "حرام", "مكروه", "صلاة", "صوم", "زكاة",
                  "حج", "عمرة", "طلاق", "نكاح", "زواج", "وضوء", "طهارة", "عبادة", "فقه", "شريعة",
                  "حديث", "قرآن", "تفسير", "مذهب", "مذاهب", "ديني", "دين", "إسلام", "إسلامي",
                  "islamic", "islam", "fiqh", "sharia", "fatwa", "halal", "haram", "religion", "religious"],
    "news": ["news", "أخبار", "breaking", "عاجل", "عاجلة", "آخر الأخبار", "latest news", "أخبار اليوم"],
    "medical": ["medical", "medicine", "disease", "symptom", "treatment", "drug", "medication", "patient",
                "clinical", "health", "diagnosis", "therapy", "dose", "dosage", "دواء", "مرض", "علاج",
                "جرعة", "طبي", "صحة", "أعراض"],
    "science": ["physics", "chemistry", "biology", "research", "study", "science", "scientific", "paper",
                "journal", "experiment", "theory", "فيزياء", "كيمياء", "أحياء", "بحث علمي", "دراسة",
                "علمي", "نظرية", "تجربة"],
}
ANIMAL_WORDS = ["piglet", "piglets", "swine", "porcine", "rat", "rats", "mouse", "mice", "murine", "rabbit",
                "cattle", "bovine", "poultry", "broiler", "veterinary", "animal model", "weaning pigs", "pig model"]
DETAIL_WORDS = ["مفصل", "تفصيلي", "بالتفصيل", "شرح مفصل", "موسع", "detailed", "in detail",
                "in-depth", "elaborate", "comprehensive"]
UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0 Mobile Safari/537.36"}

ACCOUNT_ID = st.secrets.get("CLOUDFLARE_ACCOUNT_ID", "")
API_TOKEN = st.secrets.get("CLOUDFLARE_API_TOKEN", "")
GLM = "@cf/zai-org/glm-4.7-flash"
VISION = "@cf/meta/llama-3.2-11b-vision-instruct"
GRANITE = "@cf/ibm-granite/granite-4.0-h-micro"

DEFAULTS = dict(stage=1, original_query="", distilled_query="", clarification_question="",
                agent_analysis={}, detail_requested=False, main_answer="", chat_history=[],
                search_context="", fetch_debug="", scoutlet_failures=0,
                scoutlet_mode="active" if search_sync else "offline",
                has_uploaded_file=False, detected_url="", search_cache={}, errors=[])
for _k, _v in DEFAULTS.items():
    st.session_state.setdefault(_k, copy.deepcopy(_v))


def reset():
    for k, v in DEFAULTS.items():
        if k != "search_cache":
            st.session_state[k] = copy.deepcopy(v)


_ddgs_errors = []


def log(msg):
    st.session_state.errors.append(str(msg)[:300])


# ───────────── النصوص (عربي / إنجليزي) ─────────────
T = {
    "ar": dict(
        sys="أنت باحث علمي دقيق. تلتزم باللغة العربية وتنسيق Markdown وتتبع مستوى التفصيل المطلوب.",
        detail_yes="⚠️ قاعدة الطول: المستخدم طلب شرحاً تفصيلياً موسعاً. قدّم إجابة مطولة وشاملة ومفصلة جداً.",
        detail_no="⚠️ قاعدة الطول: المستخدم لم يطلب شرحاً موسعاً. قدّم إجابة واضحة ودقيقة ومركزة.",
        religious=("⚠️ توجيه خاص للأسئلة الدينية:\n"
                   "- أجب وفق الفهم الشرعي المعتمد عند أهل العلم المعتبرين.\n"
                   "- استند إلى المصادر الموثوقة المرفقة (إسلام ويب، دار الإفتاء، الأزهر...).\n"
                   "- إذا كان في المسألة خلاف فقهي، فاذكره بإيجاز."),
        report=("أنت باحث علمي محترف ودقيق جداً.\n"
                "سؤال المستخدم: \"{q}\"\n"
                "⚠️ قاعدة صارمة: يجب أن تكتب إجابتك باللغة **العربية** فقط.\n"
                "{detail}\n{religious}\n"
                "سياق البحث من الويب:\n--------------------\n{ctx}\n--------------------\n"
                "**القسم الأول: 🧠 إضافة معرفية من المساعد**\n"
                "- قدّم الشرح العلمي الذي يجيب على سؤال المستخدم.\n"
                "- كن دقيقاً جداً في المصطلحات العلمية (أو الشرعية للأسئلة الدينية).\n"
                "**القسم الثاني: الإجابة بناءً على البحث**\n"
                "- استعرض النتائج المستخلصة من النصوص المرفقة أعلاه بشكل مترابط.\n"
                "- إذا كان سياق البحث NO_SEARCH_RESULTS فاكتب: \"لم يتم العثور على نتائج بحث ويب كافية.\"\n"
                "- أضف قسم \"📚 المصادر:\" واذكر فيه الروابط (URLs) المستخدمة.\n"
                "- تأكد ألا تتعارض المعلومات هنا مع القسم الأول.\n"
                "- إذا ظهر في المصادر تنبيه (animal study)، فأضف في نهاية الإجابة قسماً قصيراً بعنوان "
                "\"🧪 دراسات حيوانية (للاستئناس)\" واذكرها بإيجاز.\n"
                "استخدم تنسيق Markdown (عناوين ## أو ###، نقاط، خط عريض)."),
        fu_sys="أنت مساعد علمي خبير. تجيب بالعربية.",
        fu_search="\nنتائج بحث ويب جديدة عن السؤال التكميلي:\n{ctx}\n",
        fu_instr_search=("أجب على السؤال التكميلي. إن وجدت الإجابة في نتائج البحث الجديدة فاعتمد عليها واذكر "
                         "مصادرها، وإلا فاعتمد على التقرير السابق، وإن لم تجد فأجب من معرفتك العلمية الذاتية "
                         "مع توضيح أن ذلك خارج التقرير."),
        fu_instr=("أجب على السؤال التكميلي. أولاً اعتمد على التقرير السابق. إذا لم تجد الإجابة فيه، أجب من "
                  "معرفتك العلمية الذاتية مع توضيح صراحة: (من المعرفة الذاتية خارج التقرير). استخدم Markdown."),
        fu_prompt=("التقرير السابق:\n\"\"\"{main}\"\"\"\n\nآخر الرسائل:\n{recent}\n{search}\n"
                   "السؤال التكميلي: \"{q}\"\n\n{instr}"),
        trunc="\n...(تم اختصار التقرير)",
        placeholder="اكتب سؤالاً تكميلياً هنا...",
        disclaimer={"medical": "⚕️ تنبيه: المعلومات الطبية للاستئناس والتثقيف فقط، وليست بديلاً عن استشارة الطبيب المختص.",
                    "religious": "🕌 تنبيه: الإجابة آلية للاستئناس بالمصادر المذكورة. للفتوى الخاصة بحالتك راجع "
                                 "دار الإفتاء أو عالماً موثوقاً."},
    ),
    "en": dict(
        sys="You are a strict scientific researcher. Answer in English with Markdown following the requested detail level.",
        detail_yes="⚠️ DETAIL & LENGTH RULE: The user requested a detailed explanation. Provide a long, comprehensive, and thorough answer.",
        detail_no="⚠️ LENGTH RULE: The user did not request an extended explanation. Provide a clear, accurate, and focused answer.",
        religious=("⚠️ Special guidance for religious questions:\n"
                   "- Answer according to mainstream scholarly understanding.\n"
                   "- Rely on the provided trusted sources (IslamWeb, Dar al-Ifta, Al-Azhar...).\n"
                   "- If there is a juristic disagreement, mention it briefly."),
        report=("You are a highly accurate scientific researcher.\n"
                "User's Query: \"{q}\"\n"
                "⚠️ STRICT RULE: You MUST write your entire response in **English**.\n"
                "{detail}\n{religious}\n"
                "Search Context:\n--------------------\n{ctx}\n--------------------\n"
                "**Section 1: 🧠 Assistant's Knowledge Add-on**\n"
                "- Provide the scientific explanation answering the user's question.\n"
                "**Section 2: Answer based on Web Search**\n"
                "- Present findings from the provided context in a cohesive manner.\n"
                "- If the context is NO_SEARCH_RESULTS, state: \"No sufficient web search results were found.\"\n"
                "- Add a \"📚 Sources:\" section at the end with the URLs used.\n"
                "- Ensure this section does not contradict Section 1.\n"
                "- If any source is marked as an animal study, add a short section at the end titled "
                "\"🧪 Animal Studies (for context)\" and summarize them briefly.\n"
                "Use Markdown formatting (##, ###, bold, bullet points)."),
        fu_sys="You are an expert scientific assistant. Answer in English.",
        fu_search="\nNew web search results for the follow-up:\n{ctx}\n",
        fu_instr_search=("Answer the follow-up question. If the new search results contain the answer, rely on them "
                         "and cite sources; otherwise rely on the previous report; if not found, answer from your "
                         "internal scientific knowledge and clearly state that it is outside the report."),
        fu_instr=("Answer the follow-up question. First rely on the previous report. If not found there, answer from "
                  "your internal scientific knowledge and clearly state: (From internal knowledge, outside the report). "
                  "Use Markdown."),
        fu_prompt=("Previous report:\n\"\"\"{main}\"\"\"\n\nRecent messages:\n{recent}\n{search}\n"
                   "Follow-up question: \"{q}\"\n\n{instr}"),
        trunc="\n...(report truncated)",
        placeholder="Type a follow-up question...",
        disclaimer={"medical": "⚕️ Note: Medical information is for education only and is not a substitute for a doctor.",
                    "religious": "🕌 Note: This is an automated summary of the cited sources. For a personal ruling, "
                                 "consult Dar al-Ifta or a trusted scholar."},
    ),
}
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
# ───────────── نماذج Cloudflare (مجانية) ─────────────
def _cf(model, messages, temperature=0.2, timeout=180, retries=1, **extra):
    url = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/{model}"
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}
    payload = {"messages": messages, **extra}
    if temperature is not None:
        payload["temperature"] = temperature
    for i in range(retries):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=timeout)
            r.raise_for_status()
            res = r.json().get("result") or {}
            if isinstance(res, dict):
                if res.get("choices"):
                    return res["choices"][0].get("message", {}).get("content")
                return res.get("response")
            return None
        except requests.exceptions.Timeout:
            log(f"{model}: timeout ({i + 1}/{retries})")
            time.sleep(2)
        except Exception as e:
            log(f"{model}: {e}")
            return None
    return None


def call_glm(messages):
    return _cf(GLM, messages, retries=2)


def call_small(messages):
    return _cf(GRANITE, messages, timeout=90)


def describe_image(b64, mime):
    prompt = ("اقرأ كل النصوص الظاهرة في الصورة حرفياً وبدقة، مع الحفاظ على ترتيبها. "
              "أعد النص المستخرج فقط، دون شرح أو تعليق أو ترجمة أو وصف مشهد. "
              "إذا كانت الصورة بلا نص، فاكتب: [لا يوجد نص في الصورة].")
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]
    for _ in range(3):
        out = _cf(VISION, msgs, temperature=None, timeout=90, max_tokens=1200)
        if out and str(out).strip():
            return str(out).strip()
        time.sleep(2)
    return None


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
            ext = name.rsplit(".", 1)[-1]
            mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
            return describe_image(base64.b64encode(f.read()).decode(), mime) or "__VISION_FAILED__"
    except Exception as e:
        return f"[تعذر استخراج نص الملف: {e}]"
    return ""


def render_answer(text, is_arabic):
    if not text:
        return
    if not is_arabic:
        st.markdown(text)
        return
    try:
        html = _md.markdown(text, extensions=["extra", "nl2br"])
    except Exception:
        html = text
    st.markdown(f'<div dir="rtl" style="text-align: right;">{html}</div>', unsafe_allow_html=True)


# ───────────── البحث ─────────────
def _field(o, *names):
    for n in names:
        v = o.get(n) if isinstance(o, dict) else getattr(o, n, None)
        if v is not None:
            return v
    return ""


def _norm(url):
    return url.split("#")[0].rstrip("/")


def dedupe(results):
    seen, out = set(), []
    for r in results:
        url = str(r.get("url", "")).strip()
        if url and _norm(url) not in seen:
            seen.add(_norm(url))
            out.append(r)
    return out


def scoutlet(query, categories=None, time_range=None, language=None):
    ss = st.session_state
    if search_sync is None or ss.scoutlet_mode == "offline":
        return []
    kw = {k: v for k, v in dict(categories=categories, time_range=time_range, language=language).items() if v}
    try:
        try:
            resp = search_sync(query, timeout=15, **kw)
        except TypeError:
            resp = search_sync(query)
        raw = resp.get("results", []) if isinstance(resp, dict) else getattr(resp, "results", [])
        out = [{"title": str(_field(r, "title")), "url": str(_field(r, "url", "href", "link")),
                "content": str(_field(r, "content", "body", "snippet", "description"))}
               for r in (raw if isinstance(raw, list) else [])]
        out = [r for r in out if r["url"]]
        if out:
            ss.scoutlet_failures, ss.scoutlet_mode = 0, "active"
        return out
    except Exception as e:
        log(f"scoutlet: {e}")
        ss.scoutlet_failures += 1
        ss.scoutlet_mode = "offline" if ss.scoutlet_failures >= 2 else "degraded"
        return []


def ddgs(query, n=8, ar=False, cat="general"):
    if DDGS is None:
        return []
    region = "xa-ar" if ar else "us-en"
    try:
        with DDGS() as d:
            if cat == "news":
                it = d.news(query, region=region, timelimit="d", max_results=n)
            else:
                it = d.text(query, backend="google, brave, yahoo", region=region, max_results=n)
            return [{"title": r.get("title", ""), "url": r.get("href") or r.get("url", ""),
                     "content": r.get("body") or r.get("snippet", "")}
                    for r in it if r.get("href") or r.get("url")]
    except Exception as e:
        _ddgs_errors.append(f"ddgs: {e}")
        return []


def detect_category(intent, query):
    text = f"{intent} {query}".lower()
    for cat in ("religious", "news", "medical", "science"):
        if any(k in text for k in KEYWORDS[cat]):
            return cat
    return "general"


def _text(r):
    return (str(r.get("title", "")) + " " + str(r.get("content", ""))).lower()


def is_animal_study(r):
    return any(v in _text(r) for v in ANIMAL_WORDS)


def score(r, keywords, cat):
    s = sum(1 for k in keywords if k and k.lower() in _text(r))
    url = str(r.get("url", ""))
    if any(d in url for d in TRUSTED.get(cat, [])):
        s += 3
    if cat == "medical" and is_animal_study(r):
        s -= 4
    if cat == "religious":
        for i, src in enumerate(RELIGIOUS_PRIORITY):
            if src in url:
                s += 20 - i * 5
                break
    return s
    def query_variants(query, keywords):
        out = [query]
    kw = " ".join([k for k in (keywords or []) if k][:3])
    if kw and kw.lower() not in query.lower():
        out.append(f"{query} {kw}".strip())
    if not any(t in query.lower() for t in ["review", "guideline", "clinical", "systematic"]):
        out.append(f"{query} review OR guideline OR systematic review")
    uniq = list(dict.fromkeys(v for v in out if v.strip()))
    return uniq[:3]


def rrf_merge(lists, keywords, cat, k=60):
    rrf, kwsc, rmap = {}, {}, {}
    for results in lists:
        ranked = sorted(results, key=lambda r: score(r, keywords, cat), reverse=True)
        for rank, r in enumerate(ranked, 1):
            url = str(r.get("url", "")).strip()
            if not url:
                continue
            n = _norm(url)
            rrf[n] = rrf.get(n, 0) + 1 / (k + rank)
            if n not in rmap:
                rmap[n], kwsc[n] = r, score(r, keywords, cat)
    order = sorted(rrf, key=lambda n: rrf[n] + kwsc[n] * 0.01, reverse=True)
    return [rmap[n] for n in order]


def _pool(jobs):
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        return list(ex.map(lambda j: ddgs(*j), jobs))


def search_religious(query, keywords, ar):
    others = " OR ".join(f"site:{s}" for s in RELIGIOUS_OTHER)
    jobs = [(f"site:{s} {query}", 3, ar, "religious") for s in RELIGIOUS_PRIORITY]
    jobs.append((f"({query}) ({others})", 4, ar, "religious"))
    res = [r for lst in _pool(jobs) for r in lst]
    if len(res) < 3:
        res += scoutlet(query, ["general"], None, "ar" if ar else "en")
    res = dedupe(res)
    res.sort(key=lambda r: score(r, keywords, "religious"), reverse=True)
    return res


def search_news(query, keywords, ar):
    sites = " OR ".join(f"site:{d}" for d in TRUSTED["news"])
    res = scoutlet(f"({query}) ({sites})", ["news"], "day", "ar" if ar else "en")
    if not res:
        res = ddgs(f"{query} أخبار" if ar else f"{query} news", 8, ar, "news") or ddgs(query, 8, ar, "news")
    res = dedupe(res)
    res.sort(key=lambda r: score(r, keywords, "news"), reverse=True)
    return res

def query_variants(query, keywords):
    out = [query]
    kw = " ".join([k for k in (keywords or []) if k][:3])
    if kw and kw.lower() not in query.lower():
        out.append(f"{query} {kw}".strip())
    if not any(t in query.lower() for t in ["review", "guideline", "clinical", "systematic"]):
        out.append(f"{query} review OR guideline OR systematic review")
    uniq = list(dict.fromkeys(v for v in out if v.strip()))
    return uniq[:3]


def search_general(query, keywords, ar, cat):
    variants = query_variants(query, keywords)
    if st.session_state.scoutlet_mode == "offline":
        variants = list(dict.fromkeys(variants + [f"{query} explained", f"{query} 2025"]))[:4]
    lists = [r for r in _pool([(v, 6, ar, cat) for v in variants]) if r]
    cats = ["general", "science"] if cat in ("medical", "science") else ["general", "news", "science"]
    sc = scoutlet(query, cats, None, None)
    if sc:
        lists.append(sc)
    if cat in ("medical", "science"):
        sites = " OR ".join(f"site:{d}" for d in TRUSTED[cat])
        tr = ddgs(f"({query}) ({sites})", 5, ar, cat)
        if tr:
            lists.append(tr)
    if sum(len(x) for x in lists) < 2:
        fb = ddgs(query, 8, ar, cat)
        if fb:
            lists.append(fb)
    merged = rrf_merge(lists, keywords, cat) if len(lists) > 1 else (lists[0] if lists else [])
    return dedupe(merged)


def get_web_results(query, keywords, intent, ar):
    ss = st.session_state
    key = f"{(query or '').strip().lower()}|{(intent or '').strip().lower()}|{ar}"
    if key in ss.search_cache:
        return ss.search_cache[key]
    cat = detect_category(intent, query)
    if cat == "religious":
        res = search_religious(query, keywords, ar)
    elif cat == "news":
        res = search_news(query, keywords, ar)
    else:
        res = search_general(query, keywords, ar, cat)
    ss.errors += _ddgs_errors[:]
    _ddgs_errors.clear()
    out = (res[:5], cat == "news", cat)
    if res:
        ss.search_cache[key] = out
    return out


def fetch_page(url, max_chars=1500):
    text, status = "", []
    if trafilatura is None:
        status.append("trafilatura: not installed")
    else:
        try:
            r = requests.get(url, headers=UA, timeout=20)
            if r.status_code != 200:
                status.append(f"trafilatura: HTTP {r.status_code}")
            else:
                ex = (trafilatura.extract(r.text, include_comments=False, include_tables=False) or "").strip()
                if len(ex) >= 300:
                    text = ex
                status.append("trafilatura: OK" if text else "trafilatura: short")
        except Exception:
            status.append("trafilatura: error")
    if len(text) < 300:
        try:
            jr = requests.get("https://r.jina.ai/" + url, timeout=25)
            if jr.status_code != 200:
                status.append(f"jina: HTTP {jr.status_code}")
            elif len(jr.text.strip()) > len(text):
                text = jr.text.strip()
                status.append("jina: OK" if len(text) >= 300 else "jina: short")
            else:
                status.append("jina: no improvement")
        except Exception:
            status.append("jina: error")
    text = re.sub(r"\s+", " ", text).strip()
    return (text[:max_chars] if len(text) >= 50 else ""), " | ".join(status)


def search_web(query, keywords, intent="", ar=False, detailed=False):
    results, is_news, cat = get_web_results(query, keywords, intent, ar)
    if not results:
        st.session_state.fetch_debug = ""
        return None
    ctx, debug = "", []
    for i, res in enumerate(results[:5], 1):
        text = str(res.get("content", "")).strip()
        sents = [s.strip() for s in re.split(r"(?<=[.!?؟])\s+", text) if len(s.strip()) >= 15]
        sents.sort(key=lambda s: sum(1 for k in keywords if k and k.lower() in s.lower()), reverse=True)
        core = " ".join(sents[:5 if detailed else 4]) or text[:800 if detailed else 600]
        block = f"Source {i}:\nTitle: {res.get('title', '')}\nURL: {res.get('url', '')}\nCore Snippet: {core}\n"
        if not is_news and i <= (2 if detailed else 1):
            page, status = fetch_page(res.get("url", ""), 1500)
            debug.append(f"Source {i}: {status}")
            if page:
                block += f"Page Excerpt: {page}\n"
        if cat == "medical" and is_animal_study(res):
            block += "Note: This appears to be an animal study.\n"
        block += "\n"
        if len(ctx) + len(block) > 8000:
            break
        ctx += block
    st.session_state.fetch_debug = "\n".join(debug)
    return ctx


def quick_search(query, n=3, ar=False):
    res = ddgs(query, n, ar) or scoutlet(query, ["general", "news", "science"])
    return "".join(f"Source {i}:\nTitle: {r.get('title', '')}\nURL: {r.get('url', '')}\n"
                   f"Snippet: {str(r.get('content', ''))[:400]}\n\n"
                   for i, r in enumerate(dedupe(res)[:n], 1))


def extract_url(text):
    m = re.findall(r'https?://[^\s<>"\')\]]+', text or "")
    if m:
        return m[0]
    m = re.findall(r'(?:^|\s)(www\.[^\s<>"\')\]]+)', text or "")
    return "https://" + m[0] if m else None


def is_weak(answer):
    weak = ["لا أعرف", "لا أعلم", "لا تتوفر", "لا توجد معلومات كافية",
            "I don't know", "I'm not sure", "not enough information"]
    return not answer or len(answer.strip()) < 100 or any(p in answer for p in weak)


def use_small_model(query, cat, detailed, has_file):
    if detailed or has_file or cat != "general" or len(query) > 120:
        return False
    return not any(k in query.lower() for k in ["قارن", "حلل", "compare", "analyze", "detailed", "in detail", "explain"])
    # ───────────── المراحل ─────────────
def stage1():
    ss = st.session_state
    st.write("### 1️⃣ اكتب استفسارك")
    user_input = st.text_area("📝 اكتب سؤالك هنا (بالعربية أو الإنجليزية) — أو الصق رابطاً مباشراً:", height=100)
    up = st.file_uploader("📎 أرفق ملفاً اختيارياً (PDF / TXT / DOCX / صورة):",
                          type=["pdf", "txt", "docx", "png", "jpg", "jpeg", "webp", "gif", "bmp"])
    if ss.scoutlet_mode != "active":
        st.info("ℹ️ البحث الأساسي (scoutlet) غير متاح حالياً؛ يُستخدم ddgs كبديل مجاني تلقائياً.")
    detail_cb = st.checkbox("📖 أريد شرحاً تفصيلياً وموسعاً (Detailed Explanation)")
    if not st.button("🚀 تحليل السؤال"):
        return
    ss.has_uploaded_file = False
    file_text = ""
    if up is not None:
        with st.spinner("📎 جاري استخراج محتوى الملف..."):
            raw = extract_file_text(up) or ""
        if raw == "__VISION_FAILED__":
            st.error("⚠️ تعذر قراءة الصورة (فشلت 3 محاولات). أعد رفع الصورة أو حاول مجدداً.")
            return
        if not raw.strip():
            st.error("⚠️ لم يُستخرج أي نص من الملف (قد يكون PDF مصوراً أو صورة بلا نص).")
            return
        file_text, ss.has_uploaded_file = raw, True
        st.success(f"✅ تم استخراج {len(file_text)} حرفاً من الملف/الصورة.")
    q = user_input.strip()
    if not q and not file_text:
        st.warning("الرجاء كتابة سؤال أو إرفاق ملف.")
        return
    ss.detected_url = (extract_url(q) if q and not file_text else None) or ""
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
        resp = call_glm([{"role": "system", "content": "أنت خبير هندسة استعلامات. تخرج JSON فقط."},
                         {"role": "user", "content": AGENT_PROMPT.replace("__Q__", eff[:3000])}])
    if not resp:
        st.error("لم يتم الحصول على استجابة من النموذج.")
        return
    try:
        m = re.search(r"\{.*\}", resp, re.DOTALL)
        data = json.loads(m.group(0)) if m else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        st.error("لم يتمكن الوكيل من صياغة الاستجابة بشكل صحيح.")
        return
    data["keywords_en"] = [str(k) for k in (data.get("keywords_en") or [])]
    ss.agent_analysis = data
    if detect_category(data.get("intent", ""), q) == "religious":
        ss.distilled_query = q or "file analysis"
    else:
        ss.distilled_query = data.get("search_query") or q or "file analysis"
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
    ss.stage = 3
    st.rerun()


def generate_report(data, cat, ar):
    ss = st.session_state
    ctx = None
    if ss.detected_url:
        with st.spinner("📄 جاري قراءة الصفحة المباشرة..."):
            page, status = fetch_page(ss.detected_url, 4000)
        if len(page) > 200:
            ctx = f"Source 1 (Direct URL - user provided):\nURL: {ss.detected_url}\nPage Excerpt: {page}\n\n"
            ss.fetch_debug = f"Direct URL: {status}"
        else:
            st.warning(f"⚠️ تعذر قراءة الرابط المباشر ({status}). سيتم البحث في الويب بدلاً منه.")
            ss.detected_url = ""
    if not ctx:
        with st.spinner("🌐 جاري البحث في الإنترنت (متعدد المصادر)..."):
            ctx = search_web(ss.distilled_query, data.get("keywords_en", []), data.get("intent", ""),
                             ar, ss.detail_requested)
    if not ctx:
        st.warning("لم يتم العثور على نتائج بحث ويب كافية. سيتم الاعتماد على الإضافة المعرفية.")
        ctx = "NO_SEARCH_RESULTS"
    ss.search_context = ctx
    t = T["ar" if ar else "en"]
    prompt = t["report"].format(q=ss.original_query, ctx=ctx, religious=t["religious"] if cat == "religious" else "",
                                detail=t["detail_yes"] if ss.detail_requested else t["detail_no"])
    msgs = [{"role": "system", "content": t["sys"]}, {"role": "user", "content": prompt}]
    with st.spinner("📝 جاري صياغة التقرير..."):
        answer = None
        if use_small_model(ss.original_query, cat, ss.detail_requested, ss.has_uploaded_file):
            st.info("⚡ سؤال بسيط — استخدام النموذج السريع لتوفير الحصة.")
            answer = call_small(msgs)
            if is_weak(answer):
                st.info("↗️ الإجابة غير كافية — تصعيد إلى النموذج الكبير.")
                answer = None
        answer = answer or call_glm(msgs)
    if answer:
        ss.main_answer = answer
        st.success("✅ **النتيجة:**")
        render_answer(answer, ar)
    else:
        st.error("لم يتم الحصول على إجابة نهائية من النموذج.")


def followup(ar):
    ss = st.session_state
    t = T["ar" if ar else "en"]
    st.divider()
    st.write("### 💬 محادثة تكميلية (بناءً على التقرير أعلاه)")
    for m in ss.chat_history:
        with st.chat_message(m["role"]):
            render_answer(m["content"], ar)
    q = st.chat_input(t["placeholder"])
    if not q:
        return
    ss.chat_history.append({"role": "user", "content": q})
    with st.chat_message("user"):
        render_answer(q, ar)
    wants_search = any(k in q.lower() for k in ["ابحث", "بحث", "مصادر", "search", "look up", "web search"])
    new_ctx = ""
    if wants_search:
        with st.spinner("🌐 جاري البحث في الويب عن السؤال التكميلي..."):
            new_ctx = quick_search(q, ar=ar)
    recent = "\n".join(f"{m['role']}: {m['content'][:500] + ('...' if len(m['content']) > 500 else '')}"
                       for m in ss.chat_history[:-1][-4:])
    main = ss.main_answer
    if len(main) > 6000:
        main = main[:6000] + t["trunc"]
    searched = wants_search and bool(new_ctx)
    prompt = t["fu_prompt"].format(main=main, recent=recent, q=q,
                                   search=t["fu_search"].format(ctx=new_ctx) if searched else "",
                                   instr=t["fu_instr_search"] if searched else t["fu_instr"])
    with st.spinner("🤔 جاري التفكير في الإجابة..."):
        reply = call_glm([{"role": "system", "content": t["fu_sys"]}, {"role": "user", "content": prompt}])
    if reply:
        ss.chat_history.append({"role": "assistant", "content": reply})
        with st.chat_message("assistant"):
            render_answer(reply, ar)
    else:
        st.error("حدث خطأ أثناء الرد على السؤال التكميلي.")


def stage3():
    ss = st.session_state
    data = ss.agent_analysis
    cat = detect_category(data.get("intent", ""), ss.distilled_query)
    st.write("### 3️⃣ التقرير النهائي (إثراء معرفي + بحث)")
    with st.expander("🔍 تحليل الوكيل (اضغط للتفاصيل)"):
        st.write(f"**المجال:** {data.get('intent')}")
        st.write(f"**الفئة المكتشفة:** {cat}")
        st.write(f"**الكلمات المفتاحية (للبحث):** {', '.join(data.get('keywords_en', []))}")
        st.write(f"**السؤال المقطر:** `{ss.distilled_query}`")
        st.write(f"**مستوى التفصيل المطلوب:** {'مفصل وموسع' if ss.detail_requested else 'عادي (مركز)'}")
        if ss.detected_url:
            st.write(f"**رابط مباشر مكتشف:** {ss.detected_url}")
    ar = bool(re.search(r"[\u0600-\u06FF]", ss.original_query))
    if ss.main_answer:
        st.success("✅ **النتيجة:**")
        render_answer(ss.main_answer, ar)
    else:
        generate_report(data, cat, ar)
    if ss.main_answer:
        note = T["ar" if ar else "en"]["disclaimer"].get(cat)
        if note:
            st.caption(note)
        st.download_button("⬇️ تنزيل الإجابة (Markdown)", data=ss.main_answer,
                           file_name="ai_answer.md", mime="text/markdown", key="dl_main_answer")
    with st.expander("🛠️ (للمطورين) عرض النصوص التي تم جلبها من البحث"):
        if ss.scoutlet_mode != "active":
            st.warning(f"⚠️ حالة scoutlet: {ss.scoutlet_mode} (عدد الإخفاقات: {ss.scoutlet_failures})")
        if ss.search_context:
            st.text(ss.search_context)
            if ss.fetch_debug:
                st.markdown("**تشخيص قراءة الصفحات (Fetch diagnostics):**")
                st.text(ss.fetch_debug)
        else:
            st.text("لا توجد نصوص بحث محفوظة.")
        if ss.errors:
            st.markdown("**سجل الأخطاء (آخر 15):**")
            st.text("\n".join(ss.errors[-15:]))
    if ss.detail_requested and ss.main_answer:
        followup(ar)
    st.divider()
    if st.button("🔙 بدء بحث جديد"):
        reset()
        st.rerun()


if not ACCOUNT_ID or not API_TOKEN:
    st.warning("⚠️ لم يتم إعداد مفاتيح API.")
else:
    {1: stage1, 2: stage2, 3: stage3}[st.session_state.stage]()
