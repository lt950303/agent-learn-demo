from fastapi import APIRouter

from ..core.config import get_provider
from ..schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse(status="ok", model=get_provider().default_model)
