from __future__ import annotations

from fastapi import APIRouter, FastAPI

from app.api.v1.announcements import router as announcements_router
from app.api.v1.automation import router as automation_router
from app.api.v1.brands import router as brands_router
from app.api.v1.clip_lab import router as clip_lab_router
from app.api.v1.clip_library import router as clip_library_router
from app.api.v1.clip_precheck import router as clip_precheck_router
from app.api.v1.clip_remix import router as clip_remix_router
from app.api.v1.clip_studio import router as clip_studio_router
from app.api.v1.comments import router as comments_router
from app.api.v1.feishu import router as feishu_router
from app.api.v1.live import router as live_router
from app.api.v1.materials import router as materials_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.packaging import router as packaging_router
from app.api.v1.visibility import router as visibility_router


def register_module_routers(app: FastAPI) -> None:
    module_router = APIRouter(prefix="/api/v1")
    module_router.include_router(brands_router)
    module_router.include_router(clip_lab_router)
    module_router.include_router(clip_library_router)
    module_router.include_router(clip_precheck_router)
    module_router.include_router(clip_remix_router)
    module_router.include_router(clip_studio_router)
    module_router.include_router(live_router)
    module_router.include_router(feishu_router)
    module_router.include_router(materials_router)
    module_router.include_router(comments_router)
    module_router.include_router(packaging_router)
    module_router.include_router(automation_router)
    module_router.include_router(visibility_router)
    module_router.include_router(notifications_router)
    module_router.include_router(announcements_router)
    app.include_router(module_router)
