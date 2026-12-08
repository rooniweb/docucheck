from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.routers import dossiers, reviews

app = FastAPI(
    title="DocuCheck API",
    description=(
        "Contrôle automatisé de dossiers d'inscription — parsing Docling, extraction LLM, "
        "vérification par règles, décision avec score de confiance, file de revue humaine "
        "et piste d'audit."
    ),
    version="0.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(dossiers.router)
app.include_router(reviews.router)


@app.get("/")
async def root():
    return {
        "service": "DocuCheck API",
        "docs": "/docs",
        "health": "/dossiers/health",
        "reviews": "/reviews",
    }
