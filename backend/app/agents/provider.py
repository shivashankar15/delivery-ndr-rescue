import json
import re
from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.language import (
    SUPPORTED_LANGUAGES,
    LanguageCode,
    detect_explicit_script_or_marker_language,
    detect_language,
    detect_language_switch_request,
    reply_matches_language_script,
)
from app.agents.policy import (
    is_abusive_message,
    is_discount_or_refund_request,
    is_stop_message,
    parse_explicit_date_from_text,
    reply_claims_tms_completion,
    reply_violates_no_promise_policy,
)
from app.core.config import get_settings
from app.core.logging import get_logger, scrub_pii_text
from app.core.time import valid_reattempt_dates_ist
from app.models.conversation import ConversationState

logger = get_logger(__name__)

IntentType = Literal[
    "opt_out",
    "close_politely",
    "no_promise",
    "redirect",
    "confirm",
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "language_switch",
    "greeting",
    "unknown",
]


class NluContext(BaseModel):
    customer_text: str
    conversation_state: str
    reason_code: str
    courier_remark: str = ""
    attempt_no: int = 1
    payment_mode: str = "COD"
    cod_amount: int = 0
    brand: str = ""
    city: str = ""
    preferred_language: str | None = None
    previous_messages: list[dict[str, str]] = Field(default_factory=list)
    draft_action: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)


class NluSlots(BaseModel):
    day_offset: int | None = None
    requested_date_iso: str | None = None
    requested_sunday: bool = False
    requested_out_of_window: bool = False
    slot: Literal["morning", "afternoon", "evening"] | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    reason: str | None = None


class NluTurnOutput(BaseModel):
    detected_language: LanguageCode = "en"
    target_language: LanguageCode | None = None
    intent: IntentType = "unknown"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    slots: NluSlots = Field(default_factory=NluSlots)
    missing_fields: list[str] = Field(default_factory=list)
    requires_confirmation: bool = True
    reply_text: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0


_OFFTOPIC_MARKERS = (
    "cricket",
    "match",
    "score",
    "recommend a good phone",
    "accha phone",
    "मैच",
    "மேட்ச்",
)
_CONFIRM_MARKERS = (
    "yes",
    "yes please",
    "correct",
    "confirm",
    "confirmed",
    "sure",
    "go ahead",
    "haan",
    "han",
    "sahi hai",
    "ok",
    "okay",
    "aam",
    "aama",
    "sari",
    "seri",
    "haudu",
    "houdu",
    "howdu",
    "khandita",
    "हाँ",
    "हां",
    "सही है",
    "ठीक है",
    "जी हाँ",
    "ஆம்",
    "சரி",
    "உறுதி",
    "ಹೌದು",
    "ಸರಿ",
    "ಖಂಡಿತ",
    "ದೃಢೀಕರಿಸಿ",
)
_PREPAID_MARKERS = (
    "upi",
    "online",
    "prepaid",
    "pay link",
    "payment link",
    "online la",
    "online nalli",
    "online alli",
    "payment link kalisi",
    "ऑनलाइन भुगतान",
    "यूपीआई",
    "पेमेंट लिंक",
    "ஆன்லைனில்",
    "யுபிஐ",
    "கட்டண இணைப்பு",
    "ಆನ್‌ಲೈನ್",
    "ಆನ್ಲೈನ್",
    "ಯುಪಿಐ",
    "ಪಾವತಿ ಲಿಂಕ್",
    "ಪ್ರೀಪೇಯ್ಡ್",
)
_RTO_MARKERS = (
    "never ordered",
    "cancel",
    "return it",
    "return order",
    "don't want",
    "dont want",
    "nahi chahiye",
    "order hi nahi",
    "wapas le jao",
    "vendam",
    "venam",
    "beda",
    "bedaa",
    "cancel maadi",
    "wapas kalisi",
    "रद्द",
    "वापस ले जाइए",
    "ऑर्डर नहीं किया",
    "नहीं चाहिए",
    "ரத்து",
    "ஆர்டர் செய்யவில்லை",
    "திருப்பி",
    "வேண்டாம்",
    "ರದ್ದು",
    "ವಾಪಸ್",
    "ಬೇಡ",
    "ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ",
    "ಹಿಂದಿರುಗಿಸಿ",
)
_ADDRESS_KEYWORDS = (
    "address",
    "house",
    "flat",
    "plot",
    "landmark",
    "pincode",
    "pin ",
    "mugavari",
    "vilasa",
    "पता",
    "पिनकोड",
    "முகவரி",
    "பின்கோடு",
    "ವಿಳಾಸ",
    "ಮನೆ",
    "ಪಿನ್‌ಕೋಡ್",
    "ಪಿನ್ಕೋಡ್",
)
_GREETING_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|hii+|good\s+(?:morning|afternoon|evening)|"
    r"namaste|namaskara|namaskar|vanakkam|vanakam|"
    r"ನಮಸ್ಕಾರ|வணக்கம்|नमस्ते|नमस्कार)"
    r"(?:\s+(?:there|team|sir|madam|ji))?\s*[!?.]*\s*$",
    re.IGNORECASE,
)


def _has_marker(text: str, lower: str, marker: str) -> bool:
    """Match ASCII keywords on word boundaries so substrings like 'han' in 'change' never misfire."""
    if marker.isascii():
        return re.search(rf"(?<!\w){re.escape(marker)}(?!\w)", lower) is not None
    return marker in text


def _has_explicit_ndr_signal(ctx: NluContext, text: str, lower: str) -> bool:
    """Check if the message also contains an explicit NDR action/slot/confirmation beyond a language switch."""
    if any(m in lower or m in text for m in _PREPAID_MARKERS):
        return True
    if any(m in lower or m in text for m in _RTO_MARKERS):
        return True
    if any(k in lower or k in text for k in _ADDRESS_KEYWORDS):
        return True
    explicit_date, date_err = parse_explicit_date_from_text(text)
    if (
        explicit_date is not None
        or date_err is not None
        or _extract_day_offset(lower, text) is not None
        or _extract_slot(lower, text) is not None
    ):
        return True
    if (
        ctx.conversation_state
        in {
            ConversationState.AWAITING_FINAL_CONFIRMATION.value,
            ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value,
        }
        and any(_has_marker(text, lower, m) for m in _CONFIRM_MARKERS)
    ):
        return True
    return False


def parse_turn_deterministically(ctx: NluContext) -> NluTurnOutput:
    """
    Context-aware deterministic NLU parser using state, draft slots,
    previous messages, and NDR reason code.
    """
    text = ctx.customer_text
    lang = detect_language(text, fallback=ctx.preferred_language)
    lower = text.lower().strip()

    # 1. Deterministic safety & policy fast paths
    if is_stop_message(text):
        return NluTurnOutput(detected_language=lang, intent="opt_out", requires_confirmation=False)

    if is_abusive_message(text):
        return NluTurnOutput(
            detected_language=lang, intent="close_politely", requires_confirmation=False
        )

    if is_discount_or_refund_request(text):
        return NluTurnOutput(
            detected_language=lang, intent="no_promise", requires_confirmation=False
        )

    if any(m in lower or m in text for m in _OFFTOPIC_MARKERS):
        return NluTurnOutput(detected_language=lang, intent="redirect", requires_confirmation=False)

    # 2. Explicit language-switch command (must run before confirmation/slot/landmark capture)
    switch_lang = detect_language_switch_request(text)
    if switch_lang is not None:
        lang = switch_lang
        if not _has_explicit_ndr_signal(ctx, text, lower):
            return NluTurnOutput(
                detected_language=lang,
                target_language=lang,
                intent="language_switch",
                confidence=1.0,
                requires_confirmation=False,
            )

    # 3. Pure greeting check (must run before slot extraction so "good morning" isn't a slot)
    if _GREETING_RE.match(text):
        return NluTurnOutput(
            detected_language=lang,
            intent="greeting",
            confidence=0.95,
            requires_confirmation=False,
        )

    # 4. Confirmation check when awaiting final or payment confirmation (unless switching/modifying flow)
    _switch_markers = ("change", "instead", "actually", "address", "pincode", "cancel", "rto")
    is_modifying = any(_has_marker(text, lower, m) for m in _switch_markers)
    if (
        not is_modifying
        and ctx.conversation_state
        in {
            ConversationState.AWAITING_FINAL_CONFIRMATION.value,
            ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value,
        }
        and any(_has_marker(text, lower, m) for m in _CONFIRM_MARKERS)
    ):
        return NluTurnOutput(detected_language=lang, intent="confirm", requires_confirmation=False)

    # 5. Prepaid / RTO explicit intents
    if any(m in lower or m in text for m in _PREPAID_MARKERS):
        return NluTurnOutput(detected_language=lang, intent="prepaid")

    if any(m in lower or m in text for m in _RTO_MARKERS):
        return NluTurnOutput(
            detected_language=lang,
            intent="rto",
            slots=NluSlots(reason="Customer refused or requested return/cancellation"),
        )

    # 6. State-driven slot collection for partially collected flows
    if ctx.conversation_state == ConversationState.COLLECTING_LANDMARK.value:
        cleaned_landmark = re.sub(
            r"^(?:near|landmark|opposite|opp|ಹತ್ತಿರ|ಸಮೀಪ|அருகில்|के\s*पास)\s+",
            "",
            text.strip(),
            flags=re.I,
        )
        if cleaned_landmark:
            return NluTurnOutput(
                detected_language=lang,
                intent="address_update",
                slots=NluSlots(landmark=cleaned_landmark),
            )

    pin_match = re.search(r"\b(\d{5,6})\b", text)
    if (
        ctx.conversation_state == ConversationState.COLLECTING_ADDRESS.value
        or ctx.draft_action.get("action") == "address_update"
    ):
        line1, landmark, pincode = _extract_address_parts(text)
        if pincode and not line1 and not landmark:
            return NluTurnOutput(
                detected_language=lang,
                intent="address_update",
                slots=NluSlots(pincode=pincode),
            )
        if line1 or landmark or pincode:
            return NluTurnOutput(
                detected_language=lang,
                intent="address_update",
                slots=NluSlots(line1=line1, landmark=landmark, pincode=pincode),
            )

    if any(k in lower or k in text for k in _ADDRESS_KEYWORDS):
        line1, landmark, pincode = _extract_address_parts(text)
        if not line1 and not landmark and ctx.reason_code == "ADDRESS_ISSUE":
            # Bare house/street reply without delimiter
            stripped = text.strip()
            if len(stripped) > 4 and not pin_match:
                line1 = stripped
        return NluTurnOutput(
            detected_language=lang,
            intent="address_update",
            slots=NluSlots(line1=line1, landmark=landmark, pincode=pincode),
        )

    # 7. Reattempt date / slot extraction (including explicit Sunday & out-of-window checks)
    explicit_date, date_err = parse_explicit_date_from_text(text)
    day_offset = _extract_day_offset(lower, text)
    slot = _extract_slot(lower, text)

    if explicit_date is not None or date_err is not None or day_offset is not None or slot is not None:
        return NluTurnOutput(
            detected_language=lang,
            intent="reattempt",
            slots=NluSlots(
                day_offset=day_offset,
                requested_date_iso=explicit_date.isoformat() if explicit_date else None,
                requested_sunday=(date_err == "SUNDAY"),
                requested_out_of_window=(date_err in {"BEYOND_3_DAYS", "PAST_DATE"}),
                slot=slot,
            ),
        )

    return NluTurnOutput(detected_language=lang, intent="unknown", confidence=0.3)


def _extract_day_offset(lower: str, raw: str) -> int | None:
    if (
        "day after tomorrow" in lower
        or "parso" in lower
        or "marunaal" in lower
        or "naaliddu" in lower
        or "naliddu" in lower
        or "परसों" in raw
        or "நாளை மறுநாள்" in raw
        or "ನಾಳಿದ್ದು" in raw
    ):
        return 2
    if (
        "tomorrow" in lower
        or re.search(r"\bkal\b", lower)
        or re.search(r"\bnaa?lai\b", lower)
        or re.search(r"\bnaa?le\b", lower)
        or "कल" in raw
        or "நாளை" in raw
        or "ನಾಳೆ" in raw
    ):
        return 1
    if (
        "today" in lower
        or re.search(r"\baaj\b", lower)
        or re.search(r"\bivattu\b", lower)
        or re.search(r"\bindru\b", lower)
        or "आज" in raw
        or "இன்று" in raw
        or "ಇವತ್ತು" in raw
        or "ಇಂದು" in raw
    ):
        return 0
    return None


def _extract_slot(lower: str, raw: str) -> Literal["morning", "afternoon", "evening"] | None:
    if any(
        k in lower or k in raw
        for k in ("morning", "subah", "kaalai", "kalai", "beligge", "सुबह", "காலை", "ಬೆಳಿಗ್ಗೆ", "ಬೆಳಗ್ಗೆ")
    ):
        return "morning"
    if any(
        k in lower or k in raw
        for k in (
            "afternoon",
            "dopahar",
            "madhiyam",
            "madiyam",
            "madhyana",
            "madhyahna",
            "दोपहर",
            "மதியம்",
            "ಮಧ್ಯಾಹ್ನ",
        )
    ):
        return "afternoon"
    if any(
        k in lower or k in raw
        for k in ("evening", "shaam", "sham", "maalai", "malai", "sanje", "शाम", "மாலை", "ಸಂಜೆ")
    ):
        return "evening"
    return None


def _extract_address_parts(text: str) -> tuple[str | None, str | None, str | None]:
    pin_match = re.search(r"\b(\d{5,6})\b", text)
    pincode = pin_match.group(1) if pin_match else None

    cleaned = re.sub(
        r"^(?:the address is wrong\.?\s*it is|house no is missing\.?\s*full address:|"
        r"address galat hai\.?|ghar ka number missing tha\.?|mugavari thappu\.?|"
        r"vilasa tappu\.?|ಪता गलत है।?|पता गलत है।?|முகவரி தவறு\.?|ವಿಳಾಸ ತಪ್ಪಾಗಿದೆ\.?)\s*",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )

    landmark: str | None = None
    line1: str | None = None

    near_match = re.search(
        r"^(?P<line1>.+?),\s*(?:near|landmark|hattira)\s+(?P<landmark>[^,]+?)(?:,\s*(?:pincode|pin|பின்கோடு|पिनकोड|ಪಿನ್‌ಕೋಡ್|ಪಿನ್ಕೋಡ್)?\s*\d{5,6}.*)?$",
        cleaned,
        flags=re.IGNORECASE,
    )
    ke_paas_match = re.search(
        r"^(?P<line1>.+?),\s*(?P<landmark>[^,]+?)\s+(?:ke paas|के पास|அருகில்|ಹತ್ತಿರ|ಸಮೀಪ|ಪಕ್ಕದಲ್ಲಿ)(?:,\s*(?:pincode|pin|பின்கோடு|पिनकोड|ಪಿನ್‌ಕೋಡ್|ಪಿನ್ಕೋಡ್)?\s*\d{5,6}.*)?$",
        cleaned,
        flags=re.IGNORECASE,
    )

    if near_match:
        line1 = near_match.group("line1").strip()
        landmark = near_match.group("landmark").strip()
    elif ke_paas_match:
        line1 = ke_paas_match.group("line1").strip()
        landmark = ke_paas_match.group("landmark").strip()
    else:
        # Check if user gave line1 + pincode without landmark
        without_pin = re.sub(
            r",?\s*(?:pincode|pin|பின்கோடு|पिनकोड|ಪಿನ್‌ಕೋಡ್|ಪಿನ್ಕೋಡ್)?\s*\b\d{5,6}\b.*$",
            "",
            cleaned,
            flags=re.I,
        ).strip(" ,.")
        if without_pin and not re.fullmatch(
            r"(?:sorry|माफ़ कीजिए|மன்னிக்கவும்|ಕ್ಷಮಿಸಿ)", without_pin, flags=re.I
        ):
            if any(
                tok in without_pin.lower()
                for tok in (
                    "flat",
                    "house",
                    "plot",
                    "road",
                    "street",
                    "sector",
                    "cross",
                    "main",
                    "layout",
                    "nagar",
                    "colony",
                    "apt",
                    "apartments",
                )
            ) or re.search(r"\d", without_pin):
                line1 = without_pin

    return line1, landmark, pincode


class BaseNluProvider(ABC):
    @abstractmethod
    async def analyze_turn(self, ctx: NluContext) -> NluTurnOutput:
        """Analyze a customer turn using full conversation context and return structured JSON."""


class DeterministicNluProvider(BaseNluProvider):
    async def analyze_turn(self, ctx: NluContext) -> NluTurnOutput:
        return parse_turn_deterministically(ctx)


class GeminiNluProvider(BaseNluProvider):
    """
    Gemini structured-JSON NLU provider with deterministic safety pre-checks,
    language-switch & persistence enforcement, PII-scrubbed prompts, and policy-checked outputs.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self._fallback = DeterministicNluProvider()

    async def analyze_turn(self, ctx: NluContext) -> NluTurnOutput:
        det = await self._fallback.analyze_turn(ctx)
        # Always obey deterministic safety gates (STOP, abuse, discount/refund) or when Gemini key is absent
        if det.intent in {"opt_out", "close_politely", "no_promise"} or not self.settings.gemini_api_key:
            return det
        if (
            det.intent in {"reattempt", "address_update", "prepaid", "rto", "confirm", "redirect"}
            and det.confidence >= 0.9
        ):
            return det

        scrubbed_text = scrub_pii_text(ctx.customer_text)
        scrubbed_history = [
            {"sender": m["sender"], "text": scrub_pii_text(m["text"])[:250]}
            for m in ctx.previous_messages[-6:]
        ]
        last_ai = next(
            (m["text"] for m in reversed(scrubbed_history) if m["sender"] == "AI"),
            "",
        )
        valid_dates = [d.isoformat() for d in valid_reattempt_dates_ist()]
        active_lang = det.detected_language if det.intent == "language_switch" else (ctx.preferred_language or det.detected_language)

        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self.settings.gemini_api_key)
            prompt = (
                "You are an NLU & response planner for an Indian D2C logistics NDR chat.\n"
                "NEVER include customer PII; NEVER promise refunds, discounts, or free delivery.\n"
                "NEVER claim a delivery re-attempt, address update, payment link, or cancellation has been saved/scheduled/confirmed in our system.\n"
                "Supported languages: 'en' (English), 'hi' (Hindi in Devanagari), 'hinglish' (Roman Hindi), 'ta' (Tamil in Tamil script), 'kn' (Kannada in Kannada script).\n"
                f"Context:\n"
                f"- current_conversation_language: {active_lang}\n"
                f"- conversation_state: {ctx.conversation_state}\n"
                f"- ndr_reason: {ctx.reason_code} ({ctx.courier_remark})\n"
                f"- payment_mode: {ctx.payment_mode}, cod_amount: {ctx.cod_amount}, brand: {ctx.brand}\n"
                f"- draft_action: {json.dumps(ctx.draft_action, ensure_ascii=False)}\n"
                f"- missing_fields: {ctx.missing_fields}\n"
                f"- valid_ist_reattempt_dates: {valid_dates}\n"
                f"- previous_messages: {json.dumps(scrubbed_history, ensure_ascii=False)}\n"
                f"- last_assistant_message: {json.dumps(last_ai, ensure_ascii=False)}\n"
                f"- latest_customer_message: {scrubbed_text}\n"
                "Rules:\n"
                "1. If customer explicitly asks to switch/continue in a language, set intent='language_switch', detected_language and target_language to that language code, and write a natural reply_text in that target language acknowledging the switch AND continuing the pending NDR question.\n"
                "2. If customer sends a greeting ('hi', 'hello', 'namaskara', 'vanakkam', etc.), set intent='greeting', KEEP detected_language as current_conversation_language, and write a warm, non-repetitive reply_text in current_conversation_language continuing the pending NDR question.\n"
                "3. Otherwise KEEP detected_language as current_conversation_language unless the customer explicitly switches language or writes in a different native script. Do NOT flip back to 'en' for short ASCII messages like 'hi', 'yes', 'ok', or 'tomorrow'.\n"
                "4. NEVER repeat last_assistant_message verbatim.\n"
                "Return strict JSON matching the schema."
            )
            response = await client.aio.models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=NluTurnOutput,
                    temperature=0.0,
                ),
            )
            parsed = NluTurnOutput.model_validate(json.loads(response.text))

            # Deterministic overrides for explicit language-switch commands & language persistence
            if det.intent == "language_switch":
                parsed.intent = "language_switch"
                parsed.detected_language = det.detected_language
                parsed.target_language = det.target_language or det.detected_language
            elif det.intent == "greeting" and parsed.intent == "unknown":
                parsed.intent = "greeting"

            if parsed.intent != "language_switch" and ctx.preferred_language in SUPPORTED_LANGUAGES:
                explicit_marker_lang = detect_explicit_script_or_marker_language(ctx.customer_text)
                if (
                    parsed.detected_language != ctx.preferred_language
                    and explicit_marker_lang != parsed.detected_language
                ):
                    parsed.detected_language = ctx.preferred_language  # type: ignore[assignment]

            effective_lang: LanguageCode = (
                parsed.target_language or parsed.detected_language
                if parsed.intent == "language_switch"
                else parsed.detected_language
            )
            if parsed.reply_text:
                if (
                    reply_violates_no_promise_policy(parsed.reply_text)
                    or reply_claims_tms_completion(parsed.reply_text)
                    or not reply_matches_language_script(parsed.reply_text, effective_lang)
                    or (last_ai and parsed.reply_text.strip() == last_ai.strip())
                ):
                    parsed.reply_text = None

            usage: Any = getattr(response, "usage_metadata", None)
            if usage:
                parsed.tokens_in = int(getattr(usage, "prompt_token_count", 0) or 0)
                parsed.tokens_out = int(getattr(usage, "candidates_token_count", 0) or 0)
            return parsed
        except Exception as exc:
            logger.warning(
                "Gemini NLU call failed; using deterministic fallback",
                extra={"extra_fields": {"error_type": type(exc).__name__}},
            )
            return det


def get_nlu_provider() -> BaseNluProvider:
    settings = get_settings()
    if settings.llm_provider == "gemini" and settings.gemini_api_key:
        return GeminiNluProvider()
    return DeterministicNluProvider()
