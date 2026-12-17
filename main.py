
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="NEXORA Cloud Notebook",
    description="An online Python notebook platform",
    version="1.0.0"
)

# Serve frontend assets
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

STATIC_DIR.mkdir(exist_ok=True)
TEMPLATES_DIR.mkdir(exist_ok=True)

app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static"
)


class CodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=20000)


@app.get("/")
async def home():
    index_file = TEMPLATES_DIR / "index.html"

    if not index_file.exists():
        return {
            "application": "NEXORA Cloud Notebook",
            "status": "online",
            "message": "Frontend is being configured."
        }

    return FileResponse(index_file)


@app.get("/api/health")
async def health():
    return {
        "status": "online",
        "application": "NEXORA Cloud Notebook",
        "version": "1.0.0"
    }


@app.post("/api/run")
async def run_code(request: CodeRequest):
    # Execution will be connected to an isolated
    # cloud Python sandbox in a later development step.

    return {
        "success": False,
        "status": "sandbox_not_configured",
        "message": (
            "Python execution sandbox is not connected yet."
        )
    }


@app.get("/api/info")
async def info():
    return {
        "name": "NEXORA Cloud Notebook",
        "features": [
            "Python code editor",
            "Multiple notebook cells",
            "Cloud execution",
            "Output display",
            "Notebook management",
            "AI coding assistant"
        ]
    }
