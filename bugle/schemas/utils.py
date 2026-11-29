"""Shared request parsing helpers with consistent Marshmallow errors."""

from flask import jsonify, request
from marshmallow import ValidationError


def _validation_error(error):
    return jsonify({"error": "invalid request", "details": error.messages}), 400


def load_json_body(schema):
    """Load a JSON object through a Marshmallow schema."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None, (jsonify({"error": "body must be JSON"}), 400)
    try:
        return schema.load(body), None
    except ValidationError as error:
        return None, _validation_error(error)


def load_query(schema):
    """Validate query-string values through a Marshmallow schema."""
    try:
        return schema.load(request.args), None
    except ValidationError as error:
        return None, _validation_error(error)


def load_data(schema, data):
    """Validate a nested payload with the same public error format as a request."""
    try:
        return schema.load(data), None
    except ValidationError as error:
        return None, _validation_error(error)
