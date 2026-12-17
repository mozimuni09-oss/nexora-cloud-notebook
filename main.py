
import os
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent

STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

STATIC_DIR.mkdir(exist_ok=True)
TEMPLATES_DIR.mkdir(exist_ok=True)

app = FastAPI(
    title="NEXORA Cloud Notebook",
    description="Online Python notebook platform",
    version="1.1.0"
)

app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static"
)

ONLINECOMPILER_URL = (
    "https://api.onlinecompiler.io/api/run-code-sync/"
)


class CodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=20000)
    input: str = Field(default="", max_length=50000)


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
        "version": "1.1.0",
        "execution": "OnlineCompiler"
    }


@app.post("/api/run")
async def run_code(request: CodeRequest):

    api_key = os.getenv("ONLINECOMPILER_API_KEY")

    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="ONLINECOMPILER_API_KEY is missing from Render."
        )

    payload = {
        "compiler": "python-3.14",
        "code": request.code,
        "input": request.input,
        "time_limit": 10
    }

    headers = {
        "Authorization": api_key,
        "Content-Type": "application/json"
    }

    try:
        async with httpx.AsyncClient(timeout=40.0) as client:

            response = await client.post(
                ONLINECOMPILER_URL,
                headers=headers,
                json=payload
            )

        if response.status_code in (401, 403):
            raise HTTPException(
                status_code=502,
                detail="OnlineCompiler rejected your API key. Check your Render environment variable."
            )

        if response.status_code == 429:
            raise HTTPException(
                status_code=429,
                detail="OnlineCompiler API limit reached. Please try again later."
            )

        if response.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"OnlineCompiler returned HTTP {response.status_code}."
            )

        result = response.json()

        if not isinstance(result, dict):
            raise HTTPException(
                status_code=502,
                detail="OnlineCompiler returned an unexpected response."
            )

        output = result.get("output") or ""
        error = result.get("error") or ""
        exit_code = result.get("exit_code")

        success = (
            result.get("status") == "success"
            and exit_code == 0
        )

        message = output

        if error:
            message = (
                message + ("\n" if message else "") + error
            )

        if not message:
            message = (
                "Execution completed successfully."
                if success
                else f"Execution failed. Exit code: {exit_code}"
            )

        return {
            "success": success,
            "status": result.get("status", "unknown"),
            "output": output,
            "error": error,
            "message": message,
            "exit_code": exit_code,
            "time": result.get("time"),
            "memory": result.get("memory")
        }

    except HTTPException:
        raise

    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="Execution timed out. Please try again."
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="Could not connect to OnlineCompiler."
        )

    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="OnlineCompiler returned invalid JSON."
        )


@app.get("/api/info")
async def info():
    return {
        "name": "NEXORA Cloud Notebook",
        "features": [
            "Python code editor",
            "Multiple notebook cells",
            "Cloud Python execution",
            "Output display",
            "Error display",
            "Notebook management",
            "AI coding assistant"
        ]
    }
