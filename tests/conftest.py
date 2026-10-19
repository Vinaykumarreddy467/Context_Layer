"""Load the project .env before test modules set their fallback DB settings."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_layer.env import load_local_env  # noqa: E402

load_local_env(ROOT / ".env")
