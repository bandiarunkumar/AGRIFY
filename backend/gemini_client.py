"""
AGRIFY Gemini Service Layer
===========================

Provides structured, bilingual (English/Telugu) AI responses with:
- Anti-fabrication guards: AI never claims live weather/market/scheme data
- Timeout enforcement via ThreadPoolExecutor (SDK v2.34.0 HttpOptions bug workaround)
- Structured fallback paths for chat, farm analysis, and translation
- Clean error categorization without exposing secrets or internal details
"""
import os
import time
import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Gemini API call timeout (seconds). Kept below Gunicorn worker timeout so a
# slow or unresponsive Gemini API never exhausts all worker threads.
GEMINI_REQUEST_TIMEOUT = 25

# Single-threaded executor used to enforce the per-request timeout on the
# blocking SDK call without hanging a Gunicorn worker indefinitely.
_executor = ThreadPoolExecutor(max_workers=1)

# Supported languages
SUPPORTED_LANGS = {"en": "English", "te": "Telugu"}

# Domains the AI must NEVER claim live access to (anti-fabrication)
FORBIDDEN_LIVE_DOMAINS = {
    "weather", "forecast", "rain", "temperature", "humidity",
    "price", "mandi", "market", "soil", "npk", "scheme", "subsidy",
    "government", "eligibility", "subsidy amount",
}

try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except Exception:
    genai = None
    types = None
    HAS_GENAI = False
    logger.warning("google-genai SDK not installed; Gemini service will use safe fallback.")


def _safe_category(error: Exception) -> str:
    """Return a safe, non-secret error category for logging."""
    message = str(error).lower()
    if any(token in message for token in ("401", "403", "api key", "authentication", "unauthorized", "forbidden")):
        return "auth_error"
    if any(token in message for token in ("404", "not found", "model")):
        return "model_error"
    if any(token in message for token in ("connection", "timeout", "network", "unreachable", "dns")):
        return "network_error"
    return "provider_error"


def _has_live_data_claims(text: str) -> bool:
    """Detect if the AI response improperly claims access to live data."""
    lowered = text.lower()
    live_indicators = [
        "current price", "live price", "today's price", "current mandi",
        "live weather", "current weather", "today's weather", "live forecast",
        "current soil", "live soil", "real-time npk", "real-time market",
        "government scheme", "eligible for", "subsidy amount",
    ]
    return any(indicator in lowered for indicator in live_indicators)


class GeminiService:
    """
    Service layer for Google GenAI integration.

    Provides:
      - generate_response(message, lang, domain, system_prompt) -> (text, source)
      - generate_agricultural_response(message, lang, system_prompt) -> (text, source)  [backward compat]
      - is_available() -> bool
    """

    def __init__(self):
        self.api_key = os.getenv("GEMINI_API_KEY")
        self.model = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
        self.client = None
        self._init_error = None

        if not HAS_GENAI:
            self._init_error = "sdk_missing"
            return

        if not self.api_key:
            self._init_error = "api_key_missing"
            logger.warning(
                "GEMINI_API_KEY is not configured; Gemini service will use safe fallback."
            )
            return

        try:
            # The API key is passed to the SDK but never logged.
            # Do NOT set timeout in HttpOptions (SDK v2.34.0 bug causes
            # immediate ConnectTimeout). Timeout is enforced per-request via
            # ThreadPoolExecutor in generate_response().
            self.client = genai.Client(api_key=self.api_key)
        except Exception as e:
            self._init_error = _safe_category(e)
            logger.warning(
                "Failed to initialize Gemini client (%s); using safe fallback.",
                self._init_error,
            )
            self.client = None

    def is_available(self) -> bool:
        """Return True if the Gemini client is initialized and ready."""
        return self.client is not None

    def _build_system_prompt(self, lang: str, domain: str = "general") -> str:
        """Build a system prompt with anti-fabrication guards and bilingual support."""
        lang_instruction = {
            "en": "Respond in English.",
            "te": "Respond in Telugu (తెలుగు) script. Use natural, simple Telugu.",
        }.get(lang, "Respond in English.")

        base_rules = (
            "You are AGRIFY Copilot, an agricultural AI assistant for Indian farmers. "
            f"{lang_instruction} "
            "CRITICAL RULES - Never violate these:\n"
            "1. NEVER claim to have live weather, live soil, live mandi/market prices, "
            "or live government scheme data unless explicitly provided in this conversation.\n"
            "2. NEVER invent crop diagnoses, pesticide/fertilizer dosages, mixing instructions, "
            "or waiting periods. Direct users to local KVK/agriculture officer and product labels.\n"
            "3. NEVER fabricate specific prices, dates, or eligibility for government schemes.\n"
            "4. Distinguish verified user-provided data from estimates and general knowledge.\n"
            "5. For crop disease, fertilizer, pesticide, or veterinary questions, ask for missing "
            "context (crop, growth stage, location, symptoms, soil-test results) before advising.\n"
            "6. Be practical, concise, and transparent about uncertainty.\n"
            "7. Keep responses under 150 words when possible; use bullet points for key actions.\n"
            "8. Always include uncertainty language for agricultural advice."
        )

        domain_specific = {
            "chat": "Answer general agricultural questions helpfully and safely.",
            "farm_analyze": "Review the provided farm data (location, weather, soil, season) "
                            "and give ranked crop recommendations with clear reasoning and uncertainty.",
            "translate": "Translate the provided text accurately, preserving agricultural "
                         "terminology and tone.",
        }.get(domain, "Answer helpfully.")

        return f"{base_rules}\n\n{domain_specific}\n\nRequested language: {lang}"

    def _call_gemini(self, prompt_text: str):
        """Blocking SDK call executed in a worker thread."""
        resp = self.client.models.generate_content(
            model=self.model,
            contents=prompt_text,
            config=types.GenerateContentConfig(
                temperature=0.3,
                max_output_tokens=350,
            ) if types else None,
        )
        return resp

    def generate_response(
        self,
        message: str,
        lang: str = "en",
        domain: str = "general",
        system_prompt: Optional[str] = None,
    ) -> Tuple[Optional[str], str]:
        """
        Generate an AI response with safe fallback.

        Returns (response_text, source) where source is one of:
          'gemini_ai', 'safe_fallback', 'timeout', 'auth_error', 'model_error',
          'network_error', 'provider_error', 'sdk_missing', 'api_key_missing',
          'unavailable', 'no_response'.
        """
        if not self.client:
            reason = self._init_error or "unavailable"
            logger.warning(
                "Gemini service unavailable (reason=%s); using safe fallback.", reason,
            )
            return None, reason

        if lang not in SUPPORTED_LANGS:
            lang = "en"

        prompt = system_prompt or self._build_system_prompt(lang, domain)
        full_prompt = f"{prompt}\n\nUser question: {message}"

        start = time.monotonic()
        try:
            future = _executor.submit(self._call_gemini, full_prompt)
            resp = future.result(timeout=GEMINI_REQUEST_TIMEOUT)
            duration = time.monotonic() - start
            text = getattr(resp, "text", None)
            if isinstance(text, str) and text.strip():
                # Anti-fabrication: strip any improper live-data claims
                cleaned = self._sanitize_response(text.strip())
                if _has_live_data_claims(cleaned):
                    logger.warning(
                        "Gemini response contained improper live-data claims; using safe fallback.",
                    )
                    return None, "provider_error"
                logger.info(
                    "Gemini response in %.2fs (model=%s, domain=%s, lang=%s, source=gemini_ai).",
                    duration, self.model, domain, lang,
                )
                return cleaned, "gemini_ai"
            logger.warning("Gemini returned empty text after %.2fs; using safe fallback.", duration)
            return None, "no_response"
        except FuturesTimeoutError:
            duration = time.monotonic() - start
            logger.warning(
                "Gemini timed out after %.2fs (timeout=%ss); falling back to safe response.",
                duration, GEMINI_REQUEST_TIMEOUT,
            )
            return None, "timeout"
        except Exception as e:
            duration = time.monotonic() - start
            category = _safe_category(e)
            logger.warning(
                "Gemini error after %.2fs (%s); falling back to safe response.",
                duration, category,
            )
            return None, category

    def generate_agricultural_response(
        self,
        message: str,
        lang: str = "en",
        system_prompt: Optional[str] = None,
    ) -> Tuple[Optional[str], str]:
        """
        Backward-compatible wrapper for generate_response with domain='general'.
        Used by existing /api/chat route.
        """
        return self.generate_response(
            message=message,
            lang=lang,
            domain="general",
            system_prompt=system_prompt,
        )

    def _sanitize_response(self, text: str) -> str:
        """Remove or neutralize any improper live-data claims from AI output."""
        # Replace common over-claim phrases with uncertainty language
        replacements = [
            ("the current price is", "a typical price range may be"),
            ("today's price is", "a typical price range may be"),
            ("live weather shows", "general weather patterns suggest"),
            ("current mandi price is", "mandi prices vary; check local sources"),
            ("government scheme you are eligible for is", "you may want to check eligibility for"),
        ]
        result = text
        for old, new in replacements:
            result = result.replace(old, new)
        return result


gemini_service = GeminiService()
gemini_client = gemini_service  # Backward compatibility alias
