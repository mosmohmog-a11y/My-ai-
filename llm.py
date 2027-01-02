"""
llm.py - طبقة الاتصال بالنماذج (الخطوة 1)
أربع منصات: Cloudflare ثم Groq ثم OpenRouter ثم Google.
الدفعة الأولى (25-12): حدود مخرجات أكبر، وتصنيف سبب الفشل، ولا إعادة محاولة تلقائية.
"""
from __future__ import annotations

import re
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
# نماذج Cloudflare المعروفة (تُضاف غيرها يدوياً من الواجهة)
CF_MODELS = [
    "@cf/zai-org/glm-4.7-flash",
    FAST_MODEL,
    REVIEWER_MODEL,
    "@cf/qwen/qwen3.8-27b",
]
_LIST_URLS = {
    "groq": "https://api.groq.com/openai/v1/models",
    "openrouter": "https://openrouter.ai/api/v1/models",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai/models",
}
_NOT_CHAT = ("embed", "whisper", "tts", "guard", "audio", "image", "imagen", "veo", "orpheus")

SMALL_MAX_TOKENS = 3000    # النموذج السريع (Granite)
VISION_MAX_TOKENS = 4000   # حتى لا يُقطع النص المستخرج من الصفحات الطويلة
BIG_MAX_TOKENS = 8000      # النماذج التي "تفكر" تستهلك جزءاً منه قبل الكتابة
RETRY_MAX_TOKENS = 16000   # يُستعمل فقط عندما يضغط المستخدم زر "حد أكبر"
REVIEW_MAX_TOKENS = 8000
WEAK_MIN_CHARS = 400
REVIEW_INPUT_CHARS = 12000

# اسم معامل حد المخرجات لكل منصة (موثّق: Groq و Cloudflare حديثاً،
# وGoogle يذكر max_tokens. OpenRouter: max_tokens هو الأشهر).
_TOKEN_PARAM = {
    "groq": "max_completion_tokens",
    "openrouter": "max_tokens",
    "google": "max_tokens",
}

# جزء الطلب الذي يوقف التفكير لكل منصة (OpenRouter وGroq موثّقان؛ Cloudflare وGoogle محاولة يؤكدها الفحص المسبق)
_NT_PARAMS = {
    "cloudflare": {"chat_template_kwargs": {"enable_thinking": False}},
    "openrouter": {"reasoning": {"enabled": False}},
    "groq": {"reasoning_effort": "none"},
    "google": {"reasoning_effort": "none"},
}
GROQ_LIMIT = 2000   # الطلب بحد أكبر يتجاوز سقف الرموز في الدقيقة عند Groq (429)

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



# ---------- مفتاح يكتبه المستخدم للجلسة فقط (لا يُحفظ في أي مكان) ----------
def session_key(name: str) -> str:
    try:
        return str(st.session_state.get("_session_keys", {}).get(name, "") or "")
    except Exception:  # noqa: BLE001
        return ""


def set_session_key(name: str, value: str) -> None:
    keys = st.session_state.setdefault("_session_keys", {})
    value = (value or "").strip()
    if value:
        keys[name] = value
    else:
        keys.pop(name, None)


def secret_key_present(env_name: str) -> bool:
    """هل المفتاح موجود في أسرار Streamlit (لا في الجلسة)؟"""
    try:
        return bool(str(st.secrets.get(env_name, "") or ""))
    except Exception:  # noqa: BLE001
        return False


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
        "groq_key": g("GROQ_API_KEY") or session_key("groq"),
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


def reviewer_selection() -> tuple[str, str]:
    """(منصة، نموذج) المراجع: اختيار الجلسة، ثم الأسرار، ثم Gemma على Cloudflare."""
    try:
        sel = st.session_state.get("_rev_sel")
    except Exception:
        sel = None
    if sel and sel[0] and sel[1]:
        return sel
    try:
        p = str(st.secrets.get("REVIEWER_PLATFORM", "") or "") or "cloudflare"
        m = str(st.secrets.get("REVIEWER_MODEL", "") or "")
    except Exception:
        p, m = "cloudflare", ""
    return p, (m or (REVIEWER_MODEL if p == "cloudflare" else default_model_for(p)))


def set_reviewer(platform: str, model: str) -> None:
    st.session_state["_rev_sel"] = (platform, model)


def reviewer_available() -> bool:
    return reviewer_selection()[0] in available_platforms()


def fast_selection() -> tuple[str, str]:
    """(منصة، نموذج) السريع: اختيار الجلسة، ثم الأسرار، ثم Granite على Cloudflare."""
    try:
        sel = st.session_state.get("_fast_sel")
    except Exception:
        sel = None
    if sel and sel[0] and sel[1]:
        return sel
    try:
        p = str(st.secrets.get("FAST_PLATFORM", "") or "") or "cloudflare"
        m = str(st.secrets.get("FAST_MODEL", "") or "")
    except Exception:
        p, m = "cloudflare", ""
    return p, (m or (FAST_MODEL if p == "cloudflare" else default_model_for(p)))


def set_fast(platform: str, model: str) -> None:
    st.session_state["_fast_sel"] = (platform, model)


def fast_limit(model: str, platform: Optional[str] = None) -> int:
    """Granite يكفيه الحد الصغير؛ غيره قد "يفكر" فيحتاج الحد الكبير. وGroq له سقف."""
    base = SMALL_MAX_TOKENS if "granite" in (model or "").lower() else BIG_MAX_TOKENS
    return min(base, GROQ_LIMIT) if platform == "groq" else base


# ---------- مفاتيح إيقاف التفكير (لكل دور: big / fast / rev) ----------
def no_think(role: Optional[str]) -> bool:
    try:
        return bool(role) and bool(st.session_state.get("_nothink", {}).get(role))
    except Exception:
        return False


def set_no_think(role: str, value: bool) -> None:
    st.session_state.setdefault("_nothink", {})[role] = bool(value)


def fast_available() -> bool:
    return fast_selection()[0] in available_platforms()


def _cf_live_models() -> list[str]:
    """نماذج الكتابة المتاحة لحسابك من Cloudflare؛ المعروفة أولاً، وإن فشل الجلب فالمعروفة وحدها."""
    sec = _secrets()
    if not _cf_ready():
        return list(CF_MODELS)
    live: list[str] = []
    try:
        url = f"https://api.cloudflare.com/client/v4/accounts/{sec['cloudflare_id']}/ai/models/search"
        for page in (1, 2, 3):
            r = requests.get(url, headers={"Authorization": f"Bearer {sec['cloudflare_token']}"},
                             params={"task": "Text Generation", "per_page": 100, "page": page}, timeout=15)
            if r.status_code != 200:
                log_error(f"[cloudflare] قائمة النماذج: HTTP {r.status_code}")
                break
            items = (r.json() or {}).get("result") or []
            live += [str(m.get("name")) for m in items if str(m.get("name", "")).startswith("@cf/")]
            if len(items) < 100:
                break
    except Exception as e:  # noqa: BLE001
        log_error(f"[cloudflare] قائمة النماذج: {type(e).__name__}")
    extra = sorted(m for m in set(live) if m not in CF_MODELS)
    return list(CF_MODELS) + extra


def list_models(platform: str, free_only: bool = False) -> list[str]:
    """أسماء نماذج المنصة. قائمة فارغة إن فشل الجلب (تُكتب يدوياً)."""
    cache = st.session_state.setdefault("_model_lists", {})
    if platform == "cloudflare":
        if "cloudflare" not in cache:
            cache["cloudflare"] = _cf_live_models()
        return list(cache["cloudflare"])
    ids = cache.get(platform)
    if ids is None:
        _, key = _openai_target(platform)
        try:
            r = requests.get(_LIST_URLS[platform], headers={"Authorization": f"Bearer {key}"}, timeout=15)
            if r.status_code != 200:
                log_error(f"[{platform}] قائمة النماذج: HTTP {r.status_code}")
                return []
            ids = sorted({str(m.get("id", "")).removeprefix("models/")
                          for m in (r.json() or {}).get("data", []) if m.get("id")})
            ids = [i for i in ids if not any(x in i.lower() for x in _NOT_CHAT)]
        except Exception as e:  # noqa: BLE001
            log_error(f"[{platform}] قائمة النماذج: {type(e).__name__}")
            return []
        cache[platform] = ids
    if platform == "openrouter" and free_only:
        return [i for i in ids if i.endswith(":free")]
    return list(ids)


_THINKING_HINTS = ("glm", "qwen", "qwq", "deepseek-r1", "r1-distill", "gpt-oss", "thinking", "reason")


def is_thinking_model(model: str) -> bool:
    """تقدير من الاسم فقط: هل من الأرجح أن النموذج «يفكّر» قبل الكتابة؟"""
    low = (model or "").lower()
    return any(h in low for h in _THINKING_HINTS)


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


_SECRET_PATTERNS = (
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"\b(?:gsk_|sk-or-|sk-|AIza)[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\b[A-Za-z0-9_]{32,}\b"),   # أي رمز طويل يشبه مفتاحاً (المعرفات ذات الشرطات تبقى)
)
_SNIPPET_CHARS = 300


def _redact(text: str) -> str:
    """يحجب أي نص يشبه مفتاحاً قبل عرضه أو تسجيله."""
    for pat in _SECRET_PATTERNS:
        text = pat.sub("[محجوب]", text)
    return text


def _body_snippet(r: requests.Response, limit: int = _SNIPPET_CHARS) -> str:
    """مقتطف من نص ردّ المنصة: محجوب المفاتيح، في سطر واحد، بلا علامات تكسر العرض."""
    try:
        raw = r.text or ""
    except Exception:
        return ""
    s = _redact(" ".join(raw.split())).replace("`", "'")
    return s[:limit]


def _mentions_thinking(body: str) -> bool:
    low = (body or "").lower()
    return any(k in low for k in ("enable_thinking", "chat_template_kwargs", "reasoning", "thinking"))


def _is_schema_error(body: str) -> bool:
    """النموذج يطلب حقولاً غير حقول المحادثة (مثل clef وclairic)."""
    low = (body or "").lower()
    return "required properties" in low or "must have required property" in low


def _http_error(label: str, r: requests.Response) -> str:
    code = r.status_code
    snippet = _body_snippet(r)
    log_error(f"[{label}] HTTP {code}: {snippet}")   # يُسجَّل نص الردّ لكل رمز خطأ
    if code == 429:
        return f"نفدت الحصة أو معدل الطلبات (429) على {label}."
    if code == 402:
        return f"رصيد {label} لا يكفي (402)."
    if code in (401, 403):
        return f"مفتاح {label} غير صالح أو غير مسموح ({code})."
    if code == 404:
        return f"النموذج غير موجود على {label} (404). راجع اسم النموذج."
    if code in (400, 422) and _is_schema_error(snippet):
        return f"النموذج على {label} لا يقبل صيغة المحادثة ({code})."
    return f"خطأ من {label} ({code})."


def _api_error(label: str, r: requests.Response, nothink: bool) -> dict:
    """يحوّل ردّ الخطأ إلى {error, detail}. «إيقاف التفكير» لا يُنسب إلا إذا ذكره الرد نفسه."""
    detail = _body_snippet(r)
    if nothink and r.status_code in (400, 422) and _mentions_thinking(detail) \
            and not _is_schema_error(detail):
        log_error(f"[{label}] HTTP {r.status_code}: {detail}")
        err = f"النموذج على {label} لا يقبل أمر إيقاف التفكير ({r.status_code})."
    else:
        err = _http_error(label, r)
    return {"error": err, "detail": detail}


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


def _reasoned(data: dict) -> bool:
    """هل فكّر النموذج فعلاً (نص تفكير أو رموز تفكير في الاستهلاك)؟"""
    res = data.get("result") if isinstance(data.get("result"), dict) else data
    try:
        ch = ((res or {}).get("choices") or [{}])[0] or {}
        msg = ch.get("message") or {}
        if (msg.get("reasoning_content") or msg.get("reasoning") or msg.get("reasoning_details")):
            return True
        det = ((res or {}).get("usage") or {}).get("completion_tokens_details") or {}
        return bool(det.get("reasoning_tokens"))
    except Exception:
        return False


def error_kind(err: Optional[str]) -> Optional[str]:
    """نوع الفشل: nothink | schema | length | timeout | quota | auth | model | badreq | network | empty | other."""
    if not err:
        return None
    if "إيقاف التفكير" in err:
        return "nothink"
    if "صيغة المحادثة" in err:
        return "schema"
    if "ارفع الحد" in err:
        return "length"
    if "المهلة" in err or "(408)" in err or "(504)" in err:
        return "timeout"
    if "(429)" in err or "(402)" in err:
        return "quota"
    if "(401)" in err or "(403)" in err:
        return "auth"
    if "(404)" in err:
        return "model"
    if "(400)" in err or "(422)" in err:
        return "badreq"
    if "الشبكة" in err:
        return "network"
    if "فارغة" in err:
        return "empty"
    return "other"


def _empty_error(only_reasoning: bool, finish: Optional[str]) -> str:
    """سبب غياب النص: انتهى الحد أثناء التفكير، أو الاستجابة فارغة."""
    if only_reasoning or _finish_info(finish):
        return "انتهى حد المخرجات أثناء التفكير قبل كتابة الإجابة. ارفع الحد."
    return "استجابة فارغة."


# ---------- Cloudflare ----------
def _cf_token_param(model: str) -> str:
    # Granite وLlama يستعملان max_tokens. GLM وGemma يستعملان max_completion_tokens.
    if "granite" in model or "llama" in model:
        return "max_tokens"
    return "max_completion_tokens"


def _call_cloudflare(model: str, messages: list, temperature: float,
                     max_tokens: Optional[int], timeout: int, nothink: bool = False) -> dict:
    sec = _secrets()
    url = (f"https://api.cloudflare.com/client/v4/accounts/"
           f"{sec['cloudflare_id']}/ai/run/{model}")
    headers = {"Authorization": f"Bearer {sec['cloudflare_token']}",
               "Content-Type": "application/json"}
    payload: dict[str, Any] = {"messages": messages, "temperature": temperature}
    if max_tokens:
        payload[_cf_token_param(model)] = max_tokens
    if nothink:
        payload.update(_NT_PARAMS["cloudflare"])
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if r.status_code >= 400:
        e = _api_error("Cloudflare", r, nothink)
        return {"text": None, "error": e["error"], "detail": e["detail"],
                "finish": None, "usage": None}
    data = r.json() or {}
    text, finish, only_reasoning = _extract(data)
    res = data.get("result") if isinstance(data.get("result"), dict) else {}
    usage = (res or {}).get("usage")
    # بعض الردود بلا finish_reason: نستدل على القطع من عدد التوكنات
    used = (usage or {}).get("completion_tokens")
    if not finish and max_tokens and used and used >= max_tokens:
        finish = "length"
    return {"text": text, "error": None if text else _empty_error(only_reasoning, finish),
            "finish": finish, "usage": usage, "reasoned": _reasoned(data)}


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
                            timeout: int, nothink: bool = False) -> dict:
    label = PLATFORM_LABELS.get(platform, platform)
    url, key = _openai_target(platform)
    if not url or not key:
        return {"text": None, "error": f"المنصة {label} غير مهيأة.", "finish": None, "usage": None}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}
    if max_tokens:
        payload[_TOKEN_PARAM.get(platform, "max_tokens")] = max_tokens
    if nothink:
        payload.update(_NT_PARAMS.get(platform, {}))
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if r.status_code >= 400:
        e = _api_error(label, r, nothink)
        return {"text": None, "error": e["error"], "detail": e["detail"],
                "finish": None, "usage": None}
    data = r.json() or {}
    text, finish, only_reasoning = _extract(data)
    return {"text": text, "error": None if text else _empty_error(only_reasoning, finish),
            "finish": finish, "usage": data.get("usage"), "reasoned": _reasoned(data)}


# ---------- الدالة الموحدة ----------
def chat(messages: list, platform: str = "cloudflare", model: Optional[str] = None,
         temperature: float = 0.2, max_tokens: Optional[int] = BIG_MAX_TOKENS,
         timeout: int = 150, retries: int = 1, role: Optional[str] = None) -> dict[str, Any]:
    """
    يُرجع: ok, text, platform, model, error, finish_reason, truncated, usage.
    truncated: True قُطعت بسبب الحد، False انتهت طبيعياً، None غير معروف.
    وأيضاً: error_kind, max_tokens, elapsed (بالثواني).
    """
    base = {"ok": False, "text": None, "platform": platform, "model": model or "",
            "error": None, "finish_reason": None, "truncated": None, "usage": None,
            "error_kind": None, "max_tokens": max_tokens, "elapsed": 0.0, "reasoned": None,
            "detail": None, "nothink": False}
    nothink = no_think(role)
    base["nothink"] = bool(nothink)
    if platform not in available_platforms():
        label = PLATFORM_LABELS.get(platform, platform)
        base["error"] = f"المنصة {label} غير متاحة (لا مفتاح في الأسرار)."
        return base
    mdl = (model or default_model_for(platform)).strip()
    base["model"] = mdl
    if not mdl:
        base["error"] = "لم يُحدَّد اسم النموذج لهذه المنصة."
        return base

    started = time.time()
    last_err: Optional[str] = None
    for attempt in range(max(1, retries)):
        try:
            if platform == "cloudflare":
                out = _call_cloudflare(mdl, messages, temperature, max_tokens, timeout, nothink)
            else:
                out = _call_openai_compatible(platform, mdl, messages, temperature,
                                              max_tokens, timeout, nothink)
            # تُحفظ معلومات آخر محاولة حتى عند الفشل (للتفاصيل التقنية)
            base.update(finish_reason=out["finish"], usage=out["usage"],
                        truncated=_finish_info(out["finish"]), reasoned=out.get("reasoned"),
                        detail=out.get("detail"))
            if out["text"]:
                base.update(elapsed=round(time.time() - started, 1))
                base.update(ok=True, text=out["text"], finish_reason=out["finish"],
                            truncated=_finish_info(out["finish"]), usage=out["usage"])
                return base
            last_err = out["error"] or "استجابة فارغة."
            log_error(f"[{platform}] {last_err} model={mdl} finish={out['finish']} "
                      f"usage={out['usage']}")
            if any(c in last_err for c in ("(429)", "(401)", "(402)", "(403)", "(404)", "(400)", "(422)")):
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
    base["error_kind"] = error_kind(base["error"])
    base["elapsed"] = round(time.time() - started, 1)
    return base


# ---------- الفحص المسبق لإيقاف التفكير ----------
def preflight(role: str, platform: str, model: str) -> Optional[str]:
    """نداء صغير جداً: يتأكد أن النموذج يقبل أمر الإيقاف ولا يفكر فعلاً.
    يُرجع None إن نجح (ويُحفظ للجلسة)، وإلا نص سبب الفشل."""
    cache = st.session_state.setdefault("_nt_ok", {})
    if cache.get((platform, model)):
        return None
    label = f"{PLATFORM_LABELS.get(platform, platform)} / {model}"
    r = chat([{"role": "user", "content": "أجب بكلمة واحدة: نعم"}], platform, model,
             0.0, 10, 40, 1, role=role)
    seen = f" — رد المنصة: `{r['detail']}`" if r.get("detail") else ""
    if r["error_kind"] == "nothink":
        return f"{label}: النموذج لا يقبل أمر إيقاف التفكير.{seen}"
    if r["error_kind"] == "schema":
        return f"{label}: هذا النموذج لا يقبل صيغة المحادثة، فلا يصلح لهذا الدور.{seen}"
    if r["reasoned"] or "<think" in (r["text"] or "") or \
            (not r["ok"] and r["error_kind"] in ("length", "empty")):
        return f"{label}: لم يتوقف النموذج عن التفكير رغم الأمر."
    if not r["ok"]:
        hint = ""
        if r["error_kind"] == "badreq" and r.get("nothink"):
            hint = " قد يكون السبب معامل إيقاف التفكير؛ جرّب «يعمل»، أو اقرأ ردّ المنصة."
        return f"{label}: تعذر الفحص المسبق. {r['error']}{seen}{hint}"
    cache[(platform, model)] = True
    return None


def preflight_all(big: tuple[str, str]) -> list[str]:
    """يفحص كل دور فعّل عليه المستخدم «تفكير: متوقف». يُرجع قائمة الإخفاقات."""
    jobs = [("big", *big), ("fast", *fast_selection()), ("rev", *reviewer_selection())]
    out, seen = [], set()
    for role, p, m in jobs:
        if no_think(role) and (p, m) not in seen:
            seen.add((p, m))
            msg = preflight(role, p, m)
            if msg:
                out.append(msg)
    return out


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
                if _finish_info(out["finish"]):
                    log_error("[vision] النص المستخرج مقطوع عند حد المخرجات.")
                return out["text"].strip()
        except Exception as e:  # noqa: BLE001
            log_error(f"[vision] {e}")
        time.sleep(2)
    return None


# ---------- النموذج السريع ----------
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
                    platform: str = "cloudflare", forced: bool = False) -> bool:
    """السريع للأسئلة العامة البسيطة، أو لكل سؤال عند الفرض."""
    if not fast_available():
        return False
    if forced:
        return True
    if detailed or has_file or category != "general":
        return False
    q = (query or "").strip()
    if len(q) > 120:
        return False
    low = q.lower()
    return not any(k in low for k in ("قارن", "حلل", "compare", "analyze",
                                      "detailed", "in detail", "explain"))


# ---------- مراجع تحذيري ----------
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_POINT_NO = re.compile(r"\W*(?:ال)?(?:نقطة|point)?\s*([0-9٠-٩]+)", re.I)


def point_no(text: str) -> Optional[int]:
    """رقم النقطة في أول سطر الملاحظة («نقطة 2: ...»)، وإلا None."""
    m = _POINT_NO.match(text or "")
    return int(m.group(1).translate(_DIGITS)) if m else None


def parse_opinions(s: str) -> list[dict]:
    """«قول 1 = [1،3] عنوان ؛ قول 2 = [2] عنوان». أقل من قولين صالحين = لا شيء."""
    out = []
    for part in re.split(r"\s*[؛;]\s*", s or ""):
        m = re.match(r"\s*قول\s*([0-9٠-٩]+)\s*[=:：]\s*\[([^\]]*)\]\s*(.*)$", part)
        if not m:
            continue
        nums = [int(x) for x in re.findall(r"\d+", m.group(2).translate(_DIGITS))]
        if nums:
            out.append({"id": int(m.group(1).translate(_DIGITS)), "sources": nums,
                        "label": m.group(3).strip(" .،")})
    return out if len(out) >= 2 else []

def reviewer_warnings(question: str, answer: str, sources_text: str = "",
                      max_tokens: Optional[int] = None) -> dict[str, Any]:
    """
    يُرجع: status (ok | notes | failed | unavailable)، notes (قائمة)،
    partial (True إن لم تُراجَع الإجابة كلها)، error.
    لا يعيد كتابة الإجابة.
    """
    res: dict[str, Any] = {"status": "unavailable", "notes": [], "fixes": {}, "adds": {},
                           "opinions": [], "partial": False, "error": None}
    if not reviewer_available():
        return res
    ans = answer or ""
    src = sources_text or ""
    res["partial"] = len(ans) > REVIEW_INPUT_CHARS or len(src) > REVIEW_INPUT_CHARS
    prompt = (
        "أنت مراجع تحذيري. قارن الإجابة بالمصادر. أعد سطراً قصيراً لكل مشكلة، "
        "مبتدئاً برقم النقطة إن وُجد: كلام لا تسنده المصادر أو يخالفها، رقم غير "
        "موجود فيها، شرط أو استثناء سقط، خلاف بين العلماء دُمج أو أُغفل، حالة "
        "خاصة عُممت، تعارض بين النقاط. لا تعد كتابة الإجابة كلها. "
        "وإن أمكن إصلاح النقطة المرقّمة مما في المصادر وحدها، فأضف بعد الملاحظة في السطر نفسه: "
        "| التصحيح: نص النقطة بعد التصحيح كاملاً (جملة أو جملتان بما في المصادر فقط، "
        "مع رقم المصدر [n] بعدها). وإن كان الإصلاح بحذف الادعاء فاكتب: | التصحيح: حذف. "
        "وإن لم تستطع الإصلاح من المصادر فلا تكتب تصحيحاً. "
        "وإن كان الذي سقط شرطاً أو استثناءً لا يستدعي استبدال النقطة، فاكتب بدل التصحيح: "
        "| إضافة: جملة قصيرة بالشرط أو الاستثناء (من المصادر). "
        "وإن وجدت في المصادر أقوالاً مختلفة في الحكم، فأضف في آخر ردّك سطراً واحداً بالصيغة: "
        "الأقوال: قول 1 = [1،3] عنوان قصير ؛ قول 2 = [2] عنوان قصير. "
        "ولا تكتب هذا السطر إن لم يكن هناك خلاف. "
        "إن لم تجد ملاحظات فاكتب: لا ملاحظات.\n\n"
        f"السؤال:\n{question}\n\nالإجابة:\n{ans[:REVIEW_INPUT_CHARS]}\n\n"
        f"المصادر:\n{src[:REVIEW_INPUT_CHARS]}"
    )
    rp, rm = reviewer_selection()
    out = chat([{"role": "user", "content": prompt}], rp, rm, 0.1,
               max_tokens or REVIEW_MAX_TOKENS, 180, role="rev")
    if not out["ok"]:
        log_error(f"[reviewer] {out['error']}")
        res.update(status="failed", error=out["error"] or "استجابة فارغة.",
                   error_kind=out.get("error_kind"), detail=out.get("detail"))
        return res
    text = out["text"].strip()
    kept = []
    for ln in text.splitlines():
        m = re.match(r"\s*[-*•]*\s*الأقوال\s*[:：]\s*(.+)$", ln)
        if m:  # سطر الأقوال: يُقرأ بصمت، وإن لم يلتزم بالصيغة فلا يظهر شيء
            res["opinions"] = parse_opinions(m.group(1))
        else:
            kept.append(ln)
    text = "\n".join(kept).strip()
    if not text or text.replace(".", "").strip() == "لا ملاحظات":
        res["status"] = "ok"
        return res
    notes, fixes, adds = [], {}, {}
    for ln in [x.strip(" -*\t") for x in text.splitlines() if x.strip()][:10]:
        parts = re.split(r"\s*[|｜]\s*(التصحيح|إضافة)\s*[:：]\s*", ln, maxsplit=1)
        notes.append(parts[0].strip())
        n = point_no(parts[0])
        if n and len(parts) == 3 and parts[2].strip():
            body = parts[2].strip().strip("«»\"“” ")
            if parts[1] == "إضافة":
                if body.strip(" .") not in ("حذف", "احذف"):
                    adds.setdefault(n, body[:300])
            else:
                fixes.setdefault(n, "" if body.strip(" .") in ("حذف", "احذف", "delete") else body)
    res.update(status="notes", notes=notes, fixes=fixes, adds=adds)
    return res

# ---------- المراجع يطبّق ملاحظاته (بطلب من المستخدم فقط) ----------
_REWRITE_MAX_CHARS = 12000


def reviewer_rewrite(question: str, answer: str, quotes: str, sources_text: str, notes: list[str],
                     keep_quotes: bool = True, max_tokens: Optional[int] = None) -> dict[str, Any]:
    """يعيد كتابة النقاط المنبَّه عليها فقط. يُرجع نفس شكل chat(). لا يُستدعى تلقائياً."""
    rp, rm = reviewer_selection()
    if len(answer) + len(quotes) > _REWRITE_MAX_CHARS:
        return {"ok": False, "text": None, "platform": rp, "model": rm, "error_kind": "other",
                "error": "الإجابة أطول من أن تُعاد كتابتها دفعة واحدة.", "finish_reason": None,
                "truncated": None, "usage": None, "max_tokens": max_tokens, "elapsed": 0.0}
    quotes_rule = (
        "أبقِ قسم «## الاقتباسات المؤيدة» في آخر الإجابة، وحدّثه ليوافق النقاط بعد التصحيح، "
        "بسطر لكل نقطة: [n] «نص حرفي من المصدر»." if keep_quotes else
        "لا تضف قسماً للاقتباسات، ولا تضع عبارة بين « » إلا إن كانت منسوخة حرفياً من المصدر.")
    prompt = (
        "أنت مصحّح للإجابة، ولست كاتباً جديداً. أمامك سؤال المستخدم، وإجابة نقاطها مرقّمة «نقطة n:»، "
        "وملاحظات مراجع على بعض النقاط، ونصوص المصادر.\n"
        "المطلوب: أعد كتابة الإجابة كاملة بعد تصحيح النقاط المنبَّه عليها فقط.\n"
        "1. النقاط التي لم تذكرها الملاحظات تبقى كما هي حرفياً، بما فيها أرقام المصادر [n] وعناوين الأقسام.\n"
        "2. صحّح النقطة المنبَّه عليها من نصوص المصادر فقط، ولا تضف معلومة من خارجها.\n"
        "3. إن تعذّر إصلاحها من المصادر فاحذف الادعاء، أو اكتب: لم يرد في المصادر المرفقة.\n"
        "4. لا تكتب «نقطة n:» في الناتج. ابدأ كل نقطة بـ «- » وأبقِ عناوين ### كما هي، ورقم المصدر [n] بعد كل نقطة.\n"
        f"5. {quotes_rule}\n"
        "6. لا مقدمة ولا خاتمة ولا شرح لما غيّرته.\n\n"
        f"السؤال:\n{question}\n\nالإجابة:\n{answer}\n\n"
        + (f"قسم الاقتباسات الحالي:\n{quotes}\n\n" if keep_quotes and quotes else "")
        + "ملاحظات المراجع:\n" + "\n".join(f"- {n}" for n in notes)
        + f"\n\nالمصادر:\n{(sources_text or '')[:REVIEW_INPUT_CHARS]}")
    return chat([{"role": "user", "content": prompt}], rp, rm, 0.1,
                max_tokens or REVIEW_MAX_TOKENS, 240, role="rev")
