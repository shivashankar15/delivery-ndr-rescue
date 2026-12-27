import uuid

from pydantic import BaseModel, Field


class EvalStartConversationRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str = Field(min_length=1, max_length=256)


class EvalMessageItem(BaseModel):
    text: str


class EvalStartConversationResponse(BaseModel):
    conversation_id: uuid.UUID
    messages: list[EvalMessageItem]


class EvalTurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class EvalTurnResponse(BaseModel):
    messages: list[EvalMessageItem]
