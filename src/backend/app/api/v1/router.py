from fastapi import APIRouter

from app.api.v1.endpoints.collect import router as collect_router
from app.api.v1.endpoints.hub import router
from app.api.v1.endpoints.payment_cases import router as payment_router

api_router = APIRouter()
api_router.include_router(router)
api_router.include_router(payment_router)
api_router.include_router(collect_router)
