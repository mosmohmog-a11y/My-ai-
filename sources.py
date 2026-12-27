"""
sources.py - أدوات المصادر (الخطوة 3 أ): قراءة الصفحات، ذاكرة KV، الإحالات،
تصنيف المقاطع، كشف التكرار، فحص الاقتباسات، وبناء قائمة المصادر.
الدفعة الأولى: سياق حول كل جملة مختارة، تحقق أدق للاقتباسات، وسبب فشل القراءة.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import math
import re
import time
from collections import Counter
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import requests
import streamlit as st

try:
    import trafilatura
except ImportError:  # pragma: no cover
    trafilatura = None

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0 Mobile Safari/537.36"}

# ---------- المواقع الدينية بترتيب الأولوية الصارم ----------
RELIGIOUS_SITES = [
    {"key": "islamweb", "domain": "islamweb.net", "name": "إسلام ويب", "tier": "priority", "rank": 1,
     "cap": 4, "fatwa_re": r"/ar/fatwa/(\d+)"},
    {"key": "daralifta", "domain": "dar-alifta.org", "name": "دار الإفتاء المصرية", "tier": "priority",
     "rank": 2, "cap": 3, "fatwa_re": r"/ar/fatwa/details/(\d+)"},
    {"key": "azhar", "domain": "azhar.eg", "name": "الأزهر", "tier": "priority", "rank": 3, "cap": 3,
     "fatwa_re": r"(?i)/Services/FatawaBank/(\d+)"},
    {"key": "islamqa", "domain": "islamqa.info", "name": "الإسلام سؤال وجواب", "tier": "extra", "rank": 4,
     "cap": 2, "fatwa_re": None},
    {"key": "binbaz", "domain": "binbaz.org.sa", "name": "ابن باز", "tier": "extra", "rank": 5,
     "cap": 2, "fatwa_re": None},
    {"key": "alukah", "domain": "alukah.net", "name": "الألوكة", "tier": "extra", "rank": 6,
     "cap": 2, "fatwa_re": None},
    {"key": "kalemtayeb", "domain": "kalemtayeb.com", "name": "كلمة طيبة", "tier": "extra", "rank": 7,
     "cap": 2, "fatwa_re": None},
    {"key": "shamela", "domain": "shamela.ws", "name": "المكتبة الشاملة", "tier": "extra", "rank": 8,
     "cap": 3, "fatwa_re": None},
]
RELATED_MARKERS = ["مواد ذات صلة", "فتاوى ذات صلة", "اقرأ أيضا", "اقرأ أيضاً", "ذات صلة"]
REF_CAP = 3
REL_CAP = 3

# ---------- المصادر الطبية: التسمية من النطاق (الأخص أولاً) ----------
EVIDENCE_DOMAINS = [
    ("cochranelibrary.com", "مراجعة منهجية (Cochrane)"),
    ("pubmed.ncbi.nlm.nih.gov", "بحث منشور (PubMed)"),
    ("pmc.ncbi.nlm.nih.gov", "بحث منشور (PMC)"),
    ("statpearls.com", "مرجع تعليمي (StatPearls)"),
    ("ncbi.nlm.nih.gov", "مرجع أو بحث (NCBI)"),
    ("medlineplus.gov", "مرجع صحي حكومي"),
    ("who.int", "هيئة صحية دولية"),
    ("cdc.gov", "هيئة صحية حكومية"),
    ("nih.gov", "هيئة صحية حكومية"),
    ("nhs.uk", "هيئة صحية حكومية"),
    ("fda.gov", "جهة تنظيمية"),
    ("msdmanuals.com", "مرجع طبي"),
    ("drugs.com", "مرجع دوائي"),
    ("mayoclinic.org", "مقال تعريفي"),
    ("clevelandclinic.org", "مقال تعريفي"),
    ("webmd.com", "مقال تعريفي"),
]
ANIMAL_WORDS = ["piglet", "piglets", "swine", "porcine", "rat", "rats", "mouse", "mice", "murine",
                "rabbit", "cattle", "bovine", "poultry", "broiler", "veterinary", "animal model",
                "weaning pigs", "pig model"]


def domain_of(url: str) -> str:
    try:
        d = (urlparse(url).netloc or "").lower()
    except Exception:
        return ""
    return d[4:] if d.startswith("www.") else d


def religious_site(url: str) -> Optional[dict]:
    d = domain_of(url)
    for s in RELIGIOUS_SITES:
        if d == s["domain"] or d.endswith("." + s["domain"]):
            return s
    return None


def is_animal_study(text: str) -> bool:
    low = (text or "").lower()
    return any(re.search(r"\b" + re.escape(w) + r"\b", low) for w in ANIMAL_WORDS)


def evidence_label(url: str, title: str = "", snippet: str = "") -> str:
    low = f"{title} {snippet}".lower()
    if is_animal_study(low):
        return "دراسة حيوانية"
    if re.search(r"systematic review|meta-analysis|meta analysis", low):
        return "مراجعة منهجية (حسب العنوان)"
    if re.search(r"randomi[sz]ed", low):
        return "تجربة عشوائية (حسب العنوان)"
    if re.search(r"guideline", low):
        return "إرشاد (حسب العنوان)"
    d = domain_of(url)
    for dom, label in EVIDENCE_DOMAINS:
        if d == dom or d.endswith("." + dom):
            return label
    return ""


# ---------- ذاكرة KV (اختيارية؛ لا يتعطل شيء إن غابت) ----------
def _kv_state() -> dict:
    try:
        return st.session_state.setdefault(
            "_kv", {"reads": 0, "hits": 0, "writes": 0, "write_off": False, "error": ""})
    except Exception:
        return {"reads": 0, "hits": 0, "writes": 0, "write_off": True, "error": ""}


def _kv_cfg() -> Optional[tuple[str, str, str]]:
    try:
        s = st.secrets
        acc, tok = str(s.get("CLOUDFLARE_ACCOUNT_ID", "") or ""), str(s.get("CLOUDFLARE_API_TOKEN", "") or "")
        ns = str(s.get("CF_KV_NAMESPACE_ID", "") or "")
    except Exception:
        return None
    return (acc, tok, ns) if (acc and tok and ns) else None


def kv_enabled() -> bool:
    return _kv_cfg() is not None


def kv_status() -> str:
    if not kv_enabled():
        return "الذاكرة KV غير مفعّلة"
    s = _kv_state()
    extra = f" | خطأ: {s['error']}" if s["error"] else ""
    return f"KV: قراءات {s['reads']} (إصابات {s['hits']}) كتابات {s['writes']}{extra}"


def _kv_url(key: str) -> Optional[str]:
    cfg = _kv_cfg()
    if not cfg:
        return None
    acc, _, ns = cfg
    return f"https://api.cloudflare.com/client/v4/accounts/{acc}/storage/kv/namespaces/{ns}/values/{key}"


def kv_key(url: str) -> str:
    return "p:" + hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:40]


def kv_get(key: str) -> Optional[str]:
    cfg, url = _kv_cfg(), _kv_url(key)
    if not cfg or not url:
        return None
    s = _kv_state()
    s["reads"] += 1
    try:
        r = requests.get(url, headers={"Authorization": f"Bearer {cfg[1]}"}, timeout=8)
        if r.status_code == 200:
            s["hits"] += 1
            return r.text
        if r.status_code not in (404,):
            s["error"] = f"قراءة {r.status_code}"
    except Exception as e:  # noqa: BLE001
        s["error"] = f"قراءة: {type(e).__name__}"
    return None


def kv_set(key: str, value: str, ttl: int) -> bool:
    cfg, url = _kv_cfg(), _kv_url(key)
    s = _kv_state()
    if not cfg or not url or s["write_off"]:
        return False
    try:
        r = requests.put(url, params={"expiration_ttl": max(60, int(ttl))},
                         headers={"Authorization": f"Bearer {cfg[1]}", "Content-Type": "text/plain"},
                         data=value.encode("utf-8"), timeout=10)
        if r.status_code in (200, 201):
            s["writes"] += 1
            return True
        s["error"] = f"كتابة {r.status_code}"
        if r.status_code in (429, 403, 401):
            s["write_off"] = True  # لا نكرر المحاولة في هذه الجلسة
    except Exception as e:  # noqa: BLE001
        s["error"] = f"كتابة: {type(e).__name__}"
    return False


# ---------- الإحالات ----------
def _strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


_A_RE = re.compile(r"<a\b([^>]*?)href\s*=\s*[\"']([^\"']+)[\"']([^>]*)>(.*?)</a>", re.I | re.S)
_TITLE_ATTR = re.compile(r"title\s*=\s*[\"']([^\"']*)[\"']", re.I)
_MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")


def _fatwa_id(url: str, fatwa_re: str) -> Optional[str]:
    m = re.search(fatwa_re, urlparse(url).path)
    return m.group(1) if m else None


def _label(text: str, title_attr: str, fid: str) -> str:
    t = (title_attr or "").strip()
    if len(t) >= 8:
        return t
    text = (text or "").strip()
    if text and not text.isdigit() and len(text) >= 4:
        return text
    return f"فتوى رقم {fid}"


def extract_links(page_html: str, base_url: str, site: Optional[dict]) -> dict[str, Any]:
    """
    referred: روابط فتاوى داخل متن الفتوى. related: قسم «ذات صلة».
    الطريقة تقديرية (لم تُختبر على HTML خام): مؤشر القسم + trafilatura للمتن.
    """
    out: dict[str, Any] = {"referred": [], "related": [], "method": "none"}
    if not site or not site.get("fatwa_re") or not page_html:
        return out
    fre = site["fatwa_re"]
    own_id = _fatwa_id(base_url, fre)
    anchors = []
    for m in _A_RE.finditer(page_html):
        href = urljoin(base_url, _html.unescape(m.group(2)).strip())
        if domain_of(href) != domain_of(base_url):
            continue
        fid = _fatwa_id(href, fre)
        if not fid or fid == own_id:
            continue
        tm = _TITLE_ATTR.search(m.group(1) + " " + m.group(3))
        anchors.append({"pos": m.start(), "id": fid, "url": href.split("#")[0],
                        "label": _label(_strip_tags(m.group(4)), tm.group(1) if tm else "", fid)})
    if not anchors:
        return out
    # بداية قسم «ذات صلة»: أول مؤشر يتبعه رابط فتوى خلال 8000 حرف
    rel_start = None
    cands = sorted(p for mk in RELATED_MARKERS for p in
                   [m.start() for m in re.finditer(re.escape(mk), page_html)])
    for p in cands:
        if any(p < a["pos"] <= p + 8000 for a in anchors):
            rel_start = p
            break
    seen: set[str] = set()
    related, rest = [], []
    for a in anchors:
        (related if (rel_start is not None and a["pos"] >= rel_start) else rest).append(a)
    for a in related:
        if a["id"] not in seen and len(out["related"]) < REL_CAP:
            seen.add(a["id"])
            out["related"].append({"url": a["url"], "label": a["label"]})
    rel_ids = {a["id"] for a in related}
    body_ids: Optional[set[str]] = None
    if trafilatura is not None:
        try:
            ext = trafilatura.extract(page_html, include_links=True, include_comments=False) or ""
            body_ids = set()
            for lm in _MD_LINK.finditer(ext):
                fid = _fatwa_id(urljoin(base_url, lm.group(2)), fre)
                if fid:
                    body_ids.add(fid)
            out["method"] = "trafilatura"
        except Exception:  # noqa: BLE001
            body_ids = None
    if body_ids is None:
        out["method"] = "positional"
    for a in rest:
        if a["id"] in seen or a["id"] in rel_ids:
            continue
        if body_ids is not None and a["id"] not in body_ids:
            continue
        if len(out["referred"]) < REF_CAP:
            seen.add(a["id"])
            out["referred"].append({"url": a["url"], "label": a["label"]})
    return out


# ---------- قراءة الصفحات ----------
def fail_reason(status: str) -> str:
    """سبب مختصر مفهوم لفشل قراءة صفحة."""
    if re.search(r"HTTP (401|403)\b", status):
        return "الموقع حجب القراءة"
    if "HTTP 404" in status:
        return "الصفحة غير موجودة"
    if "429" in status:
        return "تجاوز معدل الطلبات"
    if "Timeout" in status:
        return "انتهت المهلة"
    if re.search(r"HTTP 5\d\d", status):
        return "خطأ في خادم الموقع"
    if "ConnectionError" in status:
        return "تعذر الاتصال"
    return "لم يُستخرج نص"


def _decode(r: requests.Response) -> str:
    enc = (r.encoding or "").lower()
    r.encoding = "utf-8" if enc in ("", "iso-8859-1") else r.encoding
    return r.text


def fetch_doc(url: str, max_chars: int = 6000, want_links: bool = False,
              ttl: int = 7 * 86400) -> dict[str, Any]:
    """يُرجع: url,title,text,referred,related,status,cached,method."""
    doc: dict[str, Any] = {"url": url, "title": "", "text": "", "referred": [], "related": [],
                           "status": "", "cached": False, "method": ""}
    key = kv_key(url)
    raw = kv_get(key)
    if raw:
        try:
            c = json.loads(raw)
            if c.get("t") and (not want_links or "l" in c):
                doc.update(title=c.get("title", ""), text=c["t"][:max_chars], cached=True, status="KV",
                           referred=(c.get("l") or {}).get("referred", []),
                           related=(c.get("l") or {}).get("related", []))
                return doc
        except Exception:  # noqa: BLE001
            pass
    status: list[str] = []
    page_html, text = "", ""
    try:
        r = requests.get(url, headers=UA, timeout=20)
        if r.status_code == 200:
            page_html = _decode(r)
            m = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.I | re.S)
            doc["title"] = _strip_tags(m.group(1)) if m else ""
            if trafilatura is not None:
                text = (trafilatura.extract(page_html, include_comments=False, include_tables=False) or "").strip()
                status.append("trafilatura: OK" if len(text) >= 300 else "trafilatura: short")
            else:
                status.append("trafilatura: غير مثبتة")
        else:
            status.append(f"HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001
        status.append(f"طلب: {type(e).__name__}")
    if len(text) < 300:
        try:
            jr = requests.get("https://r.jina.ai/" + url, timeout=25)
            if jr.status_code == 200 and len(jr.text.strip()) > len(text):
                text = jr.text.strip()
                status.append("jina: OK")
            else:
                status.append(f"jina: {jr.status_code}")
        except Exception as e:  # noqa: BLE001
            status.append(f"jina: {type(e).__name__}")
    text = re.sub(r"\s+", " ", text).strip()
    links = extract_links(page_html, url, religious_site(url)) if (want_links and page_html) else None
    if links:
        doc.update(referred=links["referred"], related=links["related"], method=links["method"])
    doc.update(text=text[:max_chars] if len(text) >= 50 else "", status=" | ".join(status))
    if not doc["text"]:
        doc["status"] = fail_reason(doc["status"])
    if len(text) >= 300:
        payload = {"t": text[:12000], "title": doc["title"], "ts": int(time.time())}
        if links is not None:
            payload["l"] = {"referred": links["referred"], "related": links["related"]}
        kv_set(key, json.dumps(payload, ensure_ascii=False), ttl)
    return doc


# ---------- تصنيف المقاطع (BM25) ----------
def norm_ar(s: str) -> str:
    s = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", s or "")
    s = re.sub("[أإآ]", "ا", s).replace("ى", "ي").replace("ة", "ه")
    return s.lower()


def tokens(s: str) -> list[str]:
    return re.findall(r"\w+", norm_ar(s), flags=re.UNICODE)


def best_passage(text: str, terms: list[str], max_chars: int = 1200) -> str:
    """أفضل جمل النص صلةً بالكلمات المفتاحية (BM25 مبسّط)، بترتيبها الأصلي."""
    sents = [x.strip() for x in re.split(r"(?<=[.!?؟۔])\s+|\n+", text or "") if len(x.strip()) >= 20]
    if not sents:
        return (text or "")[:max_chars]
    q = {t for term in terms for t in tokens(term) if len(t) > 1}
    if not q:
        return " ".join(sents)[:max_chars]
    docs = [tokens(x) for x in sents]
    n, avg = len(docs), (sum(len(d) for d in docs) / len(docs)) or 1
    df = Counter(t for d in docs for t in set(d) if t in q)
    scored = []
    for i, d in enumerate(docs):
        tf, s = Counter(d), 0.0
        for t in q:
            if tf[t]:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * 2.5 / (tf[t] + 1.5 * (0.25 + 0.75 * len(d) / avg))
        scored.append((s, i))
    # كل جملة مختارة تأتي مع ما قبلها وما بعدها حتى لا يسقط شرط أو سياق
    chosen: set[int] = set()
    total = 0
    for s, i in sorted(scored, reverse=True):
        if s <= 0 and chosen:
            break
        for j in (i, i + 1, i - 1):
            if 0 <= j < len(sents) and j not in chosen and (not chosen or total + len(sents[j]) <= max_chars):
                chosen.add(j)
                total += len(sents[j])
    out, prev = "", None
    for i in sorted(chosen):
        # «…» تفصل المقاطع غير المتجاورة
        out += ("" if prev is None else (" " if i == prev + 1 else " … ")) + sents[i]
        prev = i
    return out[:max_chars]


# ---------- المجموعات وكشف التكرار ----------
def _shingles(text: str, k: int = 5) -> set:
    w = tokens(text)[:400]
    return {" ".join(w[i:i + k]) for i in range(max(0, len(w) - k + 1))}


def assign_groups(sources: list[dict], religious: bool = False, threshold: float = 0.6) -> None:
    """يضيف حقل group: نفس الموقع (ديني) أو نص متشابه (عام). المتشابه يُعدّ مصدراً واحداً."""
    parent = list(range(len(sources)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    sets = [_shingles((s.get("text") or s.get("snippet") or "")) for s in sources]
    for i in range(len(sources)):
        for j in range(i + 1, len(sources)):
            same = False
            if religious and sources[i].get("site_key") and sources[i].get("site_key") == sources[j].get("site_key"):
                same = True
            elif sets[i] and sets[j]:
                inter = len(sets[i] & sets[j])
                same = inter / max(1, min(len(sets[i]), len(sets[j]))) >= threshold
            if same:
                parent[find(j)] = find(i)
    ids: dict[int, int] = {}
    for i, s in enumerate(sources):
        s["group"] = ids.setdefault(find(i), len(ids) + 1)


# ---------- الاقتباسات والإحالات في الإجابة ----------
def cited_numbers(answer: str) -> list[int]:
    nums: set[int] = set()
    for m in re.finditer(r"\[(\d+(?:\s*[,،]\s*\d+)*)\]", answer or ""):
        nums.update(int(x) for x in re.findall(r"\d+", m.group(1)))
    return sorted(nums)


def split_quotes(answer: str) -> tuple[str, str]:
    """يفصل قسم الاقتباسات عن الإجابة. يُرجع (الإجابة، نص الاقتباسات)."""
    m = re.search(r"\n#{1,3}\s*(الاقتباسات المؤيدة|Supporting quotes)\s*\n", answer or "")
    if not m:
        return answer or "", ""
    return answer[:m.start()].rstrip(), answer[m.end():].strip()


def squash(s: str) -> str:
    """توحيد الحروف ثم إسقاط علامات الترقيم وتوحيد المسافات. الكلمات نفسها لا تتغير."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", norm_ar(s or ""))).strip()


def verify_quotes(quotes_text: str, sources: list[dict]) -> list[dict]:
    """لكل سطر [n] «اقتباس»: هل النص موجود حرفياً في نص المصدر؟
    (بعد توحيد الحروف وإسقاط الترقيم والمسافات فقط)."""
    by_n = {s["n"]: squash((s.get("text") or "") + " " + (s.get("snippet") or ""))
            for s in sources}
    out = []
    for line in (quotes_text or "").splitlines():
        m = re.match(r"\s*(?:[-*•]|\d+[.)])?\s*\[(\d+)\]\s*:?\s*[«\"“](.+)[»\"”]\s*[.،]?\s*$", line.strip())
        if not m:
            continue
        n, q = int(m.group(1)), re.sub(r"\s+", " ", m.group(2)).strip()
        q_core = squash(q)
        ok = bool(q_core) and n in by_n and q_core in by_n[n]
        out.append({"n": n, "quote": q, "ok": ok, "known": n in by_n})
    return out


_EXTRACT_KEYS = {"السؤال": "question", "الحكم": "ruling", "الشرط": "condition"}


def parse_extract(text: str) -> dict:
    """يقرأ أسطر «السؤال/الحكم/الشرط» من رد أداة الاستخراج."""
    out = {"question": "", "ruling": "", "condition": ""}
    for line in (text or "").splitlines():
        m = re.match(r"\s*[-*#•]*\s*(السؤال|الحكم|الشرط)\s*[:：]\s*(.*)$", line)
        if m:
            out[_EXTRACT_KEYS[m.group(1)]] = m.group(2).strip().strip("«»\"“” ")
    for k in ("ruling", "condition"):
        if re.sub(r"[\s.]", "", out[k]) in ("", "لايوجد"):
            out[k] = ""
    return out


def in_text(piece: str, text: str) -> bool:
    """هل القطعة موجودة حرفياً في النص (بعد توحيد الحروف وإسقاط الترقيم والمسافات)؟"""
    p = squash(piece)
    return bool(p) and p in squash(text)


_INLINE = re.compile(r"«([^»\n]+)»")
_STOCK = ("لم يرد في المصادر المرفقة", "لم أجد الرقم في المصادر", "لم يرد في المصادر المتاحة")


def check_inline_quotes(body: str, sources: list[dict], min_words: int = 3) -> list[dict]:
    """للوضع الحر: ما كتبه النموذج بين « » (ثلاث كلمات فأكثر): هل هو حرفي في نص أي مصدر مقروء؟"""
    pool = squash(" ".join((x.get("text") or "") + " " + (x.get("snippet") or "")
                           for x in sources if x.get("in_context", True)))
    out = []
    for m in _INLINE.finditer(body or ""):
        q = re.sub(r"\s+", " ", m.group(1)).strip()
        if len(q.split()) < min_words or q.strip(" .") in _STOCK:
            continue
        c = squash(q)
        out.append({"quote": q, "ok": bool(c) and c in pool})
    return out


def unverified_points(body: str, checks: list[dict]) -> list[str]:
    """نقاط في الإجابة لا يوجد لأي من مصادرها اقتباس مطابق حرفياً."""
    ok = {c["n"] for c in checks if c["ok"]}
    out = []
    for line in (body or "").splitlines():
        nums = cited_numbers(line)
        if nums and not ok.intersection(nums):
            out.append(line.strip(" -*"))
    return out


# ---------- قائمة المصادر ----------
def _esc(t: str) -> str:
    return (t or "").replace("[", "(").replace("]", ")").replace("\n", " ").strip()


def source_tags(s: dict, cited: set, ar: bool = True) -> list[str]:
    tags = []
    if s.get("site"):
        tags.append(s["site"])
    if s.get("tier") == "priority":
        tags.append("من مصادرك الأساسية" if ar else "primary source")
    elif s.get("tier") == "extra":
        tags.append("مصدر إضافي" if ar else "additional source")
    if s.get("kind") == "book":
        tags.append("كتاب" if ar else "book")
    rel = s.get("relation")
    if rel == "referred":
        tags.append("مُحال إليها في الفتوى" if ar else "referred to in the fatwa")
    elif rel == "related":
        tags.append("ذات صلة بحسب الموقع" if ar else "related (per site)")
    if s.get("evidence"):
        tags.append(s["evidence"])
    if s.get("tier") in ("priority", "extra") and s.get("match") in ("strong", "partial"):
        tags.append(("مطابقة قوية" if s["match"] == "strong" else "مطابقة جزئية") if ar
                    else ("strong match" if s["match"] == "strong" else "partial match"))
    if s.get("note"):
        tags.append(s["note"])
    if cited is None:  # لم تُكتب إجابة، فلا معنى لوسم الاقتباس
        return tags
    if s.get("n") in cited:
        tags.append("✓ اقتُبس منه" if ar else "✓ cited")
    elif s.get("in_context", True):
        tags.append("لم يُقتبس منه" if ar else "not cited")
    return tags


def sources_markdown(sources: list[dict], cited: set, ar: bool = True) -> str:
    """القائمة الأساسية: عنوان الصفحة رابطاً مباشراً + الوسوم. للصفحات المقروءة ثم «للاطلاع»."""
    read = [s for s in sources if s.get("in_context", True)]
    peek = [s for s in sources if not s.get("in_context", True)]
    lines = []
    for s in read:
        lines.append(f"{s['n']}. [{_esc(s.get('title') or s['url'])}]({s['url']}) — "
                     + " · ".join(source_tags(s, cited, ar)))
    if peek:
        lines.append("")
        lines.append("**" + ("للاطلاع (لم تدخل في الإجابة):" if ar else "To look at (not in the answer):") + "**")
        for s in peek:
            lines.append(f"- [{_esc(s.get('title') or s['url'])}]({s['url']}) — "
                         + " · ".join(source_tags(s, cited, ar)))
    return "\n".join(lines)


def details_markdown(s: dict, quote_checks: Optional[list[dict]] = None, ar: bool = True) -> str:
    parts = [f"**{s['n']}. {_esc(s.get('title') or s['url'])}**"]
    parts.append(f"{'النوع' if ar else 'Type'}: {s.get('kind', 'page')} · {'المجموعة' if ar else 'group'}: {s.get('group', '-')}")
    if s.get("date"):
        parts.append(f"{'التاريخ' if ar else 'Date'}: {s['date']}")
    exc = (s.get("snippet") or s.get("text") or "")[:400]
    if exc:
        parts.append(f"{'مقتطف' if ar else 'Excerpt'}: {exc}")
    for q in (quote_checks or []):
        if q["n"] == s["n"]:
            mark = "✓" if q["ok"] else "⚠️"
            note = "" if q["ok"] else (" (الاقتباس غير موجود حرفياً في المصدر)" if ar else " (not found verbatim)")
            parts.append(f"{mark} «{q['quote']}»{note}")
    return "\n\n".join(parts)