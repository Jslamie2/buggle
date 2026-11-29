"""Public response serializers. Fields are explicitly whitelisted."""

from marshmallow import Schema, fields

from database import ma
from models import Diagnosis, Hit, Incident, Summary, WorkspaceHit


class HitSchema(ma.SQLAlchemyAutoSchema):
    class Meta:
        model = Hit
        fields = (
            "app", "org", "machine", "method", "path", "endpoint", "request_id",
            "user_fingerprint", "fingerprint_scope", "traffic_type", "status",
            "duration_ms", "at",
        )


class AgentContextWorkspaceHitSchema(ma.SQLAlchemyAutoSchema):
    class Meta:
        model = WorkspaceHit
        fields = (
            "app", "machine", "method", "path", "endpoint", "request_id",
            "traffic_type", "status", "duration_ms", "at",
        )


class SummarySchema(ma.SQLAlchemyAutoSchema):
    app = fields.String(attribute="app_name")
    what_happened = fields.String(data_key="whatHappened")
    created_at = fields.Float(data_key="createdAt")

    class Meta:
        model = Summary
        fields = ("app", "health", "title", "what_happened", "fix", "created_at")


class DiagnosisSchema(ma.SQLAlchemyAutoSchema):
    app = fields.String(attribute="app_name")

    class Meta:
        model = Diagnosis
        fields = ("id", "app", "health", "title", "payload", "created_at")


class IncidentSchema(ma.SQLAlchemyAutoSchema):
    app = fields.String(attribute="app_name")

    class Meta:
        model = Incident
        fields = (
            "id", "app", "fingerprint", "title", "severity", "occurrences",
            "last_seen_at", "payload",
        )


class FlyOrganizationSchema(Schema):
    slug = fields.String(required=True)
    name = fields.String(dump_default="")
    saved = fields.Boolean(dump_default=False)


class FlyMachineResponseSchema(Schema):
    id = fields.String(allow_none=True)
    name = fields.String(allow_none=True)
    state = fields.String(allow_none=True)
    region = fields.String(allow_none=True)


class FlyAppResponseSchema(Schema):
    app = fields.String(required=True)
    machines = fields.List(fields.Nested(FlyMachineResponseSchema), dump_default=list)
    error = fields.Dict(allow_none=True)
    status = fields.Integer(dump_default=200)


class FlyConnectionResponseSchema(Schema):
    connected = fields.Boolean(required=True)
    org = fields.String(required=True)
    token_persisted = fields.Boolean(required=True)
    apps = fields.List(fields.String(), required=True)


class HitIngestionResponseSchema(Schema):
    ok = fields.Boolean(required=True)
    duplicate = fields.Boolean(required=True)
    hit = fields.Nested(HitSchema, required=True)


class LogResponseSchema(Schema):
    data = fields.List(fields.Dict(), required=True)
    next_token = fields.Raw(allow_none=True)


class AgentActionResponseSchema(Schema):
    action = fields.String(required=True)
    workspace_id = fields.String(required=True)
    org = fields.String(allow_none=True)
    context = fields.Dict()
    result = fields.Dict()
    sent = fields.Boolean()
    connected = fields.Boolean()


class TrafficRateSchema(Schema):
    user = fields.Integer(dump_default=0)
    unique_users = fields.Integer(dump_default=0)
    organic = fields.Integer(dump_default=0)
    browser = fields.Integer(dump_default=0)
    total = fields.Integer(dump_default=0)


class HitsDashboardResponseSchema(Schema):
    last_minute = fields.Dict(keys=fields.String(), values=fields.Integer(), required=True)
    requests_per_minute = fields.Dict(
        keys=fields.String(), values=fields.Nested(TrafficRateSchema), required=True
    )
    machine_requests_per_minute = fields.Dict(
        keys=fields.String(),
        values=fields.Dict(
            keys=fields.String(), values=fields.Nested(TrafficRateSchema)
        ),
        required=True,
    )
    hits = fields.List(fields.Nested(HitSchema), required=True)


class SummaryHistoryResponseSchema(Schema):
    app = fields.String(required=True)
    history = fields.List(fields.Nested(SummarySchema), required=True)


class TelegramLinkStatusResponseSchema(Schema):
    connected = fields.Boolean(required=True)
    org = fields.String(required=True)


class TelegramLinkCodeResponseSchema(Schema):
    code = fields.String(required=True)
    deep_link = fields.String(required=True)
    expires_in = fields.Integer(required=True)
