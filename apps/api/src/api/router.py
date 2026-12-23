from fastapi import APIRouter

from ..core.config import API_PREFIX
from . import chat, health

api_router = APIRouter()
api_router.include_router(health.router, prefix=API_PREFIX)
api_router.include_router(chat.router)
