"""Dépendances FastAPI partagées (injectables / surchargeables en test)."""
from functools import lru_cache

from api.core.config import settings
from api.services.store import DossierStore


@lru_cache(maxsize=1)
def get_store() -> DossierStore:
    return DossierStore(settings.store_path)
