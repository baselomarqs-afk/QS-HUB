"""
مدير مفاتيح الـ API — يدور بين المفاتيح والنماذج تلقائياً (2D Rotation)
=======================================================
يدور بين 3 نماذج مختلفة (Flash, Flash-Lite 2.5, Flash-Lite 3.1) 
مضروبة في عدد المفاتيح لتجاوز حدود الـ RPM والـ RPD تماماً.
=======================================================
"""
import os
import time
import threading
from typing import List, Optional, Tuple
from datetime import datetime, date


# ── Monkeypatch google.genai.Client to disable HTTP/2 and prevent timeouts on Windows / proxy networks ──
try:
    from google import genai
    from google.genai import types
    import httpx
    
    _orig_init = genai.Client.__init__

    def patched_init(self, *args, **kwargs):
        if 'http_options' not in kwargs:
            kwargs['http_options'] = {}
            
        http_opts = kwargs['http_options']
        no_sdk_retry = types.HttpRetryOptions(attempts=1) if hasattr(types, "HttpRetryOptions") else None
        if isinstance(http_opts, dict):
            timeout_val = float(http_opts.get('timeout', 45.0))
            t_cfg = httpx.Timeout(connect=10.0, read=timeout_val, write=15.0, pool=10.0)
            http_opts['httpx_client'] = httpx.Client(timeout=t_cfg, http2=False)
            http_opts['httpx_async_client'] = httpx.AsyncClient(timeout=t_cfg, http2=False)
            
            clean_opts = {k: v for k, v in http_opts.items() if k != 'timeout'}
            # Default to v1beta so preview & 4th-gen models (e.g. gemini-3-flash-preview,
            # gemini-3.8-flash, gemini-4-hydrogen, gemini-helium) never 404 on /v1!
            if not clean_opts.get('api_version'):
                clean_opts['api_version'] = 'v1beta'
            # Disable google-genai SDK hidden exponential-backoff retries (up to 19 min on 503!).
            # Our KeyManager immediately rotates across all healthy keys & models instead.
            if no_sdk_retry is not None and 'retry_options' not in clean_opts:
                clean_opts['retry_options'] = no_sdk_retry
            if hasattr(types, "HttpOptions"):
                kwargs['http_options'] = types.HttpOptions(**clean_opts)
            else:
                kwargs['http_options'] = clean_opts
        elif hasattr(types, "HttpOptions") and isinstance(http_opts, types.HttpOptions):
            t_cfg = httpx.Timeout(connect=10.0, read=45.0, write=15.0, pool=10.0)
            if not getattr(http_opts, 'api_version', None):
                http_opts.api_version = 'v1beta'
            if not http_opts.httpx_client:
                http_opts.httpx_client = httpx.Client(timeout=t_cfg, http2=False)
            if not http_opts.httpx_async_client:
                http_opts.httpx_async_client = httpx.AsyncClient(timeout=t_cfg, http2=False)
            if no_sdk_retry is not None and getattr(http_opts, 'retry_options', None) is None:
                http_opts.retry_options = no_sdk_retry
                
        _orig_init(self, *args, **kwargs)

    genai.Client.__init__ = patched_init
except Exception:
    pass

# النماذج التي سيتم التدوير بينها مع كل مفتاح (مرتبة حسب أعلى دقة واستقرار وتوفر حصة أولاً)
ROTATION_MODELS = [
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-helium",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
]

# Two-tier model routing:
# - Primary strong models (`gemini-3-flash-preview`, `gemini-2.5-flash`) ALWAYS run first.
# - Secondary strong models (`3.8-flash`, `4-hydrogen`, `helium`, `3.5-flash`, `3.6-flash`)
#   act as secondary strong fallbacks with a thread-safe 503 single-flight probe guard so
#   concurrent workers never stampede an overloaded model simultaneously.
# - Classification lite models (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`: 500 RPD/key)
#   handle straightforward visual title-block classification to preserve strong RPD quota for QTO.
STRONG_MODELS = (
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-helium",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
)
SECONDARY_STRONG_MODELS = frozenset({
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-helium",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
})
CLASSIFY_LITE_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
)
LITE_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
)


def is_lite_model(model: Optional[str]) -> bool:
    m = (model or "").lower()
    return ("lite" in m) or (m in LITE_MODELS)

# ── حدود النماذج المختلفة (RPD) ──────────────────────────────────────────────
# Reflects verified Google AI Studio Free-Tier RPD quotas (set GEMINI_PAID_TIER=1 on paid billing).
_PAID_TIER = os.environ.get("GEMINI_PAID_TIER", "").strip().lower() in ("1", "true", "yes")
MODEL_DAILY_LIMITS = {
    "gemini-2.5-flash":           1500 if _PAID_TIER else 20,
    "gemini-3-flash-preview":     1500 if _PAID_TIER else 20,
    "gemini-3.8-flash":           1500 if _PAID_TIER else 20,
    "gemini-4-hydrogen":          1500 if _PAID_TIER else 20,
    "gemini-helium":              1500 if _PAID_TIER else 20,
    "gemini-3.5-flash":           1500 if _PAID_TIER else 20,
    "gemini-3.6-flash":           1500 if _PAID_TIER else 20,
    "gemini-2.5-flash-lite":      1500 if _PAID_TIER else 20,
    "gemini-3.5-flash-lite":      1500 if _PAID_TIER else 500,
    "gemini-3.1-flash-lite":      1500 if _PAID_TIER else 500,
    "default":                    1500 if _PAID_TIER else 20,
}


def is_daily_quota_error(err_text: str) -> bool:
    """Detect Gemini 429 responses caused by daily (RPD) exhaustion rather than 1-min RPM burst."""
    low = (err_text or "").lower()
    if not any(tok in low for tok in ("429", "resource_exhausted", "quota")):
        return False
    return any(
        marker in low
        for marker in (
            "perday",
            "requestsperday",
            "per_day",
            "daily limit",
            "dayperproject",
        )
    )


def is_invalid_api_key_error(err_text: str) -> bool:
    """Detect HTTP 400 API_KEY_INVALID / expired / revoked API key errors so the
    broken key is permanently removed from rotation instead of aborting valid pages."""
    low = (err_text or "").lower()
    return any(
        marker in low
        for marker in (
            "api_key_invalid",
            "api key not valid",
            "api key expired",
            "api_key_expired",
            "invalid api key",
        )
    )


def is_zero_quota_error(err_text: str) -> bool:
    """Detect Gemini 429 RESOURCE_EXHAUSTED responses whose tier quota limit is literally 0
    (e.g. 'limit: 0' or 'quota_limit_value: 0'), which retrying will never fix."""
    low = (err_text or "").lower()
    if not any(tok in low for tok in ("429", "resource_exhausted", "quota")):
        return False
    return any(
        marker in low
        for marker in (
            "limit: 0",
            "limit=0",
            '"limit": 0',
            "quota_limit_value: 0",
            "quota_limit_value': '0'",
            'quota_limit_value": "0"',
            "quota_limit_value\": 0",
            "quota_limit_value': 0",
        )
    )

def build_thinking_config(model: str, budget: int = 1024):
    """Build a strictly capped Gemini 2.5 Flash ThinkingConfig (1024-2048 max) for the
    4 critical reasoning steps ONLY. Returns None for models/SDKs without ThinkingConfig."""
    if not model or not model.startswith("gemini-2.5-flash") or "lite" in model:
        return None
    try:
        from google.genai import types
        if hasattr(types, "ThinkingConfig") and hasattr(types, "GenerateContentConfig"):
            capped = max(256, min(2048, int(budget)))
            return types.GenerateContentConfig(
                thinking_config=types.ThinkingConfig(thinking_budget=capped)
            )
    except Exception:
        return None
    return None


class KeyManager:
    """
    يدير مصفوفة ثنائية الأبعاد (نموذج × مفتاح) ويدور بينها.
    - يوزّع الضغط على كل المفاتيح على النماذج الأعلى دقة أولاً قبل الانتقال للنماذج الأخف
    - يتخطى التركيبة التي تصل حدها (429 / 503) لمدة 60 ثانية
    - يعطّل النموذج غير المتاح (404) لبقية اليوم
    """

    def __init__(self, keys: List[str]):
        self._keys  = [k.strip() for k in keys if k and k.strip()]
        self._lock  = threading.Lock()

        # Rotate across ALL keys on the highest-accuracy model first, then next model.
        # This maximizes both vision accuracy and RPM distribution across keys.
        self._combinations = []
        for m in ROTATION_MODELS:
            for k in self._keys:
                self._combinations.append((k, m))

        self._index = 0
        self._strong_index = 0
        self._lite_index = 0
        self._strong_combinations = [c for c in self._combinations if c[1] in STRONG_MODELS]
        self._lite_combinations = [c for c in self._combinations if c[1] in CLASSIFY_LITE_MODELS]
        self._usage: dict = {}
        self._model_503_streak: dict[str, int] = {}
        self._model_cooldown_until: dict[str, float] = {}
        self._model_had_503: set[str] = set()
        self._model_probe_until: dict[str, float] = {}
        self._key_zero_quota_models: dict[str, set] = {}
        self._model_succeeded_keys: dict[str, set] = {}
        self._model_404_keys: dict[str, set] = {}
        for k, m in self._combinations:
            self._usage[(k, m)] = {"count": 0, "date": date.today(), "exhausted": False, "exhausted_at": 0, "permanent": False}

    # ── Public API ────────────────────────────────────────────────────────────

    def get_key_and_model(self, tier: str = "any") -> Tuple[Optional[str], str]:
        """يرجع التركيبة الحالية النشطة (المفتاح والنموذج) ويزيد عدادها.
        - tier='strong': searches ONLY STRONG_MODELS across all healthy keys (never lite).
        - tier='classify_lite': prefers high-RPD lite models (3.5-flash-lite / 3.1-flash-lite)
          first to preserve strong RPD quota for QTO extraction, falling back to ROTATION_MODELS.
        - tier='any' | 'classify': searches all ROTATION_MODELS."""
        with self._lock:
            self._reset_daily_counts()
            if tier == "strong":
                combo = self._active_strong_combo()
                if combo:
                    self._usage[combo]["count"] += 1
                    self._acquire_probe_if_needed(combo[1])
                    self._advance_strong()
                    return combo
                return None, STRONG_MODELS[0]
            if tier == "classify_lite":
                combo = self._active_lite_combo()
                if combo:
                    self._usage[combo]["count"] += 1
                    self._acquire_probe_if_needed(combo[1])
                    self._advance_lite()
                    return combo
            combo = self._active_combo()
            if combo:
                self._usage[combo]["count"] += 1
                self._acquire_probe_if_needed(combo[1])
                self._advance()
                return combo
            return None, STRONG_MODELS[0] # fallback if all exhausted

    def has_recoverable_strong(self) -> bool:
        """Return True if at least one STRONG_MODELS (key, model) pair is either active
        or in a temporary (non-permanent) 429/503 cooldown."""
        with self._lock:
            self._reset_daily_counts()
            for combo in self._strong_combinations:
                u = self._usage.get(combo)
                if u and not u.get("permanent"):
                    return True
            return False

    def mark_success(self, model: str, key: str | None = None):
        """Reset consecutive 503 streak & release single-flight probe lease when a model responds normally."""
        with self._lock:
            self._model_503_streak[model] = 0
            self._model_had_503.discard(model)
            self._model_probe_until.pop(model, None)
            if key:
                self._model_succeeded_keys.setdefault(model, set()).add(key)
            else:
                self._model_succeeded_keys.setdefault(model, set()).add("_any_")

    def mark_model_overloaded(self, model: str, cooldown_seconds: int = 180):
        """Cool down an overloaded (503) model across concurrent workers and arm single-flight probing.
        For the primary 20-key model (`STRONG_MODELS[0]`), require 2 consecutive 503s and use a shorter
        45s cooldown so a single transient blip never forces fallback to weaker/older models."""
        with self._lock:
            is_primary = bool(STRONG_MODELS and model == STRONG_MODELS[0])
            if is_primary:
                streak = self._model_503_streak.get(model, 0) + 1
                if streak < 2:
                    self._model_503_streak[model] = streak
                    return
                eff_cd = min(cooldown_seconds, 45)
            else:
                eff_cd = cooldown_seconds
            self._model_cooldown_until[model] = time.time() + eff_cd
            self._model_503_streak[model] = 0
            self._model_had_503.add(model)
            self._model_probe_until.pop(model, None)

    def mark_rate_limited(self, key: str, model: str, err_text: str = ""):
        """استدعِ هذا عند استقبال 429 أو 503.
        - إذا كان الخطأ نفاد الحصة اليومية (PerDay / RPD) يعطّل هذه التركيبة لبقية اليوم
          حتى لا يُهدر وقت الاستخراج بإعادة المحاولة كل 60 ثانية.
        - غير ذلك (RPM / 503 مؤقت) يتخطاها لمدة 60 ثانية فقط."""
        with self._lock:
            combo = (key, model)
            if combo in self._usage:
                self._usage[combo]["exhausted"] = True
                self._usage[combo]["exhausted_at"] = time.time()
                if err_text and is_daily_quota_error(err_text):
                    self._usage[combo]["permanent"] = True

    def mark_zero_quota(self, key: str, model: str):
        """Permanently disable ONLY this restricted (key, model) pair for the day when
        Gemini reports quota_limit_value=0 / limit: 0 — NEVER ban the entire model across
        healthy working keys! If ONE specific key hits zero-quota on >=2 models, disable
        THAT restricted key across all models so healthy keys stay 100% active."""
        with self._lock:
            now = time.time()
            combo = (key, model)
            if combo in self._usage:
                self._usage[combo]["exhausted"] = True
                self._usage[combo]["exhausted_at"] = now
                self._usage[combo]["permanent"] = True
            seen_models = self._key_zero_quota_models.setdefault(key, set())
            seen_models.add(model)
            if len(seen_models) >= 2:
                # This specific API key has zero free-tier quota across multiple models ->
                # disable THIS key only (never touch other healthy keys!).
                for c, u in self._usage.items():
                    if c[0] == key:
                        u["exhausted"] = True
                        u["exhausted_at"] = now
                        u["permanent"] = True

    def mark_key_invalid(self, key: str):
        """Permanently disable an invalid/revoked API key across ALL models for this session
        without touching any other healthy keys."""
        if not key:
            return
        with self._lock:
            now = time.time()
            for combo, u in self._usage.items():
                if combo[0] == key:
                    u["exhausted"] = True
                    u["exhausted_at"] = now
                    u["permanent"] = True

    def mark_model_unavailable(self, model: str, key: str | None = None):
        """Disable (key, model) per-key on 404.
        NEVER disable a model globally just because a subset of keys (e.g. new Google AI
        Studio accounts where gemini-2.5-flash returns 404) cannot access it — only ban
        the entire model globally when key is None OR ALL keys in the pool returned 404."""
        with self._lock:
            now = time.time()
            if key:
                combo = (key, model)
                if combo in self._usage:
                    self._usage[combo]["exhausted"] = True
                    self._usage[combo]["exhausted_at"] = now
                    self._usage[combo]["permanent"] = True
                seen = self._model_404_keys.setdefault(model, set())
                seen.add(key)
                # Only ban globally if EVERY key in the pool returned 404 AND zero keys succeeded!
                if len(seen) < len(self._keys) or self._model_succeeded_keys.get(model):
                    return
            for combo, u in self._usage.items():
                if combo[1] == model:
                    u["exhausted"] = True
                    u["exhausted_at"] = now
                    u["permanent"] = True

    def mark_exhausted(self, key: str, model: str):
        """علّم تركيبة باعتبارها منتهية يدوياً."""
        self.mark_rate_limited(key, model)

    def status(self) -> List[dict]:
        """ملخص حالة كل التركيبات."""
        with self._lock:
            self._reset_daily_counts()
            active_combo = self._active_combo()
            res = []
            for combo in self._combinations:
                k, m = combo
                u = self._usage[combo]
                limit = MODEL_DAILY_LIMITS.get(m, MODEL_DAILY_LIMITS["default"])
                res.append({
                    "key_hint":  f"...{k[-8:]}",
                    "model":     m,
                    "requests":  u["count"],
                    "limit":     limit,
                    "remaining": max(limit - u["count"], 0),
                    "exhausted": u["exhausted"],
                    "active":    (combo == active_combo),
                })
            return res

    def total_remaining(self) -> int:
        """مجموع الطلبات المتبقية لكل التركيبات."""
        with self._lock:
            self._reset_daily_counts()
            total = 0
            for combo in self._combinations:
                k, m = combo
                if not self._usage[combo]["exhausted"]:
                    limit = MODEL_DAILY_LIMITS.get(m, MODEL_DAILY_LIMITS["default"])
                    total += max(limit - self._usage[combo]["count"], 0)
            return total

    def key_count(self) -> int:
        return len(self._keys)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _is_model_blocked(self, m: str, now: float) -> bool:
        """True if model is in 503 cooldown OR currently being probed by another concurrent worker."""
        if self._model_cooldown_until.get(m, 0.0) > now:
            return True
        if self._model_probe_until.get(m, 0.0) > now:
            return True
        return False

    def _acquire_probe_if_needed(self, m: str) -> None:
        """When a model is recovering from a 503 cooldown (or is a secondary strong model
        that previously 503'd), grant ONLY ONE worker a 25s probe lease until mark_success()."""
        if m in self._model_had_503:
            self._model_probe_until[m] = time.time() + 25.0

    def _active_combo(self) -> Optional[Tuple[str, str]]:
        """يبحث عن أول تركيبة غير منتهية. المفاتيح المعلّقة تنتهي بعد 60 ثانية تلقائياً."""
        if not self._combinations:
            return None
        now = time.time()
        for _ in range(len(self._combinations)):
            combo = self._combinations[self._index % len(self._combinations)]
            _k, m = combo
            if self._is_model_blocked(m, now):
                self._index += 1
                continue
            u = self._usage[combo]
            # Auto-recover temporary 429/503 cooldowns after 60 seconds (never recover 404 permanent models same day)
            if u["exhausted"] and not u.get("permanent") and (now - u.get("exhausted_at", 0)) > 60:
                u["exhausted"] = False
            if not u["exhausted"]:
                return combo
            self._index += 1
        return None

    def _active_strong_combo(self) -> Optional[Tuple[str, str]]:
        """Search ONLY STRONG_MODELS combinations (always preferring primary strong models
        gemini-3-flash-preview & gemini-2.5-flash whenever any healthy key is available!)."""
        if not self._strong_combinations:
            return None
        now = time.time()
        n = len(self._strong_combinations)
        # First pass: check if a primary strong model (first 2 models) has any immediately healthy combo
        # starting from current pointer (round-robin across keys) so traffic returns to fast primary
        # models as soon as their 60s RPM cooldown expires instead of lingering on 503-prone models!
        primary_models = STRONG_MODELS[:2]
        for offset in range(n):
            idx = (self._strong_index + offset) % n
            combo = self._strong_combinations[idx]
            _k, m = combo
            if m not in primary_models or self._is_model_blocked(m, now):
                continue
            u = self._usage[combo]
            if u["exhausted"] and not u.get("permanent") and (now - u.get("exhausted_at", 0)) > 60:
                u["exhausted"] = False
            if not u["exhausted"]:
                self._strong_index = idx
                return combo
        # Second pass: secondary strong fallbacks (with 503 single-flight probe guard)
        for _ in range(n):
            combo = self._strong_combinations[self._strong_index % n]
            _k, m = combo
            if self._is_model_blocked(m, now):
                self._strong_index += 1
                continue
            u = self._usage[combo]
            if u["exhausted"] and not u.get("permanent") and (now - u.get("exhausted_at", 0)) > 60:
                u["exhausted"] = False
            if not u["exhausted"]:
                return combo
            self._strong_index += 1
        return None

    def _active_lite_combo(self) -> Optional[Tuple[str, str]]:
        """Search ONLY high-RPD lite classification models (3.5-flash-lite / 3.1-flash-lite)."""
        if not self._lite_combinations:
            return None
        now = time.time()
        n = len(self._lite_combinations)
        for _ in range(n):
            combo = self._lite_combinations[self._lite_index % n]
            _k, m = combo
            if self._is_model_blocked(m, now):
                self._lite_index += 1
                continue
            u = self._usage[combo]
            if u["exhausted"] and not u.get("permanent") and (now - u.get("exhausted_at", 0)) > 60:
                u["exhausted"] = False
            if not u["exhausted"]:
                return combo
            self._lite_index += 1
        return None

    def _advance_strong(self):
        if self._strong_combinations:
            self._strong_index = (self._strong_index + 1) % len(self._strong_combinations)

    def _advance_lite(self):
        if self._lite_combinations:
            self._lite_index = (self._lite_index + 1) % len(self._lite_combinations)

    def _advance(self):
        if self._combinations:
            self._index = (self._index + 1) % len(self._combinations)

    def _reset_daily_counts(self):
        """يصفّر العداد كل يوم جديد ويُشغّل auto-exhaustion عند بلوغ الحد."""
        today = date.today()
        for combo in self._combinations:
            k, m = combo
            u = self._usage[combo]
            if u["date"] != today:
                self._usage[combo] = {"count": 0, "date": today, "exhausted": False, "exhausted_at": 0, "permanent": False}
            else:
                # Auto-mark permanently exhausted for the rest of today when daily RPD limit reached
                # so 60s temporary cooldown recovery NEVER retries an already-capped (key, model)!
                limit = MODEL_DAILY_LIMITS.get(m, MODEL_DAILY_LIMITS["default"])
                if u["count"] >= limit and (not u["exhausted"] or not u.get("permanent")):
                    u["exhausted"] = True
                    u["exhausted_at"] = time.time()
                    u["permanent"] = True


# ── تحميل المفاتيح من .env أو متغيرات البيئة ──────────────────────────────────

def _load_keys_from_env() -> List[str]:
    try:
        from dotenv import load_dotenv
        import pathlib
        env_path = pathlib.Path(__file__).resolve().parent.parent / ".env"
        load_dotenv(dotenv_path=env_path, override=False)
    except ImportError:
        pass

    multi = os.environ.get("AI_API_KEYS", "")
    if multi:
        return [k.strip() for k in multi.split(",") if k.strip()]

    numbered = []
    for i in range(1, 21):
        k = os.environ.get(f"AI_API_KEY_{i}", "")
        if k.strip():
            numbered.append(k.strip())
    if numbered:
        return numbered

    single = (os.environ.get("GOOGLE_API_KEY") or
              os.environ.get("AI_API_KEY") or "")
    return [single] if single else []

# ── Singleton ──────────────────────────────────────────────────────────────────

_manager: Optional[KeyManager] = None
_manager_lock = threading.Lock()

def get_key_manager() -> KeyManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            keys = _load_keys_from_env()
            # If no keys are provided, create a dummy key so the system doesn't crash
            if not keys:
                keys = ["NO_API_KEY_FOUND"]
            _manager = KeyManager(keys)
    return _manager

def reload_manager(keys: List[str]):
    global _manager
    with _manager_lock:
        if not keys:
            keys = ["NO_API_KEY_FOUND"]
        _manager = KeyManager(keys)

def print_status():
    mgr = get_key_manager()
    print(f"\n{'═'*80}")
    print(f"  مدير المفاتيح والنماذج — {mgr.key_count()} مفتاح | متبقي: {mgr.total_remaining()} طلب")
    print(f"{'═'*80}")
    for s in mgr.status():
        icon = "✅" if s["active"] else ("🔴" if s["exhausted"] else "⚪")
        bar  = "█" * int(s["requests"] / max(s["limit"], 1) * 20)
        bar  = bar.ljust(20, "░")
        rem  = "(منتهٍ)" if s["exhausted"] else f"متبقي: {s['remaining']}"
        m_name = s['model'][:25].ljust(25)
        print(f"  {icon} {s['key_hint']} | {m_name} | [{bar}] {s['requests']}/{s['limit']} {rem}")
    print(f"{'═'*80}\n")

