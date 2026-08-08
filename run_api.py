"""Cwd-agnostic OpenGenesis API launcher.

Works from ANY working directory (the `uvicorn api.main:app` command requires
the repo root on sys.path — this launcher injects it first).

    python run_api.py            # http://127.0.0.1:8000, auto-reload on
    python run_api.py --no-reload
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import uvicorn  # noqa: E402


if __name__ == "__main__":
    reload_ = "--no-reload" not in sys.argv
    uvicorn.run("api.main:app", host="127.0.0.1", port=8000, reload=reload_)
