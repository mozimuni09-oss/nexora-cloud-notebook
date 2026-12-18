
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
from types import SimpleNamespace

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

OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PUBLISH_FILES = 30
MAX_PUBLISH_SIZE = 250000

# Generation limits are intentionally separate from publishing limits.
MAX_GENERATED_FILES = 40
MAX_GENERATED_FILE_CHARS = 160000
MAX_GENERATED_PROJECT_SIZE = 1500000
MAX_EDIT_TARGETS = 20
MAX_FILE_OUTPUT_TOKENS = 12000

ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp"
}

publish_requests = {}

app = FastAPI(
    title="NEXORA AI BUILDER",
    description="AI-powered application creation platform",
    version="4.2.0"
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


class PlannedFile(BaseModel):
    path: str
    purpose: str


class ProjectPlan(BaseModel):
    name: str
    description: str
    files: list[PlannedFile]


class GeneratedFileContent(BaseModel):
    content: str


class FileEditOperation(BaseModel):
    old_text: str = Field(min_length=1, max_length=50000)
    new_text: str = Field(max_length=50000)


class FileEditPatch(BaseModel):
    summary: str
    operations: list[FileEditOperation] = Field(min_length=1, max_length=40)


class EditTarget(BaseModel):
    path: str
    reason: str


class AIEditPlan(BaseModel):
    summary: str
    files: list[EditTarget]


class AIEditRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=8000)

    files: list[ProjectFile] = Field(
        min_length=1,
        max_length=MAX_GENERATED_FILES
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


PLANNING_INSTRUCTION = """
You are NEXORA's senior software architect.
Turn the user's request into a practical implementation plan.
Return valid JSON matching ProjectPlan.
List every file required for a complete, working first version.
Prefer a modular, maintainable structure and avoid unnecessary files.
For web apps include a root index.html when appropriate, plus separate
CSS and JavaScript files when useful.
For full-stack apps include backend, dependency, configuration, and
database-related files only when they are genuinely needed.
Use relative safe file paths. Never include secrets.
Keep each file's purpose specific enough that another AI can generate it.
"""


FILE_GENERATION_INSTRUCTION = """
You are NEXORA's senior software engineer generating ONE file in a project.
Return valid JSON matching GeneratedFileContent with the COMPLETE file content.
Follow the project brief, architecture, and this file's assigned purpose.
Make the file functional and consistent with the other planned files.
Do not use placeholder buttons or fake integrations.
Use environment variables for secrets and explain required variables in a
README or configuration example when appropriate.
Do not put Markdown fences around the file content.
"""


EDIT_PLANNING_INSTRUCTION = """
You are NEXORA's codebase analysis and editing planner.
Inspect the user's request and the supplied project file summaries.
Return valid JSON matching AIEditPlan.
Select only files that genuinely need changes, and include new files only
when necessary. Keep the selected list as small as possible.
Do not select unrelated files. If no code change is needed, return an empty
files list and explain why in summary.
"""


FILE_EDITING_INSTRUCTION = """
You are NEXORA's senior software engineer editing ONE file in an existing app.
Return valid JSON matching GeneratedFileContent with the COMPLETE updated
content of this file.
Preserve existing behavior, design, architecture, naming, and integrations
unless the user explicitly asks to change them.
Implement the requested change fully in this file and keep it compatible
with the provided project context. Do not return a diff or Markdown fences.
Never invent credentials or claim an external service is connected.
Keep the result concise and avoid unnecessary rewrites.
"""

PATCH_EDITING_INSTRUCTION = """
You are NEXORA's precise code patch engineer.
A full-file edit exceeded the AI output limit. Return a SMALL set of exact
text replacement operations matching FileEditPatch.
Each operation must contain old_text copied exactly from the existing file
and new_text containing its replacement. Keep each old_text unique in the
original file and make operations independent where possible.
Do not rewrite the entire file. Do not use line numbers, regex, markdown
fences, explanations, or placeholder text. Preserve unrelated code and
existing behavior. Return only the requested code changes.
If the requested change cannot safely be expressed as exact replacements,
return the smallest safe set of operations that implements it.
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


def build_openrouter_messages(contents, system_instruction=None):
    """Convert Gemini-style text/image contents into OpenRouter chat messages."""
    text_parts = []
    image_parts = []

    items = contents if isinstance(contents, (list, tuple)) else [contents]
    for item in items:
        if isinstance(item, str):
            text_parts.append(item)
            continue

        inline_data = getattr(item, "inline_data", None)
        if inline_data is not None:
            raw_data = getattr(inline_data, "data", None)
            mime_type = getattr(inline_data, "mime_type", None) or "image/png"
            if isinstance(raw_data, str):
                try:
                    raw_data = base64.b64decode(raw_data)
                except Exception as error:
                    raise ValueError("The screenshot could not be converted for OpenRouter.") from error
            if not isinstance(raw_data, (bytes, bytearray)):
                raise ValueError("The screenshot format is not supported by the backup AI provider.")
            encoded = base64.b64encode(bytes(raw_data)).decode("ascii")
            image_parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{encoded}"}
            })
            continue

        item_text = getattr(item, "text", None)
        if item_text:
            text_parts.append(item_text)
        else:
            raise ValueError(
                "This request contains content that the OpenRouter backup cannot convert safely."
            )

    user_text = "\\n\\n".join(part for part in text_parts if part)
    if not user_text:
        user_text = "Complete the requested task and return valid JSON."

    messages = []
    if system_instruction:
        messages.append({"role": "system", "content": str(system_instruction)})

    if image_parts:
        content = [{"type": "text", "text": user_text}] + image_parts
        messages.append({"role": "user", "content": content})
    else:
        messages.append({"role": "user", "content": user_text})

    return messages


async def generate_with_openrouter(contents, config):
    """Use OpenRouter as an independent provider with bounded empty-response retries."""
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not configured.")

    messages = build_openrouter_messages(
        contents,
        getattr(config, "system_instruction", None)
    )
    configured_tokens = getattr(config, "max_output_tokens", None) or 8000
    try:
        output_tokens = max(8000, min(int(configured_tokens), 16000))
    except (TypeError, ValueError):
        output_tokens = 12000

    base_payload = {
        "model": OPENROUTER_MODEL,
        "messages": messages,
        "temperature": getattr(config, "temperature", 0.2),
        "max_tokens": output_tokens,
        "stream": False
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "NEXORA AI BUILDER"
    }

    logger.warning(
        "Gemini unavailable; requesting backup from OpenRouter model %s",
        OPENROUTER_MODEL
    )
    last_error = None
    # Some free-router models return no content when forced into JSON mode.
    # Retry once without response_format; the task prompt still requests JSON.
    payload_variants = [
        {**base_payload, "response_format": {"type": "json_object"}},
        {**base_payload, "max_tokens": min(output_tokens + 4000, 20000)}
    ]

    async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http_client:
        for attempt, payload in enumerate(payload_variants, start=1):
            try:
                response = await http_client.post(
                    OPENROUTER_API_URL,
                    headers=headers,
                    json=payload
                )
                try:
                    data = response.json()
                except ValueError as error:
                    raise RuntimeError("OpenRouter returned an invalid response body.") from error

                if response.status_code >= 400:
                    error_data = data.get("error", {}) if isinstance(data, dict) else {}
                    message = error_data.get("message") or f"HTTP {response.status_code}"
                    last_error = RuntimeError(
                        f"OpenRouter backup failed (HTTP {response.status_code}): {str(message)[:500]}"
                    )
                    logger.warning("OpenRouter attempt %s failed: %s", attempt, last_error)
                    continue

                choices = data.get("choices") or []
                if not choices:
                    last_error = RuntimeError("OpenRouter returned no choices.")
                    logger.warning("OpenRouter attempt %s returned no choices", attempt)
                    continue

                choice = choices[0] or {}
                message = choice.get("message") or {}
                response_text = message.get("content")
                if isinstance(response_text, list):
                    response_text = "".join(
                        part.get("text", "") for part in response_text
                        if isinstance(part, dict)
                    )

                if not isinstance(response_text, str) or not response_text.strip():
                    finish_reason = choice.get("finish_reason") or "unknown"
                    usage = data.get("usage") or {}
                    last_error = RuntimeError(
                        "OpenRouter returned empty content "
                        f"(finish_reason={finish_reason}, "
                        f"completion_tokens={usage.get('completion_tokens', 'unknown')})."
                    )
                    logger.warning(
                        "OpenRouter attempt %s returned empty content; model=%s finish_reason=%s usage=%s",
                        attempt, data.get("model", OPENROUTER_MODEL), finish_reason, usage
                    )
                    continue

                served_model = data.get("model", OPENROUTER_MODEL)
                logger.info(
                    "OpenRouter backup response received; served model=%s attempt=%s",
                    served_model, attempt
                )
                return SimpleNamespace(
                    text=response_text.strip(),
                    candidates=[SimpleNamespace(finish_reason=choice.get("finish_reason") or "STOP")]
                )

            except (httpx.TimeoutException, httpx.RequestError) as error:
                last_error = RuntimeError(f"OpenRouter network error: {str(error)[:400]}")
                logger.warning("OpenRouter attempt %s network failure: %s", attempt, error)

    raise RuntimeError(str(last_error or "OpenRouter did not return usable text."))


async def generate_with_fallback(client, contents, config):
    """Try both Gemini models, then use OpenRouter if Gemini is unavailable."""
    models = list(dict.fromkeys([GEMINI_MODEL, GEMINI_FALLBACK_MODEL]))
    max_attempts = 4
    retry_delays = (2, 4, 8)
    last_error = None

    for model_index, model in enumerate(models):
        for attempt in range(max_attempts):
            try:
                logger.info(
                    "Gemini request: model=%s attempt=%s/%s",
                    model, attempt + 1, max_attempts
                )
                response = await client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config
                )
                logger.info("Gemini response received from %s", model)
                return response

            except Exception as error:
                last_error = error
                if not is_temporary_gemini_error(error):
                    logger.exception("Non-retryable Gemini error on %s", model)
                    raise

                logger.warning(
                    "Temporary Gemini error on %s (attempt %s/%s): %s",
                    model, attempt + 1, max_attempts, error
                )
                if attempt < max_attempts - 1:
                    delay = retry_delays[attempt]
                    logger.info("Retrying Gemini model %s in %s seconds", model, delay)
                    await asyncio.sleep(delay)

        if model_index < len(models) - 1:
            logger.warning(
                "Gemini model %s remains unavailable; switching to %s",
                model, models[model_index + 1]
            )

    if os.getenv("OPENROUTER_API_KEY"):
        try:
            return await generate_with_openrouter(contents, config)
        except Exception as openrouter_error:
            logger.exception("OpenRouter backup provider also failed")
            raise RuntimeError(
                "Gemini and OpenRouter are both unavailable. "
                f"Gemini error: {str(last_error)[:300]}. "
                f"OpenRouter error: {str(openrouter_error)[:500]}"
            ) from openrouter_error

    logger.error("Gemini models failed and OpenRouter is not configured: %s", last_error)
    if last_error is not None:
        raise last_error
    raise RuntimeError("AI generation failed without returning an error.")


def get_finish_reason(response):

    try:

        candidate = response.candidates[0]
        reason = candidate.finish_reason

        return getattr(reason, "name", str(reason))

    except (AttributeError, IndexError, TypeError):

        return "UNKNOWN"


def validate_files(
    files,
    *,
    publish=False,
    max_files=None,
    max_file_chars=None,
    max_total_size=None
):
    """
    Validate project paths and sizes.

    Generation/editing use the larger internal limits. Publishing uses
    the original Cloudflare Pages limits unless explicitly overridden.
    """
    if not files:
        raise ValueError("No project files were returned.")

    if publish:
        file_limit = MAX_PUBLISH_FILES
        file_size_limit = 80000
        total_size_limit = MAX_PUBLISH_SIZE
    else:
        file_limit = MAX_GENERATED_FILES
        file_size_limit = MAX_GENERATED_FILE_CHARS
        total_size_limit = MAX_GENERATED_PROJECT_SIZE

    if max_files is not None:
        file_limit = max_files
    if max_file_chars is not None:
        file_size_limit = max_file_chars
    if max_total_size is not None:
        total_size_limit = max_total_size

    if len(files) > file_limit:
        raise ValueError(
            f"The project contains too many files (maximum {file_limit})."
        )

    seen_paths = set()
    total_size = 0

    for file in files:
        if not file.path or not isinstance(file.content, str):
            raise ValueError("A project file is invalid.")

        path = PurePosixPath(file.path)

        if (
            path.is_absolute()
            or not path.parts
            or ".." in path.parts
            or "\\" in file.path
            or ":" in file.path
            or len(file.path) > 180
        ):
            raise ValueError("An invalid file path was generated.")

        if file.path in seen_paths:
            raise ValueError("Duplicate file paths were generated.")

        seen_paths.add(file.path)

        if len(file.content) > file_size_limit:
            raise ValueError(
                f"File is too large: {file.path} "
                f"(maximum {file_size_limit} characters)."
            )

        total_size += len(file.content.encode("utf-8"))

    if total_size > total_size_limit:
        raise ValueError(
            f"The project is too large (maximum {total_size_limit} bytes)."
        )

    return files


def validate_planned_paths(planned_files):
    if not planned_files:
        raise ValueError("The AI planner did not return any project files.")

    if len(planned_files) > MAX_GENERATED_FILES:
        raise ValueError(
            f"The project plan contains too many files "
            f"(maximum {MAX_GENERATED_FILES})."
        )

    seen = set()
    for item in planned_files:
        path = PurePosixPath(item.path)

        if (
            not item.path
            or path.is_absolute()
            or not path.parts
            or ".." in path.parts
            or "\\" in item.path
            or ":" in item.path
            or len(item.path) > 180
        ):
            raise ValueError("The AI planner returned an unsafe file path.")

        if item.path in seen:
            raise ValueError("The AI planner returned duplicate file paths.")

        seen.add(item.path)

    return planned_files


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


def normalize_pages_url(value, fallback_name):

    """
    Normalize Cloudflare Pages URLs.
    """

    if not value:

        return f"https://{fallback_name}.pages.dev"

    value = str(value).strip()

    if not value:
        return f"https://{fallback_name}.pages.dev"

    value = re.sub(
        r"^https?://",
        "",
        value,
        flags=re.IGNORECASE
    )

    value = value.split("/", 1)[0].strip().lower()

    value = re.sub(
        r"(?:\.pages\.dev)+$",
        "",
        value,
        flags=re.IGNORECASE
    )

    if not value:
        value = fallback_name

    return f"https://{value}.pages.dev"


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


async def generate_structured(
    client,
    contents,
    *,
    instruction,
    schema,
    temperature=0.2,
    max_output_tokens=8000
):
    response = await generate_with_fallback(
        client=client,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=instruction,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=temperature,
            max_output_tokens=max_output_tokens
        )
    )

    if not response.text:
        raise ValueError("The AI returned an empty response.")

    if get_finish_reason(response) == "MAX_TOKENS":
        raise ValueError("The AI response reached its output limit.")

    return response


def safe_json_model(model, response_text, label):
    try:
        return model.model_validate_json(response_text)
    except Exception as error:
        logger.warning("%s response validation failed: %s", label, error)
        raise ValueError(f"The AI returned an invalid {label} response.") from error


def summarize_project_files(files, per_file_chars=2500, total_chars=90000):
    summaries = []
    remaining = total_chars

    for file in files:
        if remaining <= 0:
            break

        excerpt = file.content[:min(per_file_chars, remaining)]
        summaries.append({
            "path": file.path,
            "content_excerpt": excerpt,
            "truncated": len(file.content) > len(excerpt)
        })
        remaining -= len(excerpt)

    return summaries


def apply_exact_edit_operations(original_content, operations, file_path):
    """Apply safe, exact text replacements without rewriting the whole file."""
    updated_content = original_content

    for index, operation in enumerate(operations, start=1):
        old_text = operation.old_text
        new_text = operation.new_text

        occurrences = updated_content.count(old_text)
        if occurrences != 1:
            raise ValueError(
                f"The compact edit for {file_path} could not be applied safely: "
                f"operation {index} matched {occurrences} locations instead of one. "
                "Please retry with a more specific instruction."
            )

        updated_content = updated_content.replace(old_text, new_text, 1)

        if len(updated_content) > MAX_GENERATED_FILE_CHARS:
            raise ValueError(
                f"The edited file {file_path} exceeds the allowed size."
            )

    if updated_content == original_content:
        raise ValueError(
            f"The AI did not make any changes to {file_path}."
        )

    return updated_content


# ==========================================
# AI PROJECT GENERATION
# ==========================================

@app.post("/api/ai/generate")
async def generate_project(request: AIProjectRequest):
    """
    Build a project in stages:
    1. Ask Gemini for a file plan.
    2. Generate each planned file independently.
    This avoids asking the model to return an entire large project in one
    oversized response.
    """
    image_part = decode_reference_image(request)

    planning_contents = [
        "Create an implementation plan for this application. "
        "Return a file-by-file plan, not source code.\n\n"
        f"USER REQUEST:\n{request.prompt}"
    ]

    if image_part:
        planning_contents.append(
            "Use the attached screenshot as a visual design reference. "
            "Include the visual requirements in the project plan."
        )
        planning_contents.append(image_part)

    try:
        async with get_client().aio as client:
            plan_response = await generate_structured(
                client,
                planning_contents,
                instruction=PLANNING_INSTRUCTION,
                schema=ProjectPlan,
                temperature=0.2,
                max_output_tokens=8000
            )

            plan = safe_json_model(
                ProjectPlan, plan_response.text, "project plan"
            )
            validate_planned_paths(plan.files)

            if not any(item.path == "index.html" for item in plan.files):
                logger.info(
                    "Project plan has no root index.html; retaining planned structure."
                )

            logger.info(
                "Project plan created: name=%s files=%s",
                plan.name,
                len(plan.files)
            )

            generated_files = []

            for index, planned_file in enumerate(plan.files, start=1):
                logger.info(
                    "Generating project file %s/%s: %s",
                    index,
                    len(plan.files),
                    planned_file.path
                )

                file_prompt = {
                    "user_request": request.prompt,
                    "project_name": plan.name,
                    "project_description": plan.description,
                    "planned_files": [
                        {
                            "path": item.path,
                            "purpose": item.purpose
                        }
                        for item in plan.files
                    ],
                    "current_file": {
                        "path": planned_file.path,
                        "purpose": planned_file.purpose
                    },
                    "file_number": index,
                    "total_files": len(plan.files)
                }

                file_response = await generate_structured(
                    client,
                    json.dumps(file_prompt, ensure_ascii=False),
                    instruction=FILE_GENERATION_INSTRUCTION,
                    schema=GeneratedFileContent,
                    temperature=0.25,
                    max_output_tokens=MAX_FILE_OUTPUT_TOKENS
                )

                file_result = safe_json_model(
                    GeneratedFileContent,
                    file_response.text,
                    f"file {planned_file.path}"
                )

                generated_files.append(
                    ProjectFile(
                        path=planned_file.path,
                        content=file_result.content
                    )
                )

            validate_files(generated_files)

            project = GeneratedProject(
                name=plan.name,
                description=plan.description,
                files=generated_files
            )

        return {
            "success": True,
            "message": (
                "NEXORA planned and generated your project "
                "file by file."
            ),
            "project": project.model_dump()
        }

    except HTTPException:
        raise

    except ValueError as error:
        logger.warning("NEXORA staged generation stopped: %s", error)
        raise HTTPException(
            status_code=502,
            detail=(
                f"Project generation could not be completed: {error} "
                "Try a smaller feature request or generate the project "
                "in stages."
            )
        )

    except Exception:
        logger.exception("NEXORA staged generation failed")
        raise HTTPException(
            status_code=502,
            detail=(
                "NEXORA could not complete staged generation. "
                "Check Render logs and verify your Gemini and OpenRouter settings."
            )
        )


# ==========================================
# AI EDITING AGENT
# ==========================================

@app.post("/api/ai/edit")
async def edit_project(request: AIEditRequest):
    """
    Plan an edit first, then regenerate only the files that need changes.
    The response shape remains compatible with the existing frontend.
    """
    try:
        validate_files(request.files)

        project_summaries = summarize_project_files(request.files)
        planning_prompt = {
            "user_request": request.prompt,
            "project_files": project_summaries,
            "note": (
                "Choose only the files that need changes. "
                "File contents shown are excerpts; full content will be "
                "provided when each selected file is edited."
            )
        }

        async with get_client().aio as client:
            plan_response = await generate_structured(
                client,
                json.dumps(planning_prompt, ensure_ascii=False),
                instruction=EDIT_PLANNING_INSTRUCTION,
                schema=AIEditPlan,
                temperature=0.1,
                max_output_tokens=6000
            )

            edit_plan = safe_json_model(
                AIEditPlan, plan_response.text, "edit plan"
            )

            if len(edit_plan.files) > MAX_EDIT_TARGETS:
                raise ValueError(
                    f"The edit selected too many files "
                    f"(maximum {MAX_EDIT_TARGETS})."
                )

            existing_by_path = {
                file.path: file for file in request.files
            }

            selected_paths = set()
            for target in edit_plan.files:
                path = PurePosixPath(target.path)
                if (
                    not target.path
                    or path.is_absolute()
                    or not path.parts
                    or ".." in path.parts
                    or "\\" in target.path
                    or ":" in target.path
                    or len(target.path) > 180
                ):
                    raise ValueError(
                        "The edit planner returned an unsafe file path."
                    )
                if target.path in selected_paths:
                    raise ValueError(
                        "The edit planner returned duplicate file paths."
                    )
                selected_paths.add(target.path)

            if not edit_plan.files:
                return {
                    "success": True,
                    "summary": edit_plan.summary,
                    "updated_files": []
                }

            updated_files = []

            for index, target in enumerate(edit_plan.files, start=1):
                existing_file = existing_by_path.get(target.path)
                original_content = (
                    existing_file.content if existing_file else ""
                )

                context = {
                    "user_request": request.prompt,
                    "edit_summary": edit_plan.summary,
                    "target_file": target.path,
                    "reason_for_edit": target.reason,
                    "existing_file_content": original_content,
                    "is_new_file": existing_file is None,
                    "project_file_paths": [
                        file.path for file in request.files
                    ],
                    "other_file_context": summarize_project_files(
                        [
                            file for file in request.files
                            if file.path != target.path
                        ],
                        per_file_chars=1200,
                        total_chars=35000
                    ),
                    "edit_number": index,
                    "total_edit_files": len(edit_plan.files)
                }

                context_json = json.dumps(context, ensure_ascii=False)

                try:
                    file_response = await generate_structured(
                        client,
                        context_json,
                        instruction=FILE_EDITING_INSTRUCTION,
                        schema=GeneratedFileContent,
                        temperature=0.15,
                        max_output_tokens=MAX_FILE_OUTPUT_TOKENS
                    )

                    edited = safe_json_model(
                        GeneratedFileContent,
                        file_response.text,
                        f"edited file {target.path}"
                    )
                    updated_content = edited.content

                except ValueError as full_edit_error:
                    if (
                        "output limit" not in str(full_edit_error).lower()
                        or existing_file is None
                    ):
                        raise

                    logger.warning(
                        "Full-file edit reached output limit for %s; "
                        "switching to compact exact-patch editing.",
                        target.path
                    )

                    patch_context = {
                        **context,
                        "editing_mode": "compact_exact_replacements",
                        "instruction": (
                            "Return only exact old_text/new_text replacements. "
                            "Do not return the complete file."
                        )
                    }

                    patch_response = await generate_structured(
                        client,
                        json.dumps(patch_context, ensure_ascii=False),
                        instruction=PATCH_EDITING_INSTRUCTION,
                        schema=FileEditPatch,
                        temperature=0.1,
                        max_output_tokens=6000
                    )

                    patch_result = safe_json_model(
                        FileEditPatch,
                        patch_response.text,
                        f"compact edit operations for {target.path}"
                    )

                    updated_content = apply_exact_edit_operations(
                        original_content,
                        patch_result.operations,
                        target.path
                    )

                updated_files.append(
                    ProjectFile(
                        path=target.path,
                        content=updated_content
                    )
                )

            # Validate the changed files, while allowing a larger internal
            # edit response than the Cloudflare publishing limits.
            validate_files(updated_files)

        return {
            "success": True,
            "summary": edit_plan.summary,
            "updated_files": [
                file.model_dump() for file in updated_files
            ]
        }

    except HTTPException:
        raise

    except ValueError as error:
        logger.warning("NEXORA staged editing stopped: %s", error)
        raise HTTPException(
            status_code=502,
            detail=(
                f"NEXORA could not complete the requested edit: {error} "
                "Try splitting the change into smaller requests."
            )
        )

    except Exception:
        logger.exception("NEXORA staged editing failed")
        raise HTTPException(
            status_code=502,
            detail=(
                "AI editing failed during the planning or file-generation "
                "stage. Check Render logs and verify your AI provider settings."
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

        validate_files(request.files, publish=True)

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

            # 1. CREATE OR FIND PROJECT

            project_result = await get_or_create_pages_project(
                client=client,
                account_id=account_id,
                project_name=project_name,
                api_headers=api_headers
            )

            # 2. REQUEST UPLOAD TOKEN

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

            # 3. PREPARE ASSETS AND MANIFEST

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

            # 4. UPLOAD ASSETS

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

            # 5. CREATE PRODUCTION DEPLOYMENT

            deployment_url = (
                f"{CLOUDFLARE_API_BASE}/accounts/"
                f"{account_id}/pages/projects/"
                f"{project_name}/deployments"
            )

            manifest_text = json.dumps(
                manifest,
                separators=(",", ":")
            )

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

            # 6. RETURN NORMALIZED LIVE URL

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

            public_url = normalize_pages_url(
                project_subdomain,
                project_name
            ) if project_subdomain else normalize_pages_url(
                deployment_live_url,
                project_name
            )

            logger.info(
                "Cloudflare deployment created: project=%s url=%s status=%s",
                project_name,
                public_url,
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
        "version": "4.2.0",
        "ai_engine": "Gemini with OpenRouter backup",
        "ai_configured": bool(os.getenv("GEMINI_API_KEY") or os.getenv("OPENROUTER_API_KEY")),
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY")),
        "openrouter_configured": bool(os.getenv("OPENROUTER_API_KEY")),
        "openrouter_model": OPENROUTER_MODEL if os.getenv("OPENROUTER_API_KEY") else None,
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
        "version": "4.2.0",
        "features": [
            "AI application planning",
            "Staged file-by-file project generation",
            "Screenshot-to-website generation",
            "Staged AI editing agent",
            "Compact exact-patch fallback for oversized file edits",
            "Automatic fallback when full-file edits reach output limits",
            "Large multi-file project generation",
            "Separate generation and publishing limits",
            "Python cloud execution",
            "Live preview foundation",
            "Gemini exponential-backoff retries",
            "Automatic Gemini fallback after temporary model overload",
            "Gemini fallback model",
            "OpenRouter independent AI backup provider",
            "Automatic OpenRouter fallback after Gemini model failures",
            "OpenRouter free-model router support",
            "Cloudflare Pages publishing",
            "Automatic Cloudflare Pages URL normalization"
        ]
    }
    
