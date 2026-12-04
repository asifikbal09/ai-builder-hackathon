from fastapi import APIRouter

from app.modules.catalog.router import router as catalog_router
from app.modules.incidents.router import router as incidents_router
from app.modules.learn.router import router as learn_router
from app.modules.observe.router import router as observe_router
from app.modules.ops.router import router as ops_router
from app.modules.remediation.router import router as remediation_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(catalog_router)
api_router.include_router(incidents_router)
api_router.include_router(learn_router)
api_router.include_router(observe_router)
api_router.include_router(ops_router)
api_router.include_router(remediation_router)
