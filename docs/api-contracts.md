# API Contracts

## 1. Automated Evaluation Endpoints
Mounted only when `EVAL_ENDPOINTS_ENABLED=true` (disabled in normal production deployments).

### Start Evaluation Conversation
`POST /api/eval/conversations`

Request:
```json
{
  "awb": "SHIPMENT_AWB",
  "tms_api_key": "TENANT_KEY"
}
```
Response (`200 OK`):
```json
{
  "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
  "messages": [
    { "text": "Initial localized outreach message..." }
  ]
}
```

### Process Customer Turn
`POST /api/eval/conversations/{id}/messages`

Request:
```json
{
  "text": "Customer message"
}
```
Response (`200 OK`):
```json
{
  "messages": [
    { "text": "Agent reply..." }
  ]
}
```

## 2. Health & Readiness
- `GET /healthz` -> `{"status": "ok", "database": "ok", "eval_endpoints_enabled": true}`

## 3. Upstream Dellivery TMS Sandbox API
Base URL: `https://d2fx6o52qv8n2b.cloudfront.net`
- `POST /v1/sandbox/tenants` `{"name"}` -> `201 {"tenant_id", "api_key", "ndr_events"}`
- `GET /v1/ndr?status=open|closed&page=1&per_page=50` (or `?awb=`)
- `GET /v1/shipments/{awb}`
- `GET /v1/pincodes/{pincode}` -> `{"pincode", "valid", "serviceable"}`
- `POST /v1/shipments/{awb}/reattempt` `{"date", "slot", "note"}` (`Idempotency-Key`)
- `POST /v1/shipments/{awb}/address` `{"line1", "landmark", "city", "pincode"}` (`Idempotency-Key`)
- `POST /v1/shipments/{awb}/payment-mode` `{"mode": "prepaid"}` (`Idempotency-Key`)
- `POST /v1/shipments/{awb}/rto` `{"reason"}` (`Idempotency-Key`)
- `POST /v1/shipments/{awb}/opt-out` `{}` (`Idempotency-Key`)
- `POST /v1/webhooks` `{"url"}`
- `POST /v1/sandbox/ndr` `{"reason_code", "language", "customer_name"}`
