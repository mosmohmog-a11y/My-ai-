"""
llm.py - طبقة الاتصال بالنماذج (الخطوة 1)
أربع منصات: Cloudflare ثم Groq ثم OpenRouter ثم Google.
ملف جديد: لا يستدعيه app.py الحالي، فلا يتأثر التطبيق قبل الخطوة 4.
"""
from __future__ import annotations

import time
from typing import Any, Optional

import requests
import streamlit as st

# ---------- الثوابت ----------
PLATFORM_ORDER = ["cloudflare", "groq", "openrouter", "google"]
PLATFORM_LABELS = {
    "cloudflare": "Cloudflare Workers AI",
    "groq": "Groq",
    "openrouter": "OpenRouter",
    "google": "Google AI Studio",
}
# أسماء النماذج الافتراضية. عدّلها من الأسرار (GROQ_MODEL ...) أو من الواجهة.
DEFAULT_MODELS = {
    "cloudflare": "@cf/zai-org/glm-4.7-flash",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "z-ai/glm-5.3:free",
    "google": "gemini-3.8-flash",
}
VISION_MODEL = "@cf/meta/llama-3.2-11b-vision-instruct"
FAST_MODEL = "@cf/ibm-granite/granite-4.0-h-micro"
REVIEWER_MODEL = "@cf/google/gemma-4-26b-a4b-it"

SMALL_MAX_TOKENS = 1500
VISION_MAX_TOKENS = 1200
BIG_MAX_TOKENS = 4000      # النماذج التي "تفكر" تستهلك جزءاً منه قبل الكتابة
REVIEW_MAX_TOKENS = 1200
WEAK_MIN_CHARS = 400
REVIEW_INPUT_CHARS = 6000

# اسم معامل حد المخرجات لكل منصة (موثّق: Groq و Cloudflare حديثاً،
# وGoogle يذكر max_tokens. OpenRouter: max_tokens هو الأشهر).
_TOKEN_PARAM = {
    "groq": "max_completion_tokens",
    "openrouter": "max_tokens",
    "google": "max_tokens",
}

_TRAINS_DATA = {"google": True, "openrouter": "maybe"}
_CATEGORY_AR = {"religious": "الدينية", "medical": "الطبية"}

_FALLBACK_ERRORS: list[str] = []


# ---------- سجل الأخطاء (لكل جلسة، لا مشترك بين المستخدمين) ----------
def _err_list() -> list:
    try:
        if "_llm_errors" not in st.session_state:
            st.session_state["_llm_errors"] = []
        return st.session_state["_llm_errors"]
    except Exception:
        return _FALLBACK_ERRORS


def log_error(msg: Any) -> None:
    _err_list().append(str(msg)[:400])


def get_errors(limit: int = 30) -> list[str]:
    return _err_list()[-limit:]


def clear_errors() -> None:
    _err_list().clear()


# ---------- الأسرار والمنصات ----------
def _secrets() -> dict[str, str]:
    try:
        s = st.secrets
        g = lambda k: str(s.get(k, "") or "")  # noqa: E731
    except Exception:
        g = lambda k: ""  # noqa: E731
    return {
        "cloudflare_id": g("CLOUDFLARE_ACCOUNT_ID"),
        "cloudflare_token": g("CLOUDFLARE_API_TOKEN"),
        "groq_key": g("GROQ_API_KEY"),
        "openrouter_key": g("OPENROUTER_API_KEY"),
        "google_key": g("GOOGLE_API_KEY"),
        "cloudflare_model": g("CLOUDFLARE_MODEL"),
        "groq_model": g("GROQ_MODEL"),
        "openrouter_model": g("OPENROUTER_MODEL"),
        "google_model": g("GOOGLE_MODEL"),
    }


def _cf_ready() -> bool:
    sec = _secrets()
    return bool(sec["cloudflare_id"] and sec["cloudflare_token"])


def available_platforms() -> list[str]:
    sec = _secrets()
    has = {
        "cloudflare": bool(sec["cloudflare_id"] and sec["cloudflare_token"]),
        "groq": bool(sec["groq_key"]),
        "openrouter": bool(sec["openrouter_key"]),
        "google": bool(sec["google_key"]),
    }
    return [p for p in PLATFORM_ORDER if has[p]]


def platform_options() -> list[tuple[str, str]]:
    return [(p, PLATFORM_LABELS.get(p, p)) for p in available_platforms()]


def default_model_for(platform: str) -> str:
    sec = _secrets()
    return (sec.get(f"{platform}_model") or DEFAULT_MODELS.get(platform, "")).strip()


def vision_available() -> bool:
    """مفاتيح Cloudflare موجودة (لا تعرف إن كانت الحصة انتهت)."""
    return _cf_ready()


def reviewer_available() -> bool:
    return _cf_ready()


def fast_available() -> bool:
    return _cf_ready()


def training_data_warning(platform: str, category: str) -> Optional[str]:
    if category not in _CATEGORY_AR:
        return None
    label = PLATFORM_LABELS.get(platform, platform)
    cat = _CATEGORY_AR[category]
    flag = _TRAINS_DATA.get(platform)
    if flag is True:
        return (f"تنبيه: {label} قد تستخدم بيانات الطلب في التدريب (في طبقتها المجانية). "
                f"للأسئلة {cat} يُفضّل منصة أخرى.")
    if flag == "maybe":
        return (f"تنبيه: بعض مزوّدي {label} المجانيين قد يستخدمون البيانات في التدريب. "
                f"تحقّق قبل إرسال سؤال من الأسئلة {cat}.")
    return None


# ---------- أدوات مشتركة ----------
def _finish_info(finish: Optional[str]) -> Optional[bool]:
    """True: قُطعت بسبب الحد. False: انتهت طبيعياً. None: غير معروف."""
    if not finish:
        return None
    f = str(finish).lower()
    if f in ("length", "max_tokens", "max_output_tokens"):
        return True
    return False


def _http_error(label: str, r: requests.Response) -> str:
    code = r.status_code
    if code == 429:
        return f"نفدت الحصة أو معدل الطلبات (429) على {label}."
    if code == 402:
        return f"رصيد {label} لا يكفي (402)."
    if code in (401, 403):
        return f"مفتاح {label} غير صالح أو غير مسموح ({code})."
    if code == 404:
        return f"النموذج غير موجود على {label} (404). راجع اسم النموذج."
    try:
        snippet = (r.text or "")[:200]
    except Exception:
        snippet = ""
    log_error(f"[{label}] HTTP {code}: {snippet}")
    return f"خطأ من {label} ({code})."


def _extract(data: dict) -> tuple[Optional[str], Optional[str], bool]:
    """(النص، finish_reason، هل وُجد تفكير داخلي بلا نص)."""
    res = data.get("result") if isinstance(data.get("result"), dict) else data
    choices = (res or {}).get("choices") or []
    if choices:
        ch = choices[0] or {}
        msg = ch.get("message") or {}
        text = (msg.get("content") or "").strip()
        reasoning = bool((msg.get("reasoning_content") or msg.get("reasoning") or "").strip())
        return (text or None), ch.get("finish_reason"), (reasoning and not text)
    if res and "response" in res:
        text = str(res["response"] or "").strip()
        return (text or None), None, False
    return None, None, False


# ---------- Cloudflare ----------
def _cf_token_param(model: str) -> str:
    # Granite وLlama يستعملان max_tokens. GLM وGemma يستعملان max_completion_tokens.
    if "granite" in model or "llama" in model:
        return "max_tokens"
    return "max_completion_tokens"


def _call_cloudflare(model: str, messages: list, temperature: float,
                     max_tokens: Optional[int], timeout: int) -> dict:
    sec = _secrets()
    url = (f"https://api.cloudflare.com/client/v4/accounts/"
           f"{sec['cloudflare_id']}/ai/run/{model}")
    headers = {"Authorization": f"Bearer {sec['cloudflare_token']}",
               "Content-Type": "application/json"}
    payload: dict[str, Any] = {"messages": messages, "temperature": temperature}
    if max_tokens:
        payload[_cf_token_param(model)] = max_tokens
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if r.status_code >= 400:
        return {"text": None, "error": _http_error("Cloudflare", r),
                "finish": None, "usage": None}
    data = r.json() or {}
    text, finish, only_reasoning = _extract(data)
    res = data.get("result") if isinstance(data.get("result"), dict) else {}
    err = None
    if not text:
        err = ("انتهى حد المخرجات أثناء التفكير قبل كتابة الإجابة. ارفع الحد."
               if (only_reasoning or _finish_info(finish)) else "استجابة فارغة.")
    return {"text": text, "error": err, "finish": finish, "usage": (res or {}).get("usage")}


# ---------- Groq / OpenRouter / Google ----------
def _openai_target(platform: str) -> tuple[Optional[str], str]:
    sec = _secrets()
    if platform == "groq":
        return "https://api.groq.com/openai/v1/chat/completions", sec["groq_key"]
    if platform == "openrouter":
        return "https://openrouter.ai/api/v1/chat/completions", sec["openrouter_key"]
    if platform == "google":
        return ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                sec["google_key"])
    return None, ""


def _call_openai_compatible(platform: str, model: str, messages: list,
                            temperature: float, max_tokens: Optional[int],
                            timeout: int) -> dict:
    label = PLATFORM_LABELS.get(platform, platform)
    url, key = _openai_target(platform)
    if not url or not key:
        return {"text": None, "error": f"المنصة {label} غير مهيأة.", "finish": None, "usage": None}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}
    if max_tokens:
        payload[_TOKEN_PARAM.get(platform, "max_tokens")] = max_tokens
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if r.status_code >= 400:
        return {"text": None, "error": _http_error(label, r), "finish": None, "usage": None}
    data = r.json() or {}
    text, finish, only_reasoning = _extract(data)
    err = None
    if not text:
        err = ("انتهى حد المخرجات أثناء التفكير قبل كتابة الإجابة. ارفع الحد."
               if (only_reasoning or _finish_info(finish)) else "استجابة فارغة.")
    return {"text": text, "error": err, "finish": finish, "usage": data.get("usage")}


# ---------- الدالة الموحدة ----------
def chat(messages: list, platform: str = "cloudflare", model: Optional[str] = None,
         temperature: float = 0.2, max_tokens: Optional[int] = BIG_MAX_TOKENS,
         timeout: int = 150, retries: int = 2) -> dict[str, Any]:
    """
    يُرجع: ok, text, platform, model, error, finish_reason, truncated, usage.
    truncated: True قُطعت بسبب الحد، False انتهت طبيعياً، None غير معروف.
    """
    base = {"ok": False, "text": None, "platform": platform, "model": model or "",
            "error": None, "finish_reason": None, "truncated": None, "usage": None}
    if platform not in available_platforms():
        label = PLATFORM_LABELS.get(platform, platform)
        base["error"] = f"المنصة {label} غير متاحة (لا مفتاح في الأسرار)."
        return base
    mdl = (model or default_model_for(platform)).strip()
    base["model"] = mdl
    if not mdl:
        base["error"] = "لم يُحدَّد اسم النموذج لهذه المنصة."
        return base

    last_err: Optional[str] = None
    for attempt in range(max(1, retries)):
        try:
            if platform == "cloudflare":
                out = _call_cloudflare(mdl, messages, temperature, max_tokens, timeout)
            else:
                out = _call_openai_compatible(platform, mdl, messages, temperature,
                                              max_tokens, timeout)
            if out["text"]:
                base.update(ok=True, text=out["text"], finish_reason=out["finish"],
                            truncated=_finish_info(out["finish"]), usage=out["usage"])
                return base
            last_err = out["error"] or "استجابة فارغة."
            log_error(f"[{platform}] {last_err}")
            if any(c in last_err for c in ("(429)", "(401)", "(402)", "(403)", "(404)")):
                break
            if "ارفع الحد" in last_err:
                break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last_err = "انتهت المهلة." if isinstance(e, requests.exceptions.Timeout) \
                else "تعذّر الاتصال بالشبكة."
            log_error(f"[{platform}] {last_err}")
        except Exception as e:  # noqa: BLE001
            last_err = f"خطأ غير متوقع: {e}"
            log_error(f"[{platform}] {last_err}")
            break
        if attempt < retries - 1:
            time.sleep(2)
    base["error"] = last_err or "فشل الطلب."
    return base


# ---------- الصور (على Cloudflare دائماً) ----------
def describe_image(b64: str, mime: str = "image/jpeg") -> Optional[str]:
    if not _cf_ready():
        return None
    prompt = ("اقرأ كل النصوص الظاهرة في الصورة حرفياً وبدقة مع ترتيبها. "
              "أعد النص المستخرج فقط دون شرح أو ترجمة أو وصف. "
              "إذا لم يوجد نص فاكتب: [لا يوجد نص في الصورة].")
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
    ]}]
    for _ in range(3):
        try:
            out = _call_cloudflare(VISION_MODEL, msgs, 0.0, VISION_MAX_TOKENS, 90)
            if out["error"]:
                log_error(f"[vision] {out['error']}")
            if out["text"]:
                return out["text"].strip()
        except Exception as e:  # noqa: BLE001
            log_error(f"[vision] {e}")
        time.sleep(2)
    return None


# ---------- النموذج السريع ----------
def call_fast(messages: list, temperature: float = 0.2) -> dict[str, Any]:
    """Granite على Cloudflare بحد 1500. يُرجع نفس شكل chat()."""
    base = {"ok": False, "text": None, "platform": "cloudflare", "model": FAST_MODEL,
            "error": None, "finish_reason": None, "truncated": None, "usage": None}
    if not _cf_ready():
        base["error"] = "Cloudflare غير مهيأة."
        return base
    try:
        out = _call_cloudflare(FAST_MODEL, messages, temperature, SMALL_MAX_TOKENS, 90)
    except Exception as e:  # noqa: BLE001
        log_error(f"[fast] {e}")
        base["error"] = str(e)
        return base
    if out["text"]:
        base.update(ok=True, text=out["text"], finish_reason=out["finish"],
                    truncated=_finish_info(out["finish"]), usage=out["usage"])
    else:
        base["error"] = out["error"]
        log_error(f"[fast] {out['error']}")
    return base


def is_weak(answer: Optional[str], truncated: Optional[bool] = None) -> bool:
    """ضعيفة: فارغة، أو مقطوعة، أو قصيرة، أو قصيرة وفيها عبارة ضعف."""
    if not answer:
        return True
    if truncated is True:
        return True
    t = answer.strip()
    if len(t) < WEAK_MIN_CHARS:
        return True
    if len(t) < 1500:
        phrases = ("لا أعرف", "لا أعلم", "لا تتوفر", "لا توجد معلومات كافية",
                   "I don't know", "I'm not sure", "not enough information")
        return any(p in t for p in phrases)
    return False


def should_use_fast(query: str, category: str, detailed: bool, has_file: bool,
                    platform: str = "cloudflare") -> bool:
    """السريع للأسئلة العامة البسيطة فقط، وعلى Cloudflare فقط."""
    if platform != "cloudflare" or not fast_available():
        return False
    if detailed or has_file or category != "general":
        return False
    q = (query or "").strip()
    if len(q) > 120:
        return False
    low = q.lower()
    return not any(k in low for k in ("قارن", "حلل", "compare", "analyze",
                                      "detailed", "in detail", "explain"))


# ---------- مراجع تحذيري ----------
def reviewer_warnings(question: str, answer: str, sources_text: str = "") -> dict[str, Any]:
    """
    يُرجع: status (ok | notes | failed | unavailable)، notes (قائمة)،
    partial (True إن لم تُراجَع الإجابة كلها)، error.
    لا يعيد كتابة الإجابة.
    """
    res: dict[str, Any] = {"status": "unavailable", "notes": [], "partial": False, "error": None}
    if not reviewer_available():
        return res
    ans = answer or ""
    src = sources_text or ""
    res["partial"] = len(ans) > REVIEW_INPUT_CHARS or len(src) > REVIEW_INPUT_CHARS
    prompt = (
        "أنت مراجع تحذيري. اقرأ السؤال والإجابة والمصادر. أعد قائمة نقاط قصيرة "
        "(سطر لكل نقطة) عن الجمل التي تبدو غير مسندة، أو تخالف المصادر، أو "
        "فيها رقم لا يوجد في المصادر. لا تعد كتابة الإجابة. "
        "إن لم تجد شيئاً فاكتب فقط: لا ملاحظات.\n\n"
        f"السؤال:\n{question}\n\nالإجابة:\n{ans[:REVIEW_INPUT_CHARS]}\n\n"
        f"المصادر:\n{src[:REVIEW_INPUT_CHARS]}"
    )
    try:
        out = _call_cloudflare(REVIEWER_MODEL, [{"role": "user", "content": prompt}],
                               0.1, REVIEW_MAX_TOKENS, 90)
    except Exception as e:  # noqa: BLE001
        log_error(f"[reviewer] {e}")
        res.update(status="failed", error=str(e))
        return res
    if out["error"] or not out["text"]:
        log_error(f"[reviewer] {out['error']}")
        res.update(status="failed", error=out["error"] or "استجابة فارغة.")
        return res
    text = out["text"].strip()
    if text.replace(".", "").strip() == "لا ملاحظات":
        res["status"] = "ok"
        return res
    notes = [ln.strip(" -*\t") for ln in text.splitlines() if ln.strip()][:6]
    res.update(status="notes", notes=notes)
    return res
