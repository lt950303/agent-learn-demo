from fastapi import APIRouter

from ..core.config import DeepSeekSettings
from ..schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse(status="ok", model=DeepSeekSettings().model)
