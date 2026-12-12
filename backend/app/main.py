from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import dependency_check, security_config
from app.routes.auth import router as auth_router
from app.routes.pull_requests import router as pull_requests_router
from app.routes.repositories import router as repositories_router
from app.routes.webhooks import router as webhooks_router
from app.routes.retrieval import install_error_handlers, router as retrieval_router
from app.routes.usage import router as usage_router

app = FastAPI(
    title="PR Sentinel API",
    description="AI-powered automated pull request verification",
    version="1.0.0"
)

security_config.validate()      # refuse to start with insecure cookies or a wildcard CORS origin
_dependencies = dependency_check.enforce()      # refuse to start in an environment that cannot load every extractor

app.add_middleware(
    CORSMiddleware,
    allow_origins=security_config.allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(repositories_router)
app.include_router(retrieval_router)
app.include_router(pull_requests_router)
app.include_router(webhooks_router)
app.include_router(usage_router)
install_error_handlers(app)


@app.get("/")
def home():
    return {"message": "PR Sentinel API is running"}


@app.get("/api/health")
def health():
    return {"status": "healthy", "dependencies": "ok" if _dependencies.ok else "degraded"}