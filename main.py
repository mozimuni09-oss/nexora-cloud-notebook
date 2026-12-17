
import os
import json
import logging
from pathlib import Path, PurePosixPath

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from google import genai
from google.genai import types

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("nexora")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

STATIC_DIR.mkdir(exist_ok=True)
TEMPLATES_DIR.mkdir(exist_ok=True)

ONLINECOMPILER_URL = (
    "https://api.onlinecompiler.io/api/run-code-sync/"
)

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-3.8-flash"
)

app = FastAPI(
    title="NEXORA AI BUILDER",
    description="AI-powered application creation platform",
    version="2.1.0"
)

app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static"
)


# ==========================================
# REQUEST MODELS
# ==========================================

class CodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=20000)
    input: str = Field(default="", max_length=50000)


class AIProjectRequest(BaseModel):
    prompt: str = Field(min_length=5, max_length=8000)


class ProjectFile(BaseModel):
    path: str
    content: str


class GeneratedProject(BaseModel):
    name: str
    description: str
    files: list[ProjectFile]


# ==========================================
# AI PROJECT GENERATION ENGINE
# ==========================================

SYSTEM_INSTRUCTION = """
You are NEXORA, a professional AI software engineering agent.

Build usable software projects from natural-language descriptions.

IMPORTANT OUTPUT RULES:

1. Return valid JSON matching the supplied response schema.
2. Never return Markdown fences or explanations outside JSON.
3. Generate complete, working source files.
4. Prefer simple, reliable project structures.
5. For ordinary websites, use HTML, CSS and JavaScript.
6. Include responsive layouts and functional interactions.
7. Generate only the files actually needed.
8. Normally generate 4 to 8 files, not dozens.
9. Keep code efficient and avoid unnecessary repetition.
10. Do not generate huge documentation files.
11. Never use placeholder code for essential functionality.
12. Never pretend an external service is connected when it is not.
13. Use environment variables for secrets.
14. Never include real API keys or passwords.
15. Do not generate malicious software.

For a website, normally include:
- index.html
- style.css
- script.js
- Any additional files genuinely required.

Keep the project compact enough to return as complete JSON.
"""


def get_finish_reason(response):
    try:
        candidate = response.candidates[0]
        reason = candidate.finish_reason
        return getattr(reason, "name", str(reason))
    except (AttributeError, IndexError, TypeError):
        return "UNKNOWN"


def validate_project(project):
    if not project.files:
        raise ValueError("The AI did not generate any project files.")

    if len(project.files) > 30:
        raise ValueError("The project contains too many files.")

    total_size = 0
    seen_paths = set()

    for file in project.files:
        if not file.path:
            raise ValueError("A generated file has no path.")

        path = PurePosixPath(file.path)

        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in file.path
            or ":" in file.path
        ):
            raise ValueError("The AI generated an invalid file path.")

        if file.path in seen_paths:
            raise ValueError("The AI generated duplicate file paths.")

        seen_paths.add(file.path)

        if len(file.content) > 80000:
            raise ValueError(
                f"Generated file is too large: {file.path}"
            )

        total_size += len(file.content)

    if total_size > 250000:
        raise ValueError("The generated project is too large.")

    return project


@app.post("/api/ai/generate")
async def generate_project(request: AIProjectRequest):

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="GEMINI_API_KEY is missing from Render."
        )

    try:
        async with genai.Client(api_key=api_key).aio as client:

            response = await client.models.generate_content(
                model=GEMINI_MODEL,
                contents=(
                    "Build this application. Generate a complete, "
                    "compact implementation with all essential files.\n\n"
                    + request.prompt
                ),
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=GeneratedProject,
                    temperature=0.3,
                    max_output_tokens=24000
                )
            )

        if not response.text:
            raise HTTPException(
                status_code=502,
                detail="Gemini returned an empty response."
            )

        finish_reason = get_finish_reason(response)

        logger.info(
            "Gemini generation finished with reason: %s",
            finish_reason
        )

        if finish_reason == "MAX_TOKENS":
            raise HTTPException(
                status_code=502,
                detail=(
                    "The generated project was too large for one response. "
                    "Please simplify your request and try again."
                )
            )

        try:
            project = GeneratedProject.model_validate_json(
                response.text
            )
        except Exception as parse_error:
            logger.warning(
                "Gemini returned incomplete or invalid JSON: %s",
                str(parse_error)
            )

            raise HTTPException(
                status_code=502,
                detail=(
                    "Gemini generated an incomplete project response. "
                    "Please try again with a shorter project description."
                )
            )

        try:
            project = validate_project(project)
        except ValueError as validation_error:
            raise HTTPException(
                status_code=502,
                detail=str(validation_error)
            )

        return {
            "success": True,
            "message": "NEXORA generated your project successfully.",
            "project": project.model_dump()
        }

    except HTTPException:
        raise

    except Exception:
        logger.exception("NEXORA AI generation failed")

        raise HTTPException(
            status_code=502,
            detail=(
                "Gemini generation failed. Check the Render logs "
                "for the underlying error."
            )
        )


# ==========================================
# PYTHON CLOUD EXECUTION
# ==========================================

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
                detail="OnlineCompiler rejected your API key."
            )

        if response.status_code == 429:
            raise HTTPException(
                status_code=429,
                detail="OnlineCompiler API limit reached."
            )

        if response.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"OnlineCompiler returned HTTP "
                    f"{response.status_code}."
                )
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
            message += ("\n" if message else "") + error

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


# ==========================================
# HEALTH AND INFORMATION
# ==========================================

@app.get("/")
async def home():

    index_file = TEMPLATES_DIR / "index.html"

    if not index_file.exists():
        return {
            "application": "NEXORA AI BUILDER",
            "status": "online",
            "message": "AI builder frontend is being developed."
        }

    return FileResponse(index_file)


@app.get("/api/health")
async def health():

    return {
        "status": "online",
        "application": "NEXORA AI BUILDER",
        "version": "2.1.0",
        "ai_engine": "Gemini",
        "ai_configured": bool(os.getenv("GEMINI_API_KEY")),
        "execution": "OnlineCompiler",
        "execution_configured": bool(
            os.getenv("ONLINECOMPILER_API_KEY")
        )
    }


@app.get("/api/info")
async def info():

    return {
        "name": "NEXORA AI BUILDER",
        "features": [
            "AI application generation",
            "Multi-file project generation",
            "Python cloud execution",
            "AI engineering engine",
            "Project workspace foundation",
            "Live preview foundation",
            "Application deployment foundation"
        ]
    }
