import json
import re
from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.language import LanguageCode, detect_language
from app.agents.policy import (
    is_abusive_message,
    is_discount_or_refund_request,
    is_stop_message,
    parse_explicit_date_from_text,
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
    "correct",
    "confirm",
    "haan",
    "han",
    "sahi hai",
    "ok",
    "okay",
    "aam",
    "aama",
    "sari",
    "seri",
    "हाँ",
    "सही है",
    "ஆம்",
    "சரி",
)
_PREPAID_MARKERS = (
    "upi",
    "online",
    "prepaid",
    "pay link",
    "payment link",
    "online la",
    "ऑनलाइन भुगतान",
    "ஆன்லைனில்",
)
_RTO_MARKERS = (
    "never ordered",
    "cancel",
    "return it",
    "don't want",
    "dont want",
    "nahi chahiye",
    "order hi nahi",
    "wapas le jao",
    "vendam",
    "venam",
    "रद्द",
    "वापस ले जाइए",
    "ऑर्डर नहीं किया",
    "ரத்து",
    "ஆர்டர் செய்யவில்லை",
    "திருப்பி",
)


def _has_marker(text: str, lower: str, marker: str) -> bool:
    """Match ASCII keywords on word boundaries so substrings like 'han' in 'change' never misfire."""
    if marker.isascii():
        return re.search(rf"(?<!\w){re.escape(marker)}(?!\w)", lower) is not None
    return marker in text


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

    # 2. Confirmation check when awaiting final or payment confirmation (unless switching/modifying flow)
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

    # 3. Prepaid / RTO explicit intents
    if any(m in lower or m in text for m in _PREPAID_MARKERS):
        return NluTurnOutput(detected_language=lang, intent="prepaid")

    if any(m in lower or m in text for m in _RTO_MARKERS):
        return NluTurnOutput(
            detected_language=lang,
            intent="rto",
            slots=NluSlots(reason="Customer refused or requested return/cancellation"),
        )

    # 4. State-driven slot collection for partially collected flows
    if ctx.conversation_state == ConversationState.COLLECTING_LANDMARK.value:
        cleaned_landmark = re.sub(r"^(?:near|landmark|opposite|opp)\s+", "", text.strip(), flags=re.I)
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

    if any(
        k in lower or k in text
        for k in (
            "address",
            "house",
            "flat",
            "plot",
            "landmark",
            "pincode",
            "pin ",
            "mugavari",
            "पता",
            "पिनकोड",
            "முகவரி",
            "பின்கோடு",
        )
    ):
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

    # 5. Reattempt date / slot extraction (including explicit Sunday & out-of-window checks)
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
        or "परसों" in raw
        or "நாளை மறுநாள்" in raw
    ):
        return 2
    if (
        "tomorrow" in lower
        or re.search(r"\bkal\b", lower)
        or re.search(r"\bnaa?lai\b", lower)
        or "कल" in raw
        or "நாளை" in raw
    ):
        return 1
    if "today" in lower or re.search(r"\baaj\b", lower) or "आज" in raw or "இன்று" in raw:
        return 0
    return None


def _extract_slot(lower: str, raw: str) -> Literal["morning", "afternoon", "evening"] | None:
    if any(k in lower or k in raw for k in ("morning", "subah", "kaalai", "kalai", "सुबह", "காலை")):
        return "morning"
    if any(
        k in lower or k in raw for k in ("afternoon", "dopahar", "madhiyam", "madiyam", "दोपहर", "மதியம்")
    ):
        return "afternoon"
    if any(
        k in lower or k in raw for k in ("evening", "shaam", "sham", "maalai", "malai", "शाम", "மாலை")
    ):
        return "evening"
    return None


def _extract_address_parts(text: str) -> tuple[str | None, str | None, str | None]:
    pin_match = re.search(r"\b(\d{5,6})\b", text)
    pincode = pin_match.group(1) if pin_match else None

    cleaned = re.sub(
        r"^(?:the address is wrong\.?\s*it is|house no is missing\.?\s*full address:|"
        r"address galat hai\.?|ghar ka number missing tha\.?|mugavari thappu\.?|"
        r"पता गलत है।?|முகவரி தவறு\.?)\s*",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )

    landmark: str | None = None
    line1: str | None = None

    near_match = re.search(
        r"^(?P<line1>.+?),\s*(?:near|landmark)\s+(?P<landmark>[^,]+?)(?:,\s*(?:pincode|pin|பின்கோடு|पिनकोड)?\s*\d{5,6}.*)?$",
        cleaned,
        flags=re.IGNORECASE,
    )
    ke_paas_match = re.search(
        r"^(?P<line1>.+?),\s*(?P<landmark>[^,]+?)\s+(?:ke paas|के पास|அருகில்)(?:,\s*(?:pincode|pin|பின்கோடு|पिनकोड)?\s*\d{5,6}.*)?$",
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
        without_pin = re.sub(r",?\s*(?:pincode|pin|பின்கோடு|पिनकोड)?\s*\b\d{5,6}\b.*$", "", cleaned, flags=re.I).strip(" ,.")
        if without_pin and not re.fullmatch(r"(?:sorry|माफ़ कीजिए|மன்னிக்கவும்)", without_pin, flags=re.I):
            if any(tok in without_pin.lower() for tok in ("flat", "house", "plot", "road", "street", "sector", "cross", "nagar", "colony", "apt", "apartments")) or re.search(r"\d", without_pin):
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
    PII-scrubbed prompts, and policy-checked output validation.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self._fallback = DeterministicNluProvider()

    async def analyze_turn(self, ctx: NluContext) -> NluTurnOutput:
        det = await self._fallback.analyze_turn(ctx)
        # Always obey deterministic safety gates (STOP, abuse, discount/refund) or high-confidence parses
        if det.intent in {"opt_out", "close_politely", "no_promise"} or not self.settings.gemini_api_key:
            return det
        if det.intent != "unknown" and det.confidence >= 0.9:
            return det

        scrubbed_text = scrub_pii_text(ctx.customer_text)
        scrubbed_history = [
            {"sender": m["sender"], "text": scrub_pii_text(m["text"])[:250]}
            for m in ctx.previous_messages[-6:]
        ]
        valid_dates = [d.isoformat() for d in valid_reattempt_dates_ist()]

        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self.settings.gemini_api_key)
            prompt = (
                "You are an NLU & response planner for an Indian D2C logistics NDR chat.\n"
                "NEVER include customer PII; NEVER promise refunds, discounts, or free delivery.\n"
                f"Context:\n"
                f"- conversation_state: {ctx.conversation_state}\n"
                f"- ndr_reason: {ctx.reason_code} ({ctx.courier_remark})\n"
                f"- payment_mode: {ctx.payment_mode}, cod_amount: {ctx.cod_amount}, brand: {ctx.brand}\n"
                f"- missing_fields: {ctx.missing_fields}\n"
                f"- valid_ist_reattempt_dates: {valid_dates}\n"
                f"- previous_messages: {json.dumps(scrubbed_history, ensure_ascii=False)}\n"
                f"- latest_customer_message: {scrubbed_text}\n"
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
            if parsed.reply_text and reply_violates_no_promise_policy(parsed.reply_text):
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
