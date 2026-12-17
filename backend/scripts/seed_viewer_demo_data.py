from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.database import SessionLocal  # noqa: E402
from app.services.demo_seed import seed_viewer_demo_data  # noqa: E402


def main() -> None:
    db = SessionLocal()
    try:
        summary = seed_viewer_demo_data(db)
        print("[demo_seed] Done:", summary)
    finally:
        db.close()


if __name__ == "__main__":
    main()
