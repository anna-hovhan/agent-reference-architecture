"""Vercel entrypoint: Vercel looks for a FastAPI instance named `app` in `main.py`.

The package lives in `src/`. Locally and in CI `uv sync` installs it; the path line below makes
the import work as well if the Vercel builder installs only the dependencies and not the project.
"""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from agent_api.app import create_app  # noqa: E402

app = create_app()
