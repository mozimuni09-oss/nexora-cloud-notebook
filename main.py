
import asyncio
import os
import json
import logging
import base64
import binascii
from pathlib import Path, PurePosixPath

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from google import genai
from google.genai import types


# ==========================================
# CONFIGURATION
# ==========================================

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

GEMINI_FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL",
    "gemini-2.5-flash"
)

MAX_IMAGE_BYTES = 5 * 1024 * 1024

ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp"
}

app = FastAPI(
    title="NEXORA AI BUILDER",
    description="AI-powered application creation platform",
    version="3.1.0"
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

    image_base64: str | None = Field(
        default=None,
        max_length=7_000_000
    )

    image_mime_type: str | None = None


class ProjectFile(BaseModel):
    path: str
    content: str


class GeneratedProject(BaseModel):
    name: str
    description: str
    files: list[ProjectFile]


class AIEditRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=8000)

    files: list[ProjectFile] = Field(
        min_length=1,
        max_length=30
    )


class AIEditResult(BaseModel):
    summary: str
    files: list[ProjectFile]


# ==========================================
# AI INSTRUCTIONS
# ==========================================

SYSTEM_INSTRUCTION = """
You are NEXORA, a professional AI software engineering agent.

Build usable software projects from natural-language descriptions.

RULES:
1. Return valid JSON matching the supplied response schema.
2. Generate complete, working source files.
3. Use clean, maintainable code.
4. Build polished, responsive interfaces.
5. Make interactions functional.
6. Never pretend an external service is connected when it is not.
7. Use environment variables for secrets.
8. Never include real API keys or passwords.
9. Do not generate malicious software.
10. Prefer simple, reliable project structures.
11. Normally generate 4 to 8 files.
12. Keep projects compact.

For website projects, normally use HTML, CSS and JavaScript.

When a reference screenshot is provided:
- Analyze its visual layout and structure.
- Identify its colors, typography and spacing.
- Recreate its major sections and components.
- Match its visual appearance as closely as practical.
- Make the result responsive on mobile and desktop.
- Do not copy proprietary logos or personal branding.
- Create original content and branding when requested.
"""


EDIT_INSTRUCTION = """
You are NEXORA's AI Editing Agent.

You are editing an EXISTING software project.

The user will provide:
1. Existing project files.
2. An instruction describing the requested changes.

IMPORTANT:
- Understand the existing project before editing.
- Preserve the existing architecture and coding style.
- Change only files necessary to complete the request.
- Do not unnecessarily rewrite unrelated files.
- Preserve existing working features.
- Return the COMPLETE updated content of every changed file.
- You may create a new file when genuinely necessary.
- Never return unchanged files.
- Never return explanations inside file content.
- Include a concise summary of the changes.
- Return valid JSON matching the supplied schema.
"""


# ==========================================
# SHARED HELPERS
# ==========================================

def get_client():

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="GEMINI_API_KEY is missing from Render."
        )

    return genai.Client(api_key=api_key)


def is_temporary_gemini_error(error):

    error_text = str(error).lower()

    temporary_codes = (
        "429",
        "500",
        "502",
        "503",
        "504"
    )

    temporary_terms = (
        "unavailable",
        "resource_exhausted",
        "rate limit",
        "high demand",
        "temporarily",
        "internal server error"
    )

    return (
        any(code in error_text for code in temporary_codes)
        or any(term in error_text for term in temporary_terms)
    )


async def generate_with_fallback(client, contents, config):

    models = list(dict.fromkeys([
        GEMINI_MODEL,
        GEMINI_FALLBACK_MODEL
    ]))

    last_error = None

    for model in models:

        for attempt in range(3):

            try:

                logger.info(
                    "Gemini request: model=%s attempt=%s",
                    model,
                    attempt + 1
                )

                response = await client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config
                )

                logger.info(
                    "Gemini response received from %s",
                    model
                )

                return response

            except Exception as error:

                last_error = error

                if not is_temporary_gemini_error(error):

                    logger.exception(
                        "Non-retryable Gemini error on %s",
                        model
                    )

                    raise

                logger.warning(
                    "Temporary Gemini error on %s: %s",
                    model,
                    error
                )

                if attempt < 2:

                    delay = 2 ** attempt

                    logger.info(
                        "Retrying Gemini in %s seconds",
                        delay
                    )

                    await asyncio.sleep(delay)

                else:

                    logger.warning(
                        "All attempts failed for %s",
                        model
                    )

    logger.error(
        "All Gemini models failed. Last error: %s",
        last_error
    )

    raise last_error


def get_finish_reason(response):

    try:

        candidate = response.candidates[0]
        reason = candidate.finish_reason

        return getattr(reason, "name", str(reason))

    except (AttributeError, IndexError, TypeError):

        return "UNKNOWN"


def validate_files(files):

    if not files:
        raise ValueError("No project files were returned.")

    if len(files) > 30:
        raise ValueError("The project contains too many files.")

    seen_paths = set()
    total_size = 0

    for file in files:

        if not file.path or not isinstance(file.content, str):
            raise ValueError("A project file is invalid.")

        path = PurePosixPath(file.path)

        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in file.path
            or ":" in file.path
            or len(file.path) > 150
        ):

            raise ValueError(
                "An invalid file path was generated."
            )

        if file.path in seen_paths:

            raise ValueError(
                "Duplicate file paths were generated."
            )

        seen_paths.add(file.path)

        if len(file.content) > 80000:

            raise ValueError(
                f"Generated file is too large: {file.path}"
            )

        total_size += len(file.content)

    if total_size > 250000:

        raise ValueError(
            "The project is too large."
        )

    return files


def decode_reference_image(request):

    if not request.image_base64:
        return None

    mime_type = request.image_mime_type

    if mime_type not in ALLOWED_IMAGE_TYPES:

        raise HTTPException(
            status_code=400,
            detail="Use a PNG, JPG or WebP screenshot."
        )

    try:

        image_data = base64.b64decode(
            request.image_base64,
            validate=True
        )

    except (ValueError, binascii.Error):

        raise HTTPException(
            status_code=400,
            detail="The uploaded image is invalid."
        )

    if not image_data or len(image_data) > MAX_IMAGE_BYTES:

        raise HTTPException(
            status_code=413,
            detail="The screenshot must be smaller than 5 MB."
        )

    return types.Part.from_bytes(
        data=image_data,
        mime_type=mime_type
    )


# ==========================================
# AI PROJECT GENERATION
# ==========================================

@app.post("/api/ai/generate")
async def generate_project(request: AIProjectRequest):

    image_part = decode_reference_image(request)

    contents = [
        (
            "Build this application. Generate a complete, "
            "compact implementation with all essential files.\n\n"
            f"User request:\n{request.prompt}"
        )
    ]

    if image_part:

        contents.append(
            "Use this uploaded screenshot as the visual design reference."
        )

        contents.append(image_part)

    try:

        async with get_client().aio as client:

            response = await generate_with_fallback(
                client=client,
                contents=contents,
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
            "Generation finished: %s",
            finish_reason
        )

        if finish_reason == "MAX_TOKENS":

            raise HTTPException(
                status_code=502,
                detail="The generated project was too large. Simplify the request."
            )

        try:

            project = GeneratedProject.model_validate_json(
                response.text
            )

            validate_files(project.files)

        except Exception as error:

            logger.warning(
                "Project validation failed: %s",
                error
            )

            raise HTTPException(
                status_code=502,
                detail="Gemini returned an incomplete or invalid project. Please try again."
            )

        return {
            "success": True,
            "message": "NEXORA generated your project successfully.",
            "project": project.model_dump()
        }

    except HTTPException:
        raise

    except Exception:

        logger.exception(
            "NEXORA generation failed"
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "Gemini generation failed after retrying "
                "the available models. Check Render logs "
                "and verify your configured model names."
            )
        )


# ==========================================
# AI EDITING AGENT
# ==========================================

@app.post("/api/ai/edit")
async def edit_project(request: AIEditRequest):

    try:

        validate_files(request.files)

        project_context = json.dumps(
            [file.model_dump() for file in request.files],
            ensure_ascii=False
        )

        prompt = f"""
USER REQUEST:
{request.prompt}

EXISTING PROJECT FILES:
{project_context}

Edit this existing project according to the user's request.
Return only files that actually need changes.
"""

        async with get_client().aio as client:

            response = await generate_with_fallback(
                client=client,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=EDIT_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=AIEditResult,
                    temperature=0.2,
                    max_output_tokens=24000
                )
            )

        if not response.text:

            raise HTTPException(
                status_code=502,
                detail="The AI returned an empty editing response."
            )

        if get_finish_reason(response) == "MAX_TOKENS":

            raise HTTPException(
                status_code=502,
                detail="The edit was too large. Try a smaller change."
            )

        try:

            result = AIEditResult.model_validate_json(
                response.text
            )

            validate_files(result.files)

        except Exception as error:

            logger.warning(
                "AI edit validation failed: %s",
                error
            )

            raise HTTPException(
                status_code=502,
                detail="The AI returned an incomplete edit. Please try again."
            )

        return {
            "success": True,
            "summary": result.summary,
            "updated_files": [
                file.model_dump()
                for file in result.files
            ]
        }

    except HTTPException:
        raise

    except Exception:

        logger.exception(
            "NEXORA AI editing failed"
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "AI editing failed after retrying "
                "the available models. Check Render logs."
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
# HOME
# ==========================================

@app.get("/")
async def home():

    index_file = TEMPLATES_DIR / "index.html"

    if not index_file.exists():

        return {
            "application": "NEXORA AI BUILDER",
            "status": "online"
        }

    return FileResponse(index_file)


# ==========================================
# HEALTH CHECK
# ==========================================

@app.get("/api/health")
async def health():

    return {
        "status": "online",
        "application": "NEXORA AI BUILDER",
        "version": "3.1.0",
        "ai_engine": "Gemini",
        "ai_configured": bool(
            os.getenv("GEMINI_API_KEY")
        ),
        "primary_model": GEMINI_MODEL,
        "fallback_model": GEMINI_FALLBACK_MODEL,
        "screenshot_generation": True,
        "ai_editing": True,
        "execution": "OnlineCompiler",
        "execution_configured": bool(
            os.getenv("ONLINECOMPILER_API_KEY")
        )
    }


# ==========================================
# APPLICATION INFORMATION
# ==========================================

@app.get("/api/info")
async def info():

    return {
        "name": "NEXORA AI BUILDER",
        "version": "3.1.0",
        "features": [
            "AI application generation",
            "Screenshot-to-website generation",
            "AI editing agent",
            "Multi-file project generation",
            "Python cloud execution",
            "Live preview foundation",
            "Gemini automatic retries",
            "Gemini fallback model"
        ]
    }
