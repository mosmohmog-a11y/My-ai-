"""
search.py - البحث وبناء قائمة المصادر (الخطوة 3 ب).
الديني: ترتيب صارم (إسلام ويب، دار الإفتاء، الأزهر، ثم الإضافي، ثم الشاملة).
الطبي والعام والأخبار: دمج RRF ثم قراءة أعمق لأفضل المصادر.
يعتمد على sources.py و llm.py.
الدفعة الأولى: بحث ديني على دفعتين، الأقرب عنواناً أولاً، سبب فشل القراءة، وزمن المراحل.
"""
from __future__ import annotations

import copy
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

import streamlit as st

import sources as S
from llm import log_error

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

NEWS_SITES = ["aljazeera.net", "bbc.com/arabic", "alarabiya.net", "reuters.com", "aawsat.com",
              "al-monitor.com", "ahram.org.eg", "skynewsarabia.com", "middleeasteye.net"]
TRUSTED = {
    "medical": [d for d, _ in S.EVIDENCE_DOMAINS],
    "science": ["arxiv.org", "nature.com", "science.org", "sciencedirect.com",
                "ncbi.nlm.nih.gov", "jstor.org"],
    "news": NEWS_SITES,
    "general": ["wikipedia.org", "britannica.com", "plato.stanford.edu"],
}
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
CONTEXT_BUDGET = 16000
_REL_ORDER = {"search": 0, "referred": 1, "related": 2}
PAGES_PER_SITE = 4      # أقصى صفحات مقروءة من كل موقع ديني
ENOUGH_PRIORITY = 3     # صفحات أساسية مقروءة وقريبة العنوان تغني عن المواقع الإضافية
_AR = re.compile(r"[\u0621-\u064A]")
_STOP = {"ما", "هو", "هي", "من", "في", "علي", "عن", "الي", "هل", "او", "ان", "لا", "مع",
         "حكم", "شرعي", "فتوي", "يجوز", "كيف", "اذا", "ماذا", "the", "of", "is", "what"}


def _norm(t: str) -> str:
    t = re.sub(r"[\u064B-\u0652\u0640]", "", (t or "").lower())
    return t.translate(str.maketrans("أإآىة", "اااية"))


_PREF3 = ("بال", "وال", "فال", "كال")


def _stem(w: str) -> str:
    """قص محافظ: «ال» وما يتصل بها (لل، بال، وال...) ثم ضمير الهاء في الآخر فقط."""
    if w.startswith("لل") and len(w) > 5:
        w = w[2:]
    elif w.startswith(_PREF3) and len(w) > 6:
        w = w[3:]
    elif w.startswith("ال") and len(w) > 4:
        w = w[2:]
    if w.endswith(("ها", "هم", "هن")) and len(w) > 5:
        w = w[:-2]
    elif w.endswith("ه") and len(w) >= 4:
        w = w[:-1]
    return w


def _words(t: str) -> set:
    out = set()
    for w in re.findall(r"\w+", _norm(t)):
        if w in _STOP:
            continue
        w = _stem(w)
        if len(w) > 1 and w not in _STOP:
            out.add(w)
    return out


def match_frac(title: str, question: str) -> float:
    """نسبة كلمات السؤال الموجودة في العنوان (الكلمات بلا ترتيب)."""
    qw = _words(question)
    return len(_words(title) & qw) / len(qw) if qw else 0.0


def match_level(frac: float, nq: int) -> str:
    """قوية: كل كلمات السؤال (أو 85% منها في الأسئلة الطويلة). جزئية: ثلثها فأكثر."""
    if frac >= 1.0 or (nq >= 6 and frac >= 0.85):
        return "strong"
    return "partial" if frac >= 0.34 else "none"


def classify(title: str, text: Optional[str], question: str) -> tuple[str, float]:
    """(المستوى، الدرجة). النص إن وُجد يتحقق من العنوان: لا ترقية، فقط تخفيض من قوية إلى جزئية."""
    qw = _words(question)
    if not qw:
        return "partial", 0.5
    tf = len(_words(title) & qw) / len(qw)
    level = match_level(tf, len(qw))
    if text is None:
        return level, round(tf, 3)
    xf = len(_words(text) & qw) / len(qw)
    if level == "strong" and xf < 0.8:
        level = "partial"
    return level, round(tf * 0.7 + xf * 0.3, 3)


def own_keywords(keywords: list[str], question: str) -> list[str]:
    """يُبقي الكلمات المفتاحية التي كل ألفاظها وردت في نص المستخدم نفسه.
    يُسقط ما أضافه النموذج من عنده (مرادفات أو مواضيع قريبة)."""
    have = _words(question)
    return [k for k in (keywords or []) if _words(k) <= have]


def main_question(q: str) -> str:
    """نص السؤال دون لاحقة التوضيح (| توضيح: ...) حتى لا تُفسد البحث."""
    return (q or "").split("|")[0].strip() or (q or "").strip()


def detect_category(intent: str, query: str) -> str:
    text = f"{intent} {query}".lower()
    for cat in ("religious", "news", "medical", "science"):
        if any(k in text for k in KEYWORDS[cat]):
            return cat
    return "general"


def extract_url(text: str) -> Optional[str]:
    m = re.findall(r'https?://[^\s<>"\')\]]+', text or "")
    if m:
        return m[0]
    m = re.findall(r'(?:^|\s)(www\.[^\s<>"\')\]]+)', text or "")
    return "https://" + m[0] if m else None


# ---------- أدوات التوازي (مع سياق Streamlit للخيوط) ----------
def _pool(fn: Callable, items: list, workers: int = 6) -> list:
    if not items:
        return []
    ctx, add = None, None
    try:
        from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx
        ctx, add = get_script_run_ctx(), add_script_run_ctx
    except Exception:  # noqa: BLE001
        pass

    def init() -> None:
        if ctx is not None and add is not None:
            add(threading.current_thread(), ctx)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items))), initializer=init) as ex:
        return list(ex.map(fn, items))


# ---------- محركات البحث ----------
def _field(o: Any, *names: str) -> Any:
    for n in names:
        v = o.get(n) if isinstance(o, dict) else getattr(o, n, None)
        if v is not None:
            return v
    return ""


def dedupe(results: list[dict]) -> list[dict]:
    seen, out = set(), []
    for r in results:
        url = str(r.get("url", "")).strip()
        key = url.split("#")[0].rstrip("/")
        if url and key not in seen:
            seen.add(key)
            out.append(r)
    return out


def scoutlet(query: str, categories=None, time_range=None, language=None) -> list[dict]:
    if search_sync is None or st.session_state.get("scoutlet_mode") == "offline":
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
        return [r for r in out if r["url"]]
    except Exception as e:  # noqa: BLE001
        log_error(f"scoutlet: {e}")
        fails = st.session_state.get("scoutlet_failures", 0) + 1
        st.session_state["scoutlet_failures"] = fails
        if fails >= 2:
            st.session_state["scoutlet_mode"] = "offline"
        return []


def ddgs(query: str, n: int = 8, ar: bool = False, cat: str = "general") -> list[dict]:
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
    except Exception as e:  # noqa: BLE001
        log_error(f"ddgs: {e}")
        return []


def _text(r: dict) -> str:
    return (str(r.get("title", "")) + " " + str(r.get("content", ""))).lower()


def score(r: dict, keywords: list[str], cat: str) -> int:
    s = sum(1 for k in keywords if k and k.lower() in _text(r))
    url = str(r.get("url", ""))
    if any(d in url for d in TRUSTED.get(cat, []) + TRUSTED["general"]):
        s += 3
    if cat == "medical" and S.is_animal_study(_text(r)):
        s -= 4
    return s


def query_variants(query: str, keywords: list[str]) -> list[str]:
    out = [query]
    kw = " ".join([k for k in (keywords or []) if k][:3])
    if kw and kw.lower() not in query.lower():
        out.append(f"{query} {kw}".strip())
    if not any(t in query.lower() for t in ["review", "guideline", "clinical", "systematic"]):
        out.append(f"{query} review OR guideline OR systematic review")
    return list(dict.fromkeys(v for v in out if v.strip()))[:3]


def rrf_merge(lists: list[list[dict]], keywords: list[str], cat: str, k: int = 60) -> list[dict]:
    rrf, kws, rmap = {}, {}, {}
    for results in lists:
        ranked = sorted(results, key=lambda r: score(r, keywords, cat), reverse=True)
        for rank, r in enumerate(ranked, 1):
            url = str(r.get("url", "")).strip()
            if not url:
                continue
            n = url.split("#")[0].rstrip("/")
            rrf[n] = rrf.get(n, 0) + 1 / (k + rank)
            if n not in rmap:
                rmap[n], kws[n] = r, score(r, keywords, cat)
    order = sorted(rrf, key=lambda n: rrf[n] + kws[n] * 0.01, reverse=True)
    return [rmap[n] for n in order]


# ---------- بناء مصدر ----------
def _mk(r: dict, **extra: Any) -> dict[str, Any]:
    s = {"n": None, "url": str(r.get("url", "")).strip(), "title": str(r.get("title", "")).strip(),
         "snippet": str(r.get("content", "")).strip(), "text": "", "site": "", "site_key": "",
         "tier": "", "rank": 99, "kind": "page", "relation": "search", "parent": "",
         "evidence": "", "animal": False, "group": 0, "in_context": True, "read": False, "fail": "",
         "match": "", "mscore": 0.0, "note": ""}
    s.update(extra)
    return s


def _score_title(s: dict, question: str) -> dict:
    s["match"], s["mscore"] = classify(s["title"], None, question)
    return s


def _terms(query: str, keywords: list[str]) -> list[str]:
    return [t for t in [query] + list(keywords or []) if t]


# ---------- الفرع الديني ----------
def _open_religious(q: str, ar: bool) -> list[dict]:
    """بحث مفتوح بلا site: يلتقط الأقرب لمحتوى السؤال؛ نبقي صفحات المواقع الدينية المعروفة فقط."""
    return [r for r in ddgs(q, 10, ar, "religious")
            if S.religious_site(r.get("url", "")) and "/audio/" not in r.get("url", "")]


def _religious_search(q: str, ar: bool, notices: list[str], tier: str,
                      open_res: Optional[list[dict]] = None) -> list[dict]:
    group = [s for s in S.RELIGIOUS_SITES if s["tier"] == tier]
    if tier == "priority":
        jobs = [(f"site:{s['domain']} {q}", s["cap"] + 2) for s in group]
    else:
        others = [s for s in group if s["key"] != "shamela"]
        jobs = [(f"({q}) (" + " OR ".join(f"site:{s['domain']}" for s in others) + ")", 10),
                (f"site:shamela.ws {q}", 6)]
    lists = _pool(lambda j: ddgs(j[0], j[1], ar, "religious"), jobs, 5) + [open_res or []]
    found: dict[str, list[dict]] = {}
    for lst in lists:
        for r in lst:
            site = S.religious_site(r.get("url", ""))
            if site:
                found.setdefault(site["key"], []).append(r)
    out: list[dict] = []
    for site in S.RELIGIOUS_SITES:  # الترتيب الصارم
        if site["tier"] != tier:
            continue
        ranked = sorted(dedupe(found.get(site["key"], [])),
                        key=lambda r: match_frac(r.get("title", ""), q), reverse=True)
        items = ranked[:site["cap"]]
        if not items and site["tier"] == "priority":
            notices.append(f"لم يُرجع {site['name']} أي نتيجة لهذا السؤال.")
        for r in items:
            kind = "book" if (site["key"] == "shamela" and "/book/" in r["url"]) else "fatwa"
            out.append(_score_title(_mk(r, site=site["name"], site_key=site["key"], tier=site["tier"],
                                        rank=site["rank"], kind=kind), q))
    return out


def _read_religious(srcs: list[dict], terms: list[str], question: str, detailed: bool,
                    expand: bool, wide: bool, debug: list[str]) -> list[dict]:
    limit = 16 if detailed else 12
    parents = []
    if expand:
        parents = [s for s in srcs if s["tier"] == "priority"
                   and S.religious_site(s["url"]).get("fatwa_re")][:2]
    parent_urls = {p["url"] for p in parents}
    # الأقرب عنواناً أولاً، مع حد لكل موقع
    count: dict[str, int] = {}
    to_read: list[dict] = []
    for s in sorted(srcs, key=lambda x: (-x["mscore"], x["rank"])):
        if len(to_read) < limit and count.get(s["site_key"], 0) < PAGES_PER_SITE:
            count[s["site_key"]] = count.get(s["site_key"], 0) + 1
            to_read.append(s)
        else:
            s["in_context"], s["fail"] = False, "لم تُقرأ (تجاوزت عدد الصفحات)"
    docs = _pool(lambda s: S.fetch_doc(s["url"], 5000, want_links=(s["url"] in parent_urls)), to_read, 6)
    for s, d in zip(to_read, docs):
        debug.append(f"{s['site']}: {d['status']}" + (f" | روابط: {d['method']}" if d.get("method") else ""))
        s["title"] = s["title"] or d["title"]
        if len(d["text"]) >= 50:
            s["text"], s["read"] = S.best_passage(d["text"], terms, 2000), True
            s["match"], s["mscore"] = classify(s["title"], s["text"], question)
        else:
            s["in_context"], s["fail"] = False, str(d["status"])
    have = {s["url"] for s in srcs}
    # الإحالات تُقرأ فقط عند طلب توسيع البحث أو إن لم تكف الفتاوى الأصلية
    enough = sum(1 for s in srcs if s["read"] and s["match"] in ("strong", "partial"))
    read_refs = wide or enough < ENOUGH_PRIORITY
    extra: list[dict] = []
    ref_jobs = []
    for p, d in zip(to_read, docs):
        if p["url"] not in parent_urls:
            continue
        for lk in d.get("referred", [])[:S.REF_CAP]:
            if lk["url"] not in have:
                have.add(lk["url"])
                if read_refs:
                    ref_jobs.append((p, lk))
                else:
                    extra.append(_score_title(
                        _mk({"url": lk["url"], "title": lk["label"]}, site=p["site"],
                            site_key=p["site_key"], tier=p["tier"], rank=p["rank"],
                            kind="fatwa", relation="referred", parent=p["url"], in_context=False),
                        question))
        for lk in d.get("related", [])[:S.REL_CAP]:
            if lk["url"] not in have:
                have.add(lk["url"])
                extra.append(_score_title(
                    _mk({"url": lk["url"], "title": lk["label"]}, site=p["site"],
                        site_key=p["site_key"], tier=p["tier"], rank=p["rank"], kind="fatwa",
                        relation="related", parent=p["url"], in_context=False), question))
    rdocs = _pool(lambda j: S.fetch_doc(j[1]["url"], 4000), ref_jobs, 4)
    for (p, lk), d in zip(ref_jobs, rdocs):
        s = _mk({"url": lk["url"], "title": lk["label"] or d["title"]}, site=p["site"],
                site_key=p["site_key"], tier=p["tier"], rank=p["rank"], kind="fatwa",
                relation="referred", parent=p["url"])
        if len(d["text"]) >= 50:
            s["text"], s["read"] = S.best_passage(d["text"], terms, 1500), True
            s["title"] = d["title"] or s["title"]
            s["match"], s["mscore"] = classify(s["title"], s["text"], question)
        else:
            s["in_context"], s["fail"] = False, str(d["status"])
        extra.append(s)
    return srcs + extra


def _swap_in(allsrc: list[dict], extra_found: list[dict], terms: list[str], question: str,
             notices: list[str], debug: list[str]) -> None:
    """يستبدل حتى صفحتين من أضعف صفحات المواقع الأساسية بأقوى مرشحين من الإضافية (إن كانا أقرب فعلاً).
    لا حذف صامت: المستبدَلة تبقى في «للاطلاع» بوسم واضح."""
    cands = sorted([s for s in extra_found if s["match"] in ("strong", "partial")],
                   key=lambda s: (-s["mscore"], s["rank"]))[:2]
    if not cands:
        return
    docs = _pool(lambda s: S.fetch_doc(s["url"], 5000), cands, 2)
    read: list[dict] = []
    for s, d in zip(cands, docs):
        debug.append(f"{s['site']} (مرشح للاستبدال): {d['status']}")
        s["title"] = s["title"] or d["title"]
        if len(d["text"]) >= 50:
            s["text"], s["read"] = S.best_passage(d["text"], terms, 2000), True
            s["match"], s["mscore"] = classify(s["title"], s["text"], question)
            read.append(s)
        else:
            s["in_context"], s["fail"] = False, str(d["status"])
            allsrc.append(s)
    weak = sorted([s for s in allsrc if s["tier"] == "priority" and s["read"] and s["in_context"]],
                  key=lambda s: (s["mscore"], -s["rank"]))
    replaced = 0
    for c in sorted(read, key=lambda s: -s["mscore"]):
        if weak and c["mscore"] > weak[0]["mscore"]:
            w = weak.pop(0)
            w["in_context"], w["note"] = False, "استُبدلت بمصدر أقرب لسؤالك"
            replaced += 1
        else:
            c["in_context"], c["note"] = False, "قُرئت ولم تكن أقرب من مصادر المواقع الأساسية"
        allsrc.append(c)
    if replaced:
        notices.append(f"استُبدل {replaced} من أضعف مصادر المواقع الأساسية بمصادر أقرب لسؤالك "
                       "من المواقع الإضافية.")


def _religious_branch(question: str, terms: list[str], ar: bool, detailed: bool, expand: bool,
                      wide: bool, notices: list[str], debug: list[str],
                      timings: dict) -> list[dict]:
    """الأساسية بالترتيب أولاً. الإضافية تُبحث عناوينها دائماً:
    إن لم توجد مطابقة قوية في الأساسية (أو طُلب التوسيع) تُقرأ كاملة، وإلا تُستبدل بها أضعف صفحتين."""
    t = time.time()
    open_res = _open_religious(question, ar)
    debug.append(f"البحث المفتوح: {len(open_res)} صفحة من مواقع دينية معروفة")
    prio_found = _religious_search(question, ar, notices, "priority", open_res)
    extra_found = _religious_search(question, ar, notices, "extra", open_res)
    timings["search"] = round(time.time() - t, 1)
    t = time.time()
    allsrc: list[dict] = []
    if prio_found:
        allsrc = _read_religious(prio_found, terms, question, detailed, expand, wide, debug)
    strong = [s for s in allsrc if s["tier"] == "priority" and s["read"] and s["in_context"]
              and s["match"] == "strong"]
    have = {s["url"] for s in allsrc}
    extra_found = [s for s in extra_found if s["url"] not in have]
    if extra_found:
        if wide or not strong:
            if not wide:
                notices.append("لم توجد مطابقة قوية في المواقع الأساسية، فقُرئت المواقع الإضافية.")
            allsrc += _read_religious(extra_found, terms, question, detailed, False, wide, debug)
        else:
            _swap_in(allsrc, extra_found, terms, question, notices, debug)
    timings["read"] = round(time.time() - t, 1)
    order = {id(s): i for i, s in enumerate(allsrc)}
    allsrc.sort(key=lambda s: (s["rank"], _REL_ORDER.get(s["relation"], 0), -s["mscore"], order[id(s)]))
    return allsrc


# ---------- الفرع العام والطبي والأخبار ----------
def _general_results(q: str, keywords: list[str], ar: bool, cat: str) -> list[dict]:
    if cat == "news":
        sites = " OR ".join(f"site:{d}" for d in TRUSTED["news"])
        res = scoutlet(f"({q}) ({sites})", ["news"], "day", "ar" if ar else "en")
        if not res:
            res = ddgs(f"{q} أخبار" if ar else f"{q} news", 10, ar, "news") or ddgs(q, 10, ar, "news")
        return sorted(dedupe(res), key=lambda r: score(r, keywords, cat), reverse=True)
    variants = query_variants(q, keywords)
    if st.session_state.get("scoutlet_mode") == "offline":
        variants = list(dict.fromkeys(variants + [f"{q} explained", f"{q} 2026"]))[:4]
    lists = [r for r in _pool(lambda v: ddgs(v, 8, ar, cat), variants, 4) if r]
    cats = ["general", "science"] if cat in ("medical", "science") else ["general", "news", "science"]
    sc = scoutlet(q, cats, None, None)
    if sc:
        lists.append(sc)
    doms = TRUSTED["medical" if cat == "medical" else "science"] if cat in ("medical", "science") \
        else TRUSTED["general"]
    tr = ddgs(f"({q}) (" + " OR ".join(f"site:{d}" for d in doms[:8]) + ")", 6, ar, cat)
    if tr:
        lists.append(tr)
    if sum(len(x) for x in lists) < 2:
        fb = ddgs(q, 10, ar, cat)
        if fb:
            lists.append(fb)
    merged = rrf_merge(lists, keywords, cat) if len(lists) > 1 else (lists[0] if lists else [])
    return dedupe(merged)


def _read_general(results: list[dict], terms: list[str], cat: str, detailed: bool,
                  max_sources: int, debug: list[str]) -> list[dict]:
    top = results[:max_sources]
    srcs = [_mk(r, site=S.domain_of(r.get("url", "")), tier="general",
                rank=i + 1) for i, r in enumerate(top)]
    deep = srcs[:(6 if detailed else 4)] if cat != "news" else []
    docs = _pool(lambda s: S.fetch_doc(s["url"], 5000, ttl=(3 * 86400)), deep, 5)
    for s, d in zip(deep, docs):
        debug.append(f"{s['site']}: {d['status']}")
        if len(d["text"]) >= 300:
            s["text"], s["read"] = S.best_passage(d["text"], terms, 1500), True
        else:
            s["fail"] = str(d["status"])
        s["title"] = s["title"] or d["title"]
    for s in srcs:
        if not s["text"]:
            s["text"] = S.best_passage(s["snippet"], terms, 800) if s["snippet"] else ""
        if not s["text"]:
            s["in_context"] = False
        if cat == "medical":
            s["evidence"] = S.evidence_label(s["url"], s["title"], s["snippet"])
            s["animal"] = s["evidence"] == "دراسة حيوانية"
        elif S.is_animal_study(s["title"] + " " + s["snippet"]) and cat == "science":
            s["animal"] = True
    return srcs


# ---------- السياق ----------
def _block(s: dict) -> str:
    kind = "كتاب (Book)" if s["kind"] == "book" else ("فتوى (Fatwa)" if s["kind"] == "fatwa" else "صفحة (Page)")
    head = f"Source {s['n']}:\nTitle: {s['title']}\nURL: {s['url']}\n"
    if s["tier"] in ("priority", "extra"):
        head += f"Site: {s['site']} | Priority rank: {s['rank']} | Tier: {s['tier']} | Type: {kind}\n"
        if s["relation"] == "referred":
            head += "Note: referred to inside a higher-priority fatwa.\n"
    else:
        head += f"Site: {s['site']}\n"
    head += f"Group: {s['group']}\n"
    if s["evidence"]:
        head += f"Evidence type: {s['evidence']}\n"
    if s["animal"]:
        head += "Note: This appears to be an animal study.\n"
    return head + f"Excerpt: {s['text']}\n\n"


def build_context(srcs: list[dict]) -> str:
    return "".join(_block(s) for s in srcs if s["in_context"])


def _finalize(srcs: list[dict], religious: bool, notices: list[str]) -> str:
    """يستبعد غير المتعلق بالسؤال، ثم يطبق ميزانية السياق بقطع الأضعف مطابقة أولاً، ويرقّم."""
    live = [s for s in srcs if s["in_context"]]
    if religious:
        off = [s for s in live if s["read"] and s["match"] == "none" and s["relation"] != "referred"]
        if off and len(off) < len(live):  # لا نُفرغ السياق كله
            for s in off:
                s["in_context"], s["note"] = False, "لا يتعلق بسؤالك"
            notices.append(f"{len(off)} مصدراً لا يتعلق بسؤالك لم يدخل في السياق؛ يظهر في «للاطلاع».")
            live = [s for s in live if s["in_context"]]
    for i, s in enumerate(live):
        s["n"], s["group"] = i + 1, 0
    keep, total = set(), 0
    for i in sorted(range(len(live)), key=lambda i: (-live[i]["mscore"], i)):
        size = len(_block(live[i]))
        if total + size > CONTEXT_BUDGET and keep:
            continue
        keep.add(i)
        total += size
    cut = len(live) - len(keep)
    kept = [s for i, s in enumerate(live) if i in keep]
    for i, s in enumerate(live):
        if i not in keep:
            s["in_context"] = False
    S.assign_groups(kept, religious=religious)
    for i, s in enumerate(kept):
        s["n"] = i + 1
    for s in srcs:
        if not s["in_context"]:
            s["n"] = None
    if cut:
        notices.append(f"{cut} مصدراً لم يدخل في السياق لضيق الحجم (قُطع الأضعف مطابقة أولاً)؛ تظهر في «للاطلاع».")
    return build_context(srcs)


# ---------- الواجهة العامة ----------
def search(query: str, keywords: Optional[list[str]] = None, intent: str = "", ar: bool = True,
           detailed: bool = False, query_ar: Optional[str] = None, max_sources: Optional[int] = None,
           category: Optional[str] = None, expand: bool = True,
           wide: bool = False) -> dict[str, Any]:
    """يُرجع: category, sources, context, notices, debug, failures, timings.
    wide=True: زر «وسّع البحث» (كل المواقع الدينية)."""
    keywords = list(keywords or [])
    cat = category or detect_category(intent, query)
    cache = st.session_state.setdefault("search_cache", {})
    ckey = f"{query.strip().lower()}|{(query_ar or '').strip()}|{cat}|{ar}|{detailed}|{max_sources}|{expand}|{wide}"
    if ckey in cache:
        return copy.deepcopy(cache[ckey])
    notices: list[str] = []
    debug: list[str] = []
    timings: dict[str, float] = {}
    question = main_question(query_ar or query)
    # للسؤال العربي الديني: كلمات عربية فقط (الترجمة تحرف المعنى)
    if cat == "religious" and _AR.search(question):
        keywords = own_keywords([k for k in keywords if _AR.search(k)], query_ar or query)
    terms = _terms(query_ar or query, keywords)
    if cat == "religious":
        srcs = _religious_branch(question, terms, ar, detailed, expand, wide,
                                 notices, debug, timings)
    else:
        limit = max_sources or (18 if detailed else 12)
        t = time.time()
        results = _general_results(main_question(query), keywords, ar, cat)
        timings["search"] = round(time.time() - t, 1)
        t = time.time()
        srcs = _read_general(results, terms, cat, detailed, limit, debug) if results else []
        timings["read"] = round(time.time() - t, 1)
    if not srcs:
        notices.append("لم تُرجع أدوات البحث أي نتائج.")
    failures = [{"title": s["title"], "url": s["url"], "site": s["site"], "reason": s["fail"]}
                for s in srcs if s["fail"]]
    if failures:
        reasons: dict[str, int] = {}
        for f in failures:
            reasons[f["reason"]] = reasons.get(f["reason"], 0) + 1
        notices.append(f"لم تُقرأ {len(failures)} صفحة: "
                       + "، ".join(f"{k} ({v})" for k, v in reasons.items()))
    if timings:
        notices.append(f"الزمن: البحث {timings.get('search', 0)} ث، القراءة {timings.get('read', 0)} ث.")
    ctx = _finalize(srcs, cat == "religious", notices) if srcs else ""
    out = {"category": cat, "sources": srcs, "context": ctx, "notices": notices, "debug": debug,
           "failures": failures, "timings": timings}
    if srcs:
        cache[ckey] = copy.deepcopy(out)
    return out


def search_followup(question: str, category: str, ar: bool = True,
                    keywords: Optional[list[str]] = None, query_ar: Optional[str] = None) -> dict[str, Any]:
    """بحث أخف للأسئلة التكميلية (4 مصادر، بلا توسيع للإحالات)."""
    return search(question, keywords, "", ar, False, query_ar=query_ar, max_sources=4,
                  category=category, expand=False)


def direct_source(url: str, terms: Optional[list[str]] = None) -> dict[str, Any]:
    """رابط قدّمه المستخدم: مصدر واحد مقروء."""
    d = S.fetch_doc(url, 6000)
    notices: list[str] = []
    if len(d["text"]) < 50:
        return {"category": "general", "sources": [], "context": "",
                "notices": [f"تعذّرت قراءة الرابط ({d['status']})."], "debug": [d["status"]]}
    site = S.religious_site(url)
    s = _mk({"url": url, "title": d["title"]}, site=(site["name"] if site else S.domain_of(url)),
            site_key=(site["key"] if site else ""), tier=(site["tier"] if site else "general"),
            rank=(site["rank"] if site else 1), text=S.best_passage(d["text"], terms or [], 3000),
            read=True)
    ctx = _finalize([s], False, notices)
    return {"category": "general", "sources": [s], "context": ctx, "notices": notices,
            "debug": [d["status"]]}
