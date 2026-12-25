from pydantic import BaseModel


class ProviderInfo(BaseModel):
    id: str
    name: str
    default_model: str
    models: list[str]
