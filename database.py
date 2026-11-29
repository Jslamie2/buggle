"""Shared Flask-SQLAlchemy extension."""
from flask_marshmallow import Marshmallow
from flask_sqlalchemy import SQLAlchemy

# Models import this singleton; create_app() binds it to each Flask app.
db = SQLAlchemy(session_options={"expire_on_commit": False})
ma = Marshmallow()
