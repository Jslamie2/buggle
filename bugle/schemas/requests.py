"""Validated request shapes for dashboard, SDK, agents, and Telegram."""

import re

from marshmallow import EXCLUDE, RAISE, Schema, ValidationError, fields, post_load, validates, validates_schema
from marshmallow.validate import Length, OneOf, Range, Regexp

from database import ma


class StrictRequestSchema(Schema):
    class Meta:
        unknown = RAISE


class FlyOrganizationDiscoveryRequestSchema(StrictRequestSchema):
    token = fields.String(required=True, validate=Length(min=1, max=8192))

    @post_load
    def strip_token(self, data, **kwargs):
        data["token"] = data["token"].strip()
        if not data["token"]:
            raise ValidationError({"token": ["A Fly token is required."]})
        return data


class FlyConnectionRequestSchema(FlyOrganizationDiscoveryRequestSchema):
    org = fields.String(load_default="", validate=Length(max=63))

    @validates("org")
    def validate_org_slug(self, value, **kwargs):
        if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", value):
            raise ValidationError("Invalid Fly organization slug.")


class HitIngestionRequestSchema(StrictRequestSchema):
    class Meta:
        unknown = EXCLUDE  # Fly identity is authoritative over SDK app/machine fields.

    status = fields.Integer(load_default=0, validate=Range(min=0, max=599))
    duration_ms = fields.Integer(load_default=0, validate=Range(min=0))
    request_id = fields.String(
        load_default=None,
        allow_none=True,
        validate=[Length(max=64), Regexp(r"^[^\x00-\x1f]*$")],
    )
    fingerprint_scope = fields.String(
        load_default=None,
        allow_none=True,
        validate=OneOf(("user", "request")),
    )
    user_fingerprint = fields.String(
        load_default=None,
        allow_none=True,
        validate=Regexp(r"^[a-fA-F0-9]{64}$"),
    )
    path = fields.String(required=True, validate=Length(max=2048))
    endpoint = fields.String(load_default=None, allow_none=True, validate=Length(max=512))
    method = fields.String(required=True, validate=Length(min=1, max=16))
    traffic_type = fields.String(
        load_default="",
        allow_none=True,
        validate=OneOf(("", "browser", "user")),
    )

    @validates("request_id")
    def validate_request_id(self, value, **kwargs):
        if value is not None and value != "" and not value.strip():
            raise ValidationError("request_id cannot contain only whitespace.")

    @validates_schema
    def validate_fingerprint_pair(self, data, **kwargs):
        scope = data.get("fingerprint_scope")
        fingerprint = data.get("user_fingerprint")
        if scope is None and fingerprint is None:
            return
        errors = {}
        if scope is None:
            errors["fingerprint_scope"] = ["Required when user_fingerprint is provided."]
        if fingerprint is None:
            errors["user_fingerprint"] = ["Required when fingerprint_scope is provided."]
        if errors:
            raise ValidationError(errors)


class AgentActionRequestSchema(StrictRequestSchema):
    action = fields.String(required=True, validate=OneOf((
        "get_context",
        "store_diagnosis",
        "store_summary",
        "send_message",
        "get_link_status",
    )))
    workspace_id = fields.String(required=True, validate=Length(min=1, max=128))
    payload = fields.Dict(keys=fields.String(), load_default=dict)


class GetContextPayloadSchema(StrictRequestSchema):
    app = fields.String(allow_none=True, validate=Length(max=255))
    org = fields.String(allow_none=True, validate=Length(max=63))


class StoreDiagnosisPayloadSchema(StrictRequestSchema):
    app = fields.String(required=True, validate=Length(min=1, max=255))
    org = fields.String(allow_none=True, validate=Length(max=63))
    diagnosis = fields.Dict(required=True)


class StoreSummaryPayloadSchema(StrictRequestSchema):
    app = fields.String(required=True, validate=Length(min=1, max=255))
    org = fields.String(allow_none=True, validate=Length(max=63))
    summary = fields.String(required=True, validate=Length(min=1, max=4000))
    fix = fields.String(load_default="", validate=Length(max=4000))
    health = fields.String(load_default="unknown", validate=Length(max=32))
    title = fields.String(load_default="Health summary", validate=Length(max=160))


class SendMessagePayloadSchema(StrictRequestSchema):
    org = fields.String(allow_none=True, validate=Length(max=63))
    text = fields.String(required=True, validate=Length(min=1, max=4096))


class LinkStatusPayloadSchema(StrictRequestSchema):
    org = fields.String(allow_none=True, validate=Length(max=63))


_AGENT_PAYLOAD_SCHEMAS = {
    "get_context": GetContextPayloadSchema,
    "store_diagnosis": StoreDiagnosisPayloadSchema,
    "store_summary": StoreSummaryPayloadSchema,
    "send_message": SendMessagePayloadSchema,
    "get_link_status": LinkStatusPayloadSchema,
}


def agent_payload_schema(action):
    return _AGENT_PAYLOAD_SCHEMAS[action]()


class SummaryQuerySchema(StrictRequestSchema):
    app = fields.String(required=True, validate=Length(min=1, max=255))


class AppListQuerySchema(StrictRequestSchema):
    fresh = fields.String(load_default="0", validate=OneOf(("0", "1")))


class LogsQuerySchema(StrictRequestSchema):
    instance = fields.String(load_default="", validate=Length(max=128))


class TelegramWebhookRequestSchema(ma.Schema):
    """Preserve Telegram fields used for linking and chat-message forwarding."""
    class Meta:
        unknown = EXCLUDE

    update_id = fields.Integer(load_default=None, allow_none=True, validate=Range(min=0))
    message = fields.Dict(load_default=None, allow_none=True)
    edited_message = fields.Dict(load_default=None, allow_none=True)


TELEGRAM_WEBHOOK_SCHEMA = TelegramWebhookRequestSchema()
