
import asyncio
import os
import json
import logging
import base64
import binascii
import hashlib
import re
import mimetypes
import time

from pathlib import Path, PurePosixPath

import httpx

from fastapi import FastAPI, HTTPException, Request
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

CLOUDFLARE_API_BASE = (
    "https://api.cloudflare.com/client/v4"
)

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-3.8-flash"
)

GEMINI_FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL",
    "gemini-3.5-flash-lite"
)

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PUBLISH_FILES = 30
MAX_PUBLISH_SIZE = 250000

ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp"
}

publish_requests = {}

app = FastAPI(
    title="NEXORA AI BUILDER",
    description="AI-powered application creation platform",
    version="3.3.0"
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


class PublishRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)

    project_id: str | None = Field(
        default=None,
        max_length=120
    )

    files: list[ProjectFile] = Field(
        min_length=1,
        max_length=30
    )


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

    if len(files) > MAX_PUBLISH_FILES:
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

        total_size += len(file.content.encode("utf-8"))

    if total_size > MAX_PUBLISH_SIZE:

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
# CLOUDFLARE HELPERS
# ==========================================

def get_cloudflare_credentials():

    token = os.getenv("CLOUDFLARE_API_TOKEN")
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")

    if not token or not account_id:

        raise HTTPException(
            status_code=500,
            detail=(
                "Cloudflare publishing is not configured. "
                "Check CLOUDFLARE_API_TOKEN and "
                "CLOUDFLARE_ACCOUNT_ID in Render."
            )
        )

    return token, account_id


def cloudflare_error_message(data):

    errors = data.get("errors", [])

    if errors:

        messages = [
            str(item.get("message", "Unknown Cloudflare error"))
            for item in errors
        ]

        return "; ".join(messages)[:1000]

    return "Cloudflare returned an unsuccessful response."


def make_pages_project_name(name, project_id=None):

    clean_name = re.sub(
        r"[^a-z0-9-]+",
        "-",
        name.lower()
    ).strip("-")

    if not clean_name:
        clean_name = "application"

    identity = project_id or name

    identity_hash = hashlib.sha256(
        identity.encode("utf-8")
    ).hexdigest()[:8]

    return (
        f"nexora-{clean_name[:35]}-{identity_hash}"
    )[:58].rstrip("-")


def get_asset_hash(file_path, content):

    extension = (
        PurePosixPath(file_path)
        .suffix.lower()
        .lstrip(".")
    )

    encoded_content = base64.b64encode(content)

    hash_input = (
        encoded_content + extension.encode("utf-8")
    )

    return hashlib.blake2s(
        hash_input,
        digest_size=16
    ).hexdigest()


def get_content_type(file_path):

    content_type, _ = mimetypes.guess_type(file_path)

    return content_type or "application/octet-stream"


async def cloudflare_json_request(
    client,
    method,
    url,
    headers,
    **kwargs
):

    logger.info(
        "Cloudflare request: method=%s endpoint=%s",
        method,
        url.replace(CLOUDFLARE_API_BASE, "")
    )

    try:

        response = await client.request(
            method,
            url,
            headers=headers,
            **kwargs
        )

    except httpx.TimeoutException:

        raise HTTPException(
            status_code=504,
            detail="Cloudflare request timed out. Please try again."
        )

    except httpx.RequestError:

        logger.exception("Cloudflare connection error")

        raise HTTPException(
            status_code=502,
            detail="Could not connect to Cloudflare."
        )

    try:
        data = response.json()

    except ValueError:

        logger.error(
            "Cloudflare returned non-JSON response: status=%s",
            response.status_code
        )

        raise HTTPException(
            status_code=502,
            detail="Cloudflare returned an invalid response."
        )

    if response.status_code >= 400 or not data.get("success"):

        logger.error(
            "Cloudflare API error: method=%s endpoint=%s status=%s response=%s",
            method,
            url.replace(CLOUDFLARE_API_BASE, ""),
            response.status_code,
            json.dumps(data)[:3000]
        )

        raise HTTPException(
            status_code=502,
            detail=cloudflare_error_message(data)
        )

    return data


async def get_or_create_pages_project(
    client,
    account_id,
    project_name,
    api_headers
):

    project_url = (
        f"{CLOUDFLARE_API_BASE}/accounts/"
        f"{account_id}/pages/projects/{project_name}"
    )

    try:

        response = await client.get(
            project_url,
            headers=api_headers
        )

    except httpx.TimeoutException:

        raise HTTPException(
            status_code=504,
            detail="Cloudflare project lookup timed out."
        )

    except httpx.RequestError:

        raise HTTPException(
            status_code=502,
            detail="Could not connect to Cloudflare."
        )

    if response.status_code == 200:

        try:
            data = response.json()

        except ValueError:

            raise HTTPException(
                status_code=502,
                detail="Cloudflare returned invalid project data."
            )

        if not data.get("success"):

            raise HTTPException(
                status_code=502,
                detail=cloudflare_error_message(data)
            )

        return data.get("result", {})

    if response.status_code != 404:

        try:
            data = response.json()
        except ValueError:
            data = {}

        logger.error(
            "Cloudflare project lookup failed: status=%s response=%s",
            response.status_code,
            json.dumps(data)[:2000]
        )

        raise HTTPException(
            status_code=502,
            detail=cloudflare_error_message(data)
        )

    create_url = (
        f"{CLOUDFLARE_API_BASE}/accounts/"
        f"{account_id}/pages/projects"
    )

    create_data = await cloudflare_json_request(
        client,
        "POST",
        create_url,
        api_headers,
        json={
            "name": project_name,
            "production_branch": "main"
        }
    )

    return create_data.get("result", {})


def check_publish_rate_limit(request):

    client_host = (
        request.client.host
        if request.client
        else "unknown"
    )

    now = time.time()

    previous = publish_requests.get(client_host, [])

    previous = [
        timestamp
        for timestamp in previous
        if now - timestamp < 3600
    ]

    if len(previous) >= 5:

        raise HTTPException(
            status_code=429,
            detail=(
                "Publishing limit reached. "
                "Please try again later."
            )
        )

    previous.append(now)

    publish_requests[client_host] = previous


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
                    max_output_tokens=60000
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
                detail=(
                    "The generated project was too large. "
                    "Simplify the request."
                )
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
                detail=(
                    "Gemini returned an incomplete or invalid "
                    "project. Please try again."
                )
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
                detail=(
                    "The AI returned an incomplete edit. "
                    "Please try again."
                )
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
# CLOUDFLARE PAGES PUBLISHING
# ==========================================

@app.post("/api/publish")
async def publish_project(
    request: PublishRequest,
    http_request: Request
):

    check_publish_rate_limit(http_request)

    try:

        validate_files(request.files)

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    if not any(
        file.path == "index.html"
        for file in request.files
    ):

        raise HTTPException(
            status_code=400,
            detail=(
                "Your application needs a root index.html "
                "file before it can be published."
            )
        )

    token, account_id = get_cloudflare_credentials()

    project_name = make_pages_project_name(
        request.name,
        request.project_id
    )

    api_headers = {
        "Authorization": f"Bearer {token}"
    }

    try:

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(90.0)
        ) as client:

            # ----------------------------------
            # 1. CREATE OR FIND PROJECT
            # ----------------------------------

            project_result = await get_or_create_pages_project(
                client=client,
                account_id=account_id,
                project_name=project_name,
                api_headers=api_headers
            )

            # ----------------------------------
            # 2. REQUEST UPLOAD TOKEN
            # ----------------------------------

            upload_token_url = (
                f"{CLOUDFLARE_API_BASE}/accounts/"
                f"{account_id}/pages/projects/"
                f"{project_name}/upload-token"
            )

            token_data = await cloudflare_json_request(
                client,
                "GET",
                upload_token_url,
                api_headers
            )

            upload_jwt = (
                token_data.get("result", {}).get("jwt")
            )

            if not upload_jwt:

                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Cloudflare did not provide "
                        "an asset upload token."
                    )
                )

            upload_headers = {
                "Authorization": f"Bearer {upload_jwt}",
                "Content-Type": "application/json"
            }

            # ----------------------------------
            # 3. PREPARE ASSETS AND MANIFEST
            # ----------------------------------

            manifest = {}
            assets = []
            deployment_files = []

            special_files = {
                "_headers",
                "_redirects",
                "_routes.json",
                "_worker.js",
                "_worker.bundle",
                "functions-filepath-routing-config.json"
            }

            for file in request.files:

                file_path = file.path
                content = file.content.encode("utf-8")

                if file_path in special_files:

                    deployment_files.append((
                        file_path,
                        (
                            file_path,
                            content,
                            get_content_type(file_path)
                        )
                    ))

                    continue

                asset_hash = get_asset_hash(
                    file_path,
                    content
                )

                manifest["/" + file_path] = asset_hash

                assets.append({
                    "base64": True,
                    "key": asset_hash,
                    "metadata": {
                        "contentType": get_content_type(file_path)
                    },
                    "value": base64.b64encode(
                        content
                    ).decode("ascii")
                })

            if not manifest:

                raise HTTPException(
                    status_code=400,
                    detail="No publishable application assets were found."
                )

            # ----------------------------------
            # 4. UPLOAD ASSETS
            # ----------------------------------

            upload_assets_url = (
                f"{CLOUDFLARE_API_BASE}/pages/assets/upload"
            )

            upload_result = await cloudflare_json_request(
                client,
                "POST",
                upload_assets_url,
                upload_headers,
                json=assets
            )

            upload_counts = upload_result.get("result") or {}

            unsuccessful = upload_counts.get(
                "unsuccessful_keys",
                []
            )

            if unsuccessful:

                logger.error(
                    "Cloudflare asset upload failures: %s",
                    unsuccessful
                )

                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Cloudflare could not upload all "
                        "application assets."
                    )
                )

            # ----------------------------------
            # 5. CREATE PRODUCTION DEPLOYMENT
            # ----------------------------------

            deployment_url = (
                f"{CLOUDFLARE_API_BASE}/accounts/"
                f"{account_id}/pages/projects/"
                f"{project_name}/deployments"
            )

            manifest_text = json.dumps(
                manifest,
                separators=(",", ":")
            )

            # IMPORTANT:
            # Every normal field is supplied as a multipart
            # field with no filename. This forces HTTPX to
            # send multipart/form-data even when there are
            # no special configuration files.

            multipart_fields = [
                (
                    "manifest",
                    (
                        None,
                        manifest_text,
                        "text/plain"
                    )
                ),
                (
                    "branch",
                    (
                        None,
                        "main"
                    )
                ),
                (
                    "commit_message",
                    (
                        None,
                        "Published with NEXORA AI BUILDER"
                    )
                )
            ]

            # Add special Cloudflare files as actual file parts.
            multipart_fields.extend(
                item[1]
                for item in deployment_files
            )

            deployment_result = await cloudflare_json_request(
                client,
                "POST",
                deployment_url,
                api_headers,
                files=multipart_fields
            )

            # ----------------------------------
            # 6. RETURN LIVE URL
            # ----------------------------------

            deployment = deployment_result.get(
                "result",
                {}
            )

            deployment_status = deployment.get(
                "latest_stage",
                {}
            ).get("status")

            deployment_live_url = deployment.get("url")

            project_subdomain = project_result.get(
                "subdomain"
            )

            public_url = (
                f"https://{project_subdomain}.pages.dev"
                if project_subdomain
                else deployment_live_url
            )

            if not public_url:

                public_url = (
                    f"https://{project_name}.pages.dev"
                )

            logger.info(
                "Cloudflare deployment created: project=%s url=%s status=%s",
                project_name,
                deployment_live_url,
                deployment_status
            )

            return {
                "success": True,
                "message": (
                    "Your application was submitted "
                    "to Cloudflare Pages."
                ),
                "project_name": project_name,
                "deployment_id": deployment.get("id"),
                "deployment_status": deployment_status,
                "url": public_url,
                "deployment_url": deployment_live_url,
                "provider": "Cloudflare Pages"
            }

    except HTTPException:
        raise

    except Exception:

        logger.exception(
            "Cloudflare publishing failed"
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "Publishing failed. Check the Render logs "
                "for the exact Cloudflare endpoint error."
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
        "version": "3.3.0",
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
        ),
        "publishing": "Cloudflare Pages",
        "publishing_configured": bool(
            os.getenv("CLOUDFLARE_API_TOKEN")
            and os.getenv("CLOUDFLARE_ACCOUNT_ID")
        )
    }


# ==========================================
# APPLICATION INFORMATION
# ==========================================

@app.get("/api/info")
async def info():

    return {
        "name": "NEXORA AI BUILDER",
        "version": "3.3.0",
        "features": [
            "AI application generation",
            "Screenshot-to-website generation",
            "AI editing agent",
            "Multi-file project generation",
            "Python cloud execution",
            "Live preview foundation",
            "Gemini automatic retries",
            "Gemini fallback model",
            "Cloudflare Pages publishing"
        ]
    }
