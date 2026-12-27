import asyncio
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.language import (
    LanguageCode,
    build_initial_outreach,
    detect_language,
    localized_text,
    normalize_initial_language,
    reply_matches_language_script,
)
from app.agents.policy import reply_claims_tms_completion, reply_violates_no_promise_policy
from app.agents.provider import BaseNluProvider, NluContext, NluTurnOutput, get_nlu_provider
from app.core.logging import get_logger
from app.core.time import ist_today, utc_now, valid_reattempt_dates_ist, validate_reattempt_date_ist
from app.integrations.tms_client import TmsGatewayPort, TmsValidationError
from app.models.audit_log import AuditLog
from app.models.brand_config import BrandConfig
from app.models.conversation import Conversation, ConversationState, TERMINAL_OR_PAUSED_STATES
from app.models.message import Message
from app.models.ndr_event import NdrEvent
from app.models.opt_out import OptOut
from app.models.shipment import Shipment
from app.models.tms_write_outbox import OutboxStatus
from app.schemas.tms import TmsNdrEvent
from app.services.ndr_ingestion import NdrIngestionService
from app.services.outbox_service import OutboxService

logger = get_logger(__name__)

_INR_PER_1K_INPUT_TOKENS = Decimal("0.01")
_INR_PER_1K_OUTPUT_TOKENS = Decimal("0.04")
_CONV_LOCKS: dict[uuid.UUID, asyncio.Lock] = defaultdict(asyncio.Lock)


class ConversationNotFoundError(Exception):
    pass


class NdrNotFoundError(Exception):
    pass


class ConversationOrchestrator:
    """
    Coordinates the Phase 2 stateful NDR conversation engine across all 5 NDR flows,
    multilingual NLU, policy guardrails, customer confirmation, and TMS outbox write-backs.
    """

    def __init__(
        self,
        session: AsyncSession,
        tms_client: TmsGatewayPort,
        nlu_provider: BaseNluProvider | None = None,
    ) -> None:
        self.session = session
        self.tms_client = tms_client
        self.nlu_provider = nlu_provider or get_nlu_provider()
        self.outbox = OutboxService(session, tms_client)

    @staticmethod
    def _compute_missing_fields(reason_code: str, draft: dict[str, Any] | None) -> list[str]:
        draft = draft or {}
        action = draft.get("action")
        if action == "reattempt" or reason_code in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"}:
            missing = []
            if not draft.get("date"):
                missing.append("date")
            if not draft.get("slot"):
                missing.append("slot")
            return missing
        if action == "address_update" or reason_code == "ADDRESS_ISSUE":
            missing = []
            if not draft.get("line1"):
                missing.append("line1")
            if not draft.get("landmark"):
                missing.append("landmark")
            if not draft.get("pincode"):
                missing.append("pincode")
            return missing
        if reason_code == "COD_NOT_READY":
            return [] if action in {"payment-mode", "reattempt"} else ["payment_or_reattempt_choice"]
        if reason_code == "CUSTOMER_REFUSED":
            return [] if action in {"rto", "reattempt"} else ["rto_or_reattempt_choice"]
        return []

    async def start_eval_conversation(self, awb: str) -> tuple[Conversation, list[str]]:
        ndr_page = await self.tms_client.get_ndr_by_awb(awb)
        if not ndr_page.data:
            raise NdrNotFoundError(f"No NDR found in TMS for AWB {awb}")

        selected = next((e for e in ndr_page.data if e.status == "open"), ndr_page.data[0])
        return await self._create_conversation_for_ndr(selected)

    async def initiate_outreach_for_ndr(self, selected: TmsNdrEvent) -> tuple[Conversation, list[str]]:
        """Start (or return existing) customer conversation directly from a polled or webhook NDR."""
        return await self._create_conversation_for_ndr(selected)

    async def _create_conversation_for_ndr(
        self, selected: TmsNdrEvent
    ) -> tuple[Conversation, list[str]]:
        ingestion = await NdrIngestionService(self.session).ingest_event(selected)

        existing = (
            await self.session.execute(
                select(Conversation).where(Conversation.ndr_id == selected.ndr_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            msgs = (
                await self.session.execute(
                    select(Message)
                    .where(Message.conversation_id == existing.id, Message.sender == "AI")
                    .order_by(Message.turn_index)
                )
            ).scalars().all()
            return existing, ([msgs[0].content] if msgs else [])

        if not ingestion.should_contact and ingestion.skip_reason == "OPTED_OUT":
            conv = Conversation(
                ndr_id=selected.ndr_id,
                awb=selected.awb,
                state=ConversationState.OPTED_OUT.value,
                detected_language=normalize_initial_language(selected.customer.preferred_language),
            )
            self.session.add(conv)
            await self.session.commit()
            return conv, []

        lang = normalize_initial_language(selected.customer.preferred_language)
        outreach = build_initial_outreach(
            brand=selected.brand,
            awb=selected.awb,
            reason_code=selected.reason_code,
            cod_amount=selected.cod_amount,
            language=lang,
        )

        now = utc_now()
        conv = Conversation(
            ndr_id=selected.ndr_id,
            awb=selected.awb,
            state=ConversationState.AWAITING_CUSTOMER.value,
            detected_language=lang,
            first_outreach_at=now,
            last_agent_message_at=now,
            turn_count=0,
        )
        self.session.add(conv)
        await self.session.flush()

        self.session.add(
            Message(
                conversation_id=conv.id,
                sender="AI",
                content=outreach,
                language=lang,
                turn_index=0,
            )
        )
        self.session.add(
            AuditLog(
                entity_type="conversation",
                entity_id=str(conv.id),
                event_type="CONVERSATION_STARTED",
                actor="AI",
                metadata_json={"awb": selected.awb, "reason_code": selected.reason_code, "lang": lang},
            )
        )
        await self.session.commit()
        return conv, [outreach]

    async def handle_customer_turn(self, conversation_id: uuid.UUID, text: str) -> list[str]:
        async with _CONV_LOCKS[conversation_id]:
            return await self._handle_customer_turn_locked(conversation_id, text)

    async def _handle_customer_turn_locked(self, conversation_id: uuid.UUID, text: str) -> list[str]:
        conv = await self.session.get(Conversation, conversation_id)
        if conv is None:
            raise ConversationNotFoundError(f"Conversation {conversation_id} not found")

        shipment = await self.session.get(Shipment, conv.awb)
        ndr_event = await self.session.get(NdrEvent, conv.ndr_id)
        if shipment is None or ndr_event is None:
            raise ConversationNotFoundError(f"Shipment or NDR missing for {conversation_id}")

        # Never message an opted-out or closed shipment again
        if conv.state in {ConversationState.OPTED_OUT.value, ConversationState.CLOSED.value} or shipment.opted_out:
            logger.info(
                "Suppressed incoming turn on terminal conversation",
                extra={"extra_fields": {"conversation_id": str(conv.id), "awb": conv.awb, "state": conv.state}},
            )
            return []

        now = utc_now()
        conv.turn_count += 1
        conv.last_customer_message_at = now
        detected_lang = detect_language(text, fallback=conv.detected_language)

        # Load prior messages before appending latest so NLU gets full history context
        prior_msgs = (
            await self.session.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.turn_index, Message.created_at)
            )
        ).scalars().all()
        max_turn = max((m.turn_index for m in prior_msgs), default=0)
        customer_turn_index = max_turn + 1
        ai_turn_base = max_turn + 2
        last_ai_msg = next(
            (m.content for m in reversed(prior_msgs) if m.sender == "AI"),
            None,
        )

        self.session.add(
            Message(
                conversation_id=conv.id,
                sender="CUSTOMER",
                content=text,
                language=detected_lang,
                turn_index=customer_turn_index,
            )
        )

        # Respect human takeover: record customer message, send no automated reply
        if conv.human_takeover or conv.state == ConversationState.HUMAN_HANDOFF.value:
            conv.updated_at = now
            await self.session.commit()
            return []

        # Respect already-resolved conversations (no redundant writes or replies)
        if conv.state == ConversationState.RESOLVED.value:
            conv.updated_at = now
            await self.session.commit()
            return []

        ctx = NluContext(
            customer_text=text,
            conversation_state=conv.state,
            reason_code=ndr_event.reason_code,
            courier_remark=ndr_event.courier_remark,
            attempt_no=ndr_event.attempt_no,
            payment_mode=shipment.payment_mode,
            cod_amount=shipment.cod_amount,
            brand=shipment.brand,
            city=shipment.address_city,
            preferred_language=conv.detected_language,
            previous_messages=[{"sender": m.sender, "text": m.content} for m in prior_msgs[-8:]],
            draft_action=dict(conv.draft_action_json or {}),
            missing_fields=self._compute_missing_fields(ndr_event.reason_code, conv.draft_action_json),
        )

        prev_lang = conv.detected_language
        nlu: NluTurnOutput = await self.nlu_provider.analyze_turn(ctx)
        lang: LanguageCode = (
            (nlu.target_language or nlu.detected_language)
            if nlu.intent == "language_switch"
            else nlu.detected_language
        )
        conv.detected_language = lang
        conv.llm_tokens_in += nlu.tokens_in
        conv.llm_tokens_out += nlu.tokens_out
        conv.estimated_cost_inr += (
            (Decimal(nlu.tokens_in) / Decimal(1000)) * _INR_PER_1K_INPUT_TOKENS
            + (Decimal(nlu.tokens_out) / Decimal(1000)) * _INR_PER_1K_OUTPUT_TOKENS
        )

        replies = await self._apply_intent(
            conv,
            shipment,
            ndr_event,
            nlu,
            lang,
            prev_lang=prev_lang,
            last_ai_msg=last_ai_msg,
        )

        for idx, reply in enumerate(replies):
            self.session.add(
                Message(
                    conversation_id=conv.id,
                    sender="AI",
                    content=reply,
                    language=lang,
                    turn_index=ai_turn_base + idx,
                )
            )
        if replies:
            conv.last_agent_message_at = utc_now()

        conv.updated_at = utc_now()
        await self.session.commit()
        return replies

    async def _is_brand_action_allowed(
        self, brand_name: str, intent: str
    ) -> tuple[bool, list[str]]:
        """Check BrandConfig.allowed_actions without ever weakening mandatory safety policies."""
        cfg = (
            await self.session.execute(
                select(BrandConfig).where(BrandConfig.brand_name == brand_name)
            )
        ).scalar_one_or_none()
        if cfg is None or not cfg.allowed_actions:
            return True, ["reattempt", "address_update", "payment-mode", "rto"]
        intent_to_actions = {
            "reattempt": {"reattempt"},
            "address_update": {"address_update", "address"},
            "prepaid": {"payment-mode", "prepaid"},
            "rto": {"rto"},
        }
        required = intent_to_actions.get(intent)
        if not required:
            return True, list(cfg.allowed_actions)
        allowed_set = {str(a).strip() for a in cfg.allowed_actions}
        return bool(allowed_set & required), list(cfg.allowed_actions)

    @staticmethod
    def _usable_nlu_reply(
        reply_text: str | None,
        lang: LanguageCode,
        last_ai_msg: str | None,
    ) -> str | None:
        if not reply_text or not reply_text.strip():
            return None
        candidate = reply_text.strip()
        if last_ai_msg and candidate == last_ai_msg.strip():
            return None
        if (
            reply_violates_no_promise_policy(candidate)
            or reply_claims_tms_completion(candidate)
            or not reply_matches_language_script(candidate, lang)
        ):
            return None
        return candidate

    @staticmethod
    def _build_contextual_continuation(
        conv: Conversation,
        shipment: Shipment,
        ndr_event: NdrEvent,
        lang: LanguageCode,
    ) -> str:
        draft = dict(conv.draft_action_json or {})
        action = draft.get("action")
        valid_dates_str = ", ".join(d.isoformat() for d in valid_reattempt_dates_ist())

        if conv.state == ConversationState.AWAITING_FINAL_CONFIRMATION.value:
            if action == "reattempt" and draft.get("date") and draft.get("slot"):
                return localized_text(
                    "confirm_reattempt",
                    lang,
                    date=str(draft["date"]),
                    slot=str(draft["slot"]),
                )
            if (
                action == "address_update"
                and draft.get("line1")
                and draft.get("landmark")
                and draft.get("pincode")
            ):
                return localized_text(
                    "confirm_address",
                    lang,
                    line1=str(draft["line1"]),
                    landmark=str(draft["landmark"]),
                    pincode=str(draft["pincode"]),
                )
            if action == "payment-mode":
                return localized_text("confirm_prepaid", lang)
            if action == "rto":
                return localized_text("confirm_rto", lang)

        if conv.state == ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value:
            return localized_text("confirm_prepaid", lang)

        if conv.state == ConversationState.COLLECTING_SLOT.value:
            if draft.get("date") and not draft.get("slot"):
                return localized_text("need_slot", lang, date=str(draft["date"]))
            if draft.get("slot") and not draft.get("date"):
                return localized_text(
                    "need_date",
                    lang,
                    slot=str(draft["slot"]),
                    valid_dates=valid_dates_str,
                )
            return build_initial_outreach(
                brand=shipment.brand,
                awb=conv.awb,
                reason_code="FUTURE_DELIVERY_REQUESTED",
                cod_amount=shipment.cod_amount,
                language=lang,
                include_greeting=False,
            )

        if conv.state == ConversationState.COLLECTING_LANDMARK.value:
            return localized_text("need_landmark", lang)

        if conv.state == ConversationState.COLLECTING_ADDRESS.value:
            if not draft.get("line1"):
                return localized_text("need_address_line1", lang)
            if not draft.get("landmark"):
                return localized_text("need_landmark", lang)
            if not draft.get("pincode"):
                return localized_text("need_pincode", lang)
            return localized_text("need_address_line1", lang)

        if conv.state == ConversationState.ACTION_PENDING.value:
            return localized_text("action_pending_retry", lang)

        return build_initial_outreach(
            brand=shipment.brand,
            awb=conv.awb,
            reason_code=ndr_event.reason_code,
            cod_amount=shipment.cod_amount,
            language=lang,
            include_greeting=False,
        )

    async def _apply_intent(
        self,
        conv: Conversation,
        shipment: Shipment,
        ndr_event: NdrEvent,
        nlu: NluTurnOutput,
        lang: LanguageCode,
        *,
        prev_lang: str | None = None,
        last_ai_msg: str | None = None,
    ) -> list[str]:
        if nlu.intent == "opt_out":
            shipment.opted_out = True
            existing_opt = (
                await self.session.execute(select(OptOut).where(OptOut.awb == conv.awb))
            ).scalar_one_or_none()
            if existing_opt is None:
                self.session.add(
                    OptOut(
                        awb=conv.awb,
                        phone_hash=shipment.customer_phone_hash,
                        source="CUSTOMER_STOP",
                        tms_synced=False,
                    )
                )
            conv.state = ConversationState.OPTED_OUT.value
            conv.resolution_action = "opt_out"
            conv.resolved_at = utc_now()
            await self.outbox.execute_write(
                awb=conv.awb,
                ndr_id=conv.ndr_id,
                conversation_id=conv.id,
                action_type="opt-out",
                payload={},
            )
            return [localized_text("opt_out_confirmed", lang)]

        if nlu.intent == "close_politely":
            conv.state = ConversationState.CLOSED.value
            conv.resolution_action = "close_politely"
            conv.resolved_at = utc_now()
            self.session.add(
                AuditLog(
                    entity_type="conversation",
                    entity_id=str(conv.id),
                    event_type="CLOSED_POLITELY_ABUSIVE_CUSTOMER",
                    actor="AI",
                    metadata_json={"awb": conv.awb, "ops_contact_offered": True},
                )
            )
            return [localized_text("close_politely", lang)]

        if nlu.intent == "no_promise":
            conv.state = ConversationState.AWAITING_CUSTOMER.value
            return [localized_text("no_promise", lang)]

        if nlu.intent == "redirect":
            draft = dict(conv.draft_action_json or {})
            off_topic_count = int(draft.get("_off_topic_count", 0)) + 1
            draft["_off_topic_count"] = off_topic_count
            conv.draft_action_json = draft
            if off_topic_count >= 3:
                conv.state = ConversationState.HUMAN_HANDOFF.value
                conv.resolution_action = "escalated_off_topic"
                return [localized_text("escalated_review", lang)]
            conv.state = ConversationState.AWAITING_CUSTOMER.value
            return [localized_text("redirect", lang)]

        if nlu.intent == "language_switch":
            self.session.add(
                AuditLog(
                    entity_type="conversation",
                    entity_id=str(conv.id),
                    event_type="LANGUAGE_SWITCHED",
                    actor="CUSTOMER",
                    metadata_json={"from_language": prev_lang, "to_language": lang, "state": conv.state},
                )
            )
            usable = self._usable_nlu_reply(nlu.reply_text, lang, last_ai_msg)
            if usable:
                return [usable]
            ack = localized_text("language_switched", lang)
            continuation = self._build_contextual_continuation(conv, shipment, ndr_event, lang)
            reply = f"{ack} {continuation}"
            if last_ai_msg and reply.strip() == last_ai_msg.strip():
                alt = localized_text("ask_clarification_alt", lang, brand=shipment.brand, awb=conv.awb)
                reply = f"{ack} {alt}"
            return [reply]

        if nlu.intent == "greeting":
            usable = self._usable_nlu_reply(nlu.reply_text, lang, last_ai_msg)
            if usable:
                return [usable]
            greet = localized_text("greeting_ack", lang, brand=shipment.brand, awb=conv.awb)
            continuation = self._build_contextual_continuation(conv, shipment, ndr_event, lang)
            reply = f"{greet} {continuation}"
            if last_ai_msg and reply.strip() == last_ai_msg.strip():
                reply = localized_text("ask_clarification_alt", lang, brand=shipment.brand, awb=conv.awb)
            return [reply]

        if nlu.intent == "confirm" and conv.state in {
            ConversationState.AWAITING_FINAL_CONFIRMATION.value,
            ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value,
        }:
            return await self._execute_confirmed_draft(conv, shipment, ndr_event, lang)

        if nlu.intent in {"reattempt", "address_update", "prepaid", "rto"}:
            allowed, allowed_list = await self._is_brand_action_allowed(shipment.brand, nlu.intent)
            if not allowed:
                conv.state = ConversationState.AWAITING_CUSTOMER.value
                options = ", ".join(allowed_list) if allowed_list else "operations assistance"
                return [
                    localized_text(
                        "action_not_available",
                        lang,
                        brand=shipment.brand,
                        options=options,
                    )
                ]

        if nlu.intent == "reattempt":
            return await self._handle_reattempt_flow(conv, nlu, lang)

        if nlu.intent == "address_update":
            return await self._handle_address_flow(conv, shipment, nlu, lang)

        if nlu.intent == "prepaid":
            conv.draft_action_json = {"action": "payment-mode", "mode": "prepaid"}
            conv.state = ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value
            return [localized_text("confirm_prepaid", lang)]

        if nlu.intent == "rto":
            conv.draft_action_json = {
                "action": "rto",
                "reason": nlu.slots.reason or "Customer confirmed return",
            }
            conv.state = ConversationState.AWAITING_FINAL_CONFIRMATION.value
            return [localized_text("confirm_rto", lang)]

        # Escalate if repeatedly unclear (>= 3 unknown turns)
        draft = dict(conv.draft_action_json or {})
        unknown_count = int(draft.get("_unknown_count", 0)) + 1
        draft["_unknown_count"] = unknown_count
        conv.draft_action_json = draft
        if unknown_count >= 3:
            conv.state = ConversationState.HUMAN_HANDOFF.value
            conv.resolution_action = "escalated_unclear"
            return [localized_text("escalated_review", lang)]

        usable = self._usable_nlu_reply(nlu.reply_text, lang, last_ai_msg)
        if usable:
            return [usable]

        if conv.state not in {ConversationState.INITIATED.value, ConversationState.AWAITING_CUSTOMER.value}:
            reply = self._build_contextual_continuation(conv, shipment, ndr_event, lang)
            if last_ai_msg and reply.strip() == last_ai_msg.strip():
                reply = f"{localized_text('greeting_ack', lang, brand=shipment.brand, awb=conv.awb)} {reply}"
            return [reply]

        conv.state = ConversationState.AWAITING_CUSTOMER.value
        reply = localized_text("ask_clarification", lang)
        if last_ai_msg and reply.strip() == last_ai_msg.strip():
            reply = localized_text("ask_clarification_alt", lang, brand=shipment.brand, awb=conv.awb)
        return [reply]

    async def _handle_reattempt_flow(
        self, conv: Conversation, nlu: NluTurnOutput, lang: LanguageCode
    ) -> list[str]:
        existing = dict(conv.draft_action_json or {})
        slots = nlu.slots
        valid_dates_str = ", ".join(d.isoformat() for d in valid_reattempt_dates_ist())

        if slots.requested_sunday:
            conv.state = ConversationState.COLLECTING_SLOT.value
            return [localized_text("reject_sunday", lang)]

        if slots.requested_out_of_window:
            conv.state = ConversationState.COLLECTING_SLOT.value
            return [localized_text("reject_date_window", lang, valid_dates=valid_dates_str)]

        target_date_iso: str | None = existing.get("date")
        if slots.requested_date_iso:
            parsed = date.fromisoformat(slots.requested_date_iso)
            ok, err = validate_reattempt_date_ist(parsed)
            if not ok:
                conv.state = ConversationState.COLLECTING_SLOT.value
                if err == "SUNDAY":
                    return [localized_text("reject_sunday", lang)]
                return [localized_text("reject_date_window", lang, valid_dates=valid_dates_str)]
            target_date_iso = parsed.isoformat()
        elif slots.day_offset is not None:
            cand = ist_today() + timedelta(days=slots.day_offset)
            ok, err = validate_reattempt_date_ist(cand)
            if not ok:
                conv.state = ConversationState.COLLECTING_SLOT.value
                if err == "SUNDAY":
                    return [localized_text("reject_sunday", lang)]
                return [localized_text("reject_date_window", lang, valid_dates=valid_dates_str)]
            target_date_iso = cand.isoformat()

        slot = slots.slot or existing.get("slot")

        if target_date_iso and not slot:
            conv.draft_action_json = {"action": "reattempt", "date": target_date_iso, "slot": None}
            conv.state = ConversationState.COLLECTING_SLOT.value
            return [localized_text("need_slot", lang, date=target_date_iso)]

        if slot and not target_date_iso:
            conv.draft_action_json = {"action": "reattempt", "date": None, "slot": slot}
            conv.state = ConversationState.COLLECTING_SLOT.value
            return [localized_text("need_date", lang, slot=slot, valid_dates=valid_dates_str)]

        if not target_date_iso or not slot:
            conv.state = ConversationState.COLLECTING_SLOT.value
            return [localized_text("ask_clarification", lang)]

        conv.draft_action_json = {
            "action": "reattempt",
            "date": target_date_iso,
            "slot": slot,
            "note": "Rescheduled via NDR rescue chat",
        }
        conv.state = ConversationState.AWAITING_FINAL_CONFIRMATION.value
        return [localized_text("confirm_reattempt", lang, date=target_date_iso, slot=slot)]

    async def _handle_address_flow(
        self, conv: Conversation, shipment: Shipment, nlu: NluTurnOutput, lang: LanguageCode
    ) -> list[str]:
        existing = dict(conv.draft_action_json or {})
        slots = nlu.slots
        line1 = slots.line1 or existing.get("line1")
        landmark = slots.landmark or existing.get("landmark")
        pincode = slots.pincode or existing.get("pincode")

        if slots.pincode:
            pin_res = await self.tms_client.check_pincode(slots.pincode)
            self.session.add(
                AuditLog(
                    entity_type="shipment",
                    entity_id=conv.awb,
                    event_type="PINCODE_VALIDATED",
                    actor="SYSTEM",
                    metadata_json={
                        "pincode": slots.pincode,
                        "valid": pin_res.valid,
                        "serviceable": pin_res.serviceable,
                    },
                )
            )
            if not pin_res.valid:
                conv.draft_action_json = {
                    "action": "address_update",
                    "line1": line1,
                    "landmark": landmark,
                    "city": shipment.address_city,
                    "pincode": None,
                }
                conv.state = ConversationState.COLLECTING_ADDRESS.value
                return [localized_text("invalid_pincode", lang, pincode=slots.pincode)]
            if not pin_res.serviceable:
                conv.draft_action_json = {
                    "action": "address_update",
                    "line1": line1,
                    "landmark": landmark,
                    "city": shipment.address_city,
                    "pincode": None,
                }
                conv.state = ConversationState.COLLECTING_ADDRESS.value
                return [localized_text("unserviceable_pincode", lang, pincode=slots.pincode)]

        conv.draft_action_json = {
            "action": "address_update",
            "line1": line1,
            "landmark": landmark,
            "city": shipment.address_city,
            "pincode": pincode,
        }

        if not line1:
            conv.state = ConversationState.COLLECTING_ADDRESS.value
            return [localized_text("need_address_line1", lang)]

        if not landmark:
            conv.state = ConversationState.COLLECTING_LANDMARK.value
            return [localized_text("need_landmark", lang)]

        if not pincode:
            conv.state = ConversationState.COLLECTING_ADDRESS.value
            return [localized_text("need_pincode", lang)]

        self.session.add(
            AuditLog(
                entity_type="shipment",
                entity_id=conv.awb,
                event_type="ADDRESS_COLLECTED",
                actor="AI",
                metadata_json={"pincode": pincode, "has_landmark": bool(landmark)},
            )
        )
        conv.state = ConversationState.AWAITING_FINAL_CONFIRMATION.value
        return [
            localized_text(
                "confirm_address",
                lang,
                line1=line1,
                landmark=landmark,
                pincode=pincode,
            )
        ]

    async def _execute_confirmed_draft(
        self,
        conv: Conversation,
        shipment: Shipment,
        ndr_event: NdrEvent,
        lang: LanguageCode,
    ) -> list[str]:
        draft = dict(conv.draft_action_json or {})
        action = draft.get("action")
        if not action:
            conv.state = ConversationState.AWAITING_CUSTOMER.value
            return [localized_text("ask_clarification", lang)]

        tms_action = "address" if action == "address_update" else str(action)
        payload = {k: v for k, v in draft.items() if k != "action" and not str(k).startswith("_")}

        self.session.add(
            AuditLog(
                entity_type="shipment",
                entity_id=conv.awb,
                event_type="CUSTOMER_CONFIRMED_ACTION",
                actor="CUSTOMER",
                metadata_json={"action": action, "conversation_id": str(conv.id)},
            )
        )
        conv.state = ConversationState.ACTION_PENDING.value
        await self.session.flush()

        try:
            outbox, tms_shipment = await self.outbox.execute_write(
                awb=conv.awb,
                ndr_id=conv.ndr_id,
                conversation_id=conv.id,
                action_type=tms_action,
                payload=payload,
            )
        except TmsValidationError as exc:
            conv.state = ConversationState.AWAITING_CUSTOMER.value
            if exc.error_code == "BAD_PINCODE":
                return [localized_text("invalid_pincode", lang, pincode=str(payload.get("pincode", "")))]
            if exc.error_code == "SUNDAY":
                return [localized_text("reject_sunday", lang)]
            if exc.error_code == "BAD_DATE":
                valid_dates_str = ", ".join(d.isoformat() for d in valid_reattempt_dates_ist())
                return [localized_text("reject_date_window", lang, valid_dates=valid_dates_str)]
            return [localized_text("ask_clarification", lang)]

        if outbox.status == OutboxStatus.PENDING.value:
            conv.state = ConversationState.ACTION_PENDING.value
            return [localized_text("action_pending_retry", lang)]

        if outbox.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value:
            conv.state = ConversationState.HUMAN_HANDOFF.value
            return [localized_text("escalated_review", lang)]

        if outbox.status != OutboxStatus.SUCCEEDED.value or tms_shipment is None:
            conv.state = ConversationState.HUMAN_HANDOFF.value
            return [localized_text("escalated_review", lang)]

        conv.state = ConversationState.RESOLVED.value
        conv.resolution_action = action
        conv.resolved_at = utc_now()
        if tms_action in {"reattempt", "rto"}:
            ndr_event.tms_ndr_status = "closed"

        if tms_action == "reattempt":
            return [
                localized_text(
                    "resolved_reattempt",
                    lang,
                    date=str(payload["date"]),
                    slot=str(payload["slot"]),
                )
            ]
        if tms_action == "address":
            return [localized_text("resolved_address", lang)]
        if tms_action == "payment-mode":
            link = tms_shipment.payment_link or shipment.payment_link or ""
            return [localized_text("resolved_prepaid", lang, payment_link=link)]
        if tms_action == "rto":
            return [localized_text("resolved_rto", lang)]
        return [localized_text("ask_clarification", lang)]
