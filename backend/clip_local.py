"""Isolated Windows developer entry point. Run via start_clip_lab.bat."""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "clip-lab"
DIST = ROOT.parent / "frontend" / "dist"
MEDIA = Path(os.environ.get("CLIP_MEDIA_ROOT") or r"E:\HongMaiData").resolve()
PORT = 15173
STOP = STATE / "stop-request"


def configure() -> None:
    from cryptography.fernet import Fernet

    STATE.mkdir(parents=True, exist_ok=True)
    MEDIA.mkdir(parents=True, exist_ok=True)
    settings = STATE / "secrets.json"
    if not settings.exists():
        if (STATE / "app.db").exists():
            raise RuntimeError("Restore the local secrets.json before restarting the existing database.")
        with settings.open("x", encoding="utf-8") as file:
            json.dump({
                "fernet": Fernet.generate_key().decode("ascii"),
                "jwt": secrets.token_urlsafe(48),
                "password": secrets.token_urlsafe(16),
            }, file)
    keys = json.loads(settings.read_text(encoding="utf-8"))
    login = STATE / "login.txt"
    if not login.exists() and not (STATE / "app.db").exists():
        login.write_text("Username: admin\nInitial password: " + keys["password"] + "\n", encoding="utf-8")
    os.environ.update(
        APP_ENV="development", DEBUG="false", CLIP_LAB_DEV="true",
        CLIP_RECOMMENDATIONS=os.environ.get("CLIP_RECOMMENDATIONS", "true"),
        CLIP_SCRIPTS=os.environ.get("CLIP_SCRIPTS", "true"),
        CLIP_CLEAN=os.environ.get("CLIP_CLEAN", "true"),
        DATABASE_URL="sqlite:///" + (STATE / "app.db").as_posix(),
        UPLOAD_DIR=str(STATE / "uploads"), CLIP_MEDIA_ROOT=str(MEDIA),
        FERNET_KEY=keys["fernet"], JWT_SECRET_KEY=keys["jwt"],
        INITIAL_ADMIN_USERNAME="admin", INITIAL_ADMIN_PASSWORD=keys["password"],
        SCHEDULER_ENABLED="false", FEISHU_PUSH_ENABLED="false",
        CORS_ORIGINS=f"http://127.0.0.1:{PORT}",
    )


def prepare() -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    from app.database import SessionLocal
    from app.models.auth import Brand, BrandSpu
    from app.seed import run_seed
    from sqlalchemy import select

    run_seed()
    marker = STATE / "initialized"
    if not marker.exists():
        with SessionLocal.begin() as session:
            if session.scalar(select(Brand.id).where(Brand.code == "LOCAL_CLIP")) is None:
                brand = Brand(code="LOCAL_CLIP", name="本地试片", logo_text="试", sort_order=-1)
                session.add(brand)
                session.flush()
                session.add(BrandSpu(brand_id=brand.id, name="遮瑕液"))
        marker.touch()


def serve() -> None:
    import uvicorn
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    from app.main import app

    if "/api/v1/clip-lab/sources" not in app.openapi()["paths"]:
        raise RuntimeError("Clip lab routes were not registered.")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/__clip_lab", include_in_schema=False)
    def check_local() -> dict:
        return {"name": "hongmai-clip-lab", "worker": worker.poll() is None}

    @app.get("/{path:path}", include_in_schema=False)
    def ui(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(DIST / "index.html", headers={"Cache-Control": "no-store"})

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, timeout_graceful_shutdown=5))
    STOP.unlink(missing_ok=True)
    with (STATE / "worker.log").open("ab") as output:
        worker = subprocess.Popen(
            [sys.executable, "-u", "-m", "app.clip_worker", "--local"], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=output, stderr=output,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def monitor() -> None:
            while not server.should_exit and not STOP.exists() and worker.poll() is None:
                time.sleep(0.5)
            server.should_exit = True

        threading.Thread(target=monitor, daemon=True).start()
        try:
            server.run()
        finally:
            # Let the worker finish a possible paid request and save its task ID.
            worker.stdin.close()
            worker.wait()
            STOP.unlink(missing_ok=True)


if __name__ == "__main__":
    os.chdir(ROOT)
    configure()
    # Keep exclusive ownership until both the listener and its worker have exited.
    with (STATE / "instance.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SystemExit("Clip lab is already running or finishing a previous task.") from None
        prepare()
        serve()
