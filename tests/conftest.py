"""Keep the suite away from the operator's real data, credentials and network.

`backend.main` opens its stores at import time, so this has to run before any
test module is imported. Without it the suite wrote test rows into ./data.
"""

from __future__ import annotations

import os
import tempfile

_DATA = tempfile.mkdtemp(prefix="aegis-tests-")

os.environ["DATA_DIR"] = _DATA
os.environ["MEMORY_DB_PATH"] = os.path.join(_DATA, "aegis_memory.sqlite3")
os.environ["AEGIS_WEATHER"] = "offline"
os.environ["OLLAMA_BASE_URL"] = "http://127.0.0.1:9"  # nothing listens here
os.environ["OTEL_EXPORTER"] = "none"
os.environ["AEGIS_ALLOWED_HOSTS"] = ""
os.environ["AEGIS_API_TOKEN"] = ""
for _name in (
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "AEGIS_GOOGLE_CLIENT_ID",
    "AEGIS_GOOGLE_CLIENT_SECRET",
    "FITBIT_CLIENT_ID",
    "FITBIT_CLIENT_SECRET",
    "AEGIS_FITBIT_CLIENT_ID",
    "AEGIS_FITBIT_CLIENT_SECRET",
    "AEGIS_TOKEN_KEY",
):
    os.environ.pop(_name, None)

# Never read a developer's .env while testing.
from backend.config import Settings, get_settings  # noqa: E402

Settings.model_config["env_file"] = None
get_settings.cache_clear()
