from fastapi import APIRouter

from .billing_routes import router as billing_router
from .bootstrap_routes import router as bootstrap_router
from .eb_routes import router as eb_router
from .shop_routes import router as shop_router
from .upload_routes import router as upload_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(bootstrap_router)
api_v1_router.include_router(upload_router)
api_v1_router.include_router(shop_router)
api_v1_router.include_router(eb_router)
api_v1_router.include_router(billing_router)

__all__ = ["api_v1_router"]

