"""Load the private Sprite .env and start the production WSGI server."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
load_dotenv(ROOT / ".env")
port = os.environ.get("PORT", "8080")
os.execvp(sys.executable, [
    sys.executable, "-m", "gunicorn", "--bind", f"0.0.0.0:{port}",
    "--workers", "2", "app:app",
])
