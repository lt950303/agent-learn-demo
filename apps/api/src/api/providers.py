from fastapi import APIRouter
from llm_gateway import provider_ids

from ..core.config import get_provider
from ..schemas.providers import ProviderInfo

router = APIRouter(tags=["providers"])


@router.get("/providers")
async def providers() -> list[ProviderInfo]:
    """List registered choices without contacting an upstream or exposing credentials."""
    catalog = []
    for provider_id in provider_ids():
        provider = get_provider(provider_id)
        catalog.append(
            ProviderInfo(
                id=provider.id,
                name=provider.name,
                default_model=provider.default_model,
                models=[model.id for model in provider.models],
            )
        )
    return catalog
