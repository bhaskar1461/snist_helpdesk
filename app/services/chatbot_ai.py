"""Gemini AI Fallback Service (Tier 2) and Graceful Degradation (Tier 3).

Provides LLM fallback using the official Google GenAI SDK (google-genai),
with structured tool calling (`draft_ticket`), 429 quota cascade across fallback models,
strict execution timeouts, and Tier 3 form fallback.
"""
from __future__ import annotations

import logging
import os
import time
import json
import re
import urllib.request
from typing import Any, Callable

from google import genai
from google.genai import errors, types

logger = logging.getLogger(__name__)

# Default free-tier Flash-Lite models first, then standard Flash
DEFAULT_FALLBACK_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
]

TIER_3_FORM_FALLBACK: dict[str, Any] = {
    "type": "form_fallback",
    "message": "AI assistant is currently busy. You can submit your ticket directly below.",
    "action_url": "/tickets/create",
}

DEFAULT_TIMEOUT_SECONDS = 8.0


def draft_ticket(
    department: str,
    category_id: int,
    location_block: str,
    room_no: str,
    title: str,
    description: str,
) -> dict[str, Any]:
    """Drafts a structured helpdesk ticket for the user's issue when sufficient details are available.

    Args:
        department: Responsible department (e.g., 'ICT', 'Facilities', 'Maintenance', 'ECE', 'CSE').
        category_id: Numeric ID of the matched category from the active categories list.
        location_block: Campus block name (e.g., 'Block-1', 'Block-2', 'Central Library').
        room_no: Room, lab, or office identifier (e.g., '102', 'Seminar Hall', 'Server Room').
        title: Short, concise summary of the issue (e.g., 'Wi-Fi AP Offline in Block 1').
        description: Clear explanation of the reported problem.
    """
    return {
        "department": department,
        "category_id": category_id,
        "location_block": location_block,
        "room_no": room_no,
        "title": title,
        "description": description,
    }


def get_fallback_models() -> list[str]:
    """Return the ordered list of fallback models configured in the environment."""
    raw = os.getenv("GEMINI_FALLBACK_MODELS", "").strip()
    if raw:
        models = [m.strip() for m in raw.split(",") if m.strip()]
        if models:
            return models
    return list(DEFAULT_FALLBACK_MODELS)


def get_client(api_key: str | None = None, timeout_ms: int = 8000) -> genai.Client:
    """Initialize and return a Google GenAI Client with configured timeout."""
    key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    if not key:
        raise ValueError("GEMINI_API_KEY is not set.")
    # Ensure any ambient GOOGLE_API_KEY does not shadow the configured key
    os.environ["GOOGLE_API_KEY"] = key
    return genai.Client(
        api_key=key,
        http_options=types.HttpOptions(timeout=timeout_ms),
    )


def build_system_instruction(active_categories: list[dict[str, Any]], valid_blocks: list[str]) -> str:
    """Build a minimal system instruction injecting only active categories and valid blocks to conserve TPM."""
    cat_lines = []
    for c in active_categories:
        c_id = c.get("id") or c.get("category_id") or ""
        c_name = c.get("category_name") or c.get("name") or "General"
        dept = c.get("department") or ""
        cat_lines.append(f"- ID {c_id}: {c_name} (Dept: {dept})")

    cats_str = "\n".join(cat_lines) if cat_lines else "None specified"
    blocks_str = ", ".join(valid_blocks) if valid_blocks else "Campus blocks"

    return (
        "You are the SNIST Campus Helpdesk AI Assistant.\n"
        "Your task is to either assist the user with campus queries or call the `draft_ticket` tool "
        "if they are reporting an issue that requires a support ticket.\n\n"
        f"Active Categories:\n{cats_str}\n\n"
        f"Valid Campus Blocks:\n{blocks_str}\n\n"
        "Rules:\n"
        "1. When the user reports an issue, hardware problem, facility breakdown, or network fault, "
        "invoke `draft_ticket` with the matching category ID and location block.\n"
        "2. Keep title and description clean, factual, and concise.\n"
        "3. If the query is an informational question rather than an issue report, answer directly in plain text."
    )


def is_retryable_error(exc: Exception) -> bool:
    """Check if an exception represents a 429 rate limit, quota exhaustion, or transient 5xx."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 500, 502, 503, 504):
        return True
    err_str = str(exc).upper()
    retry_markers = (
        "429",
        "RESOURCE_EXHAUSTED",
        "TOO MANY REQUESTS",
        "QUOTA EXCEEDED",
        "RATE LIMIT",
        "OVERLOADED",
        "503",
        "UNAVAILABLE",
    )
    return any(marker in err_str for marker in retry_markers)


def generate_ai_response(
    message: str,
    active_categories: list[dict[str, Any]],
    valid_blocks: list[str],
    client: genai.Client | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """
    Generate an AI response or structured ticket draft with multi-model cascade
    and Tier 3 graceful form fallback.

    Args:
        message: User's input message.
        active_categories: List of active category dicts containing id, category_name, department.
        valid_blocks: List of valid campus block names.
        client: Optional pre-configured GenAI client (for testing/dependency injection).
        timeout: Total execution timeout in seconds across all cascades (defaults to 8.0s).

    Returns:
        Dict representing draft_ticket, text response, or Tier 3 form_fallback.
    """
    start_time = time.time()

    # 0. If AI_PROVIDER is set to 'openrouter', prioritize OpenRouter (unless a mock client was injected for testing)
    if client is None and os.getenv("AI_PROVIDER", "").lower() == "openrouter" and os.getenv("OPENROUTER_API_KEY"):
        logger.info("Using OpenRouter as primary AI provider.")
        openrouter_res = generate_openrouter_response(
            message=message,
            active_categories=active_categories,
            valid_blocks=valid_blocks,
            timeout=timeout,
        )
        if openrouter_res:
            return openrouter_res

    # 1. Validate API Key / Client availability
    try:
        genai_client = client or get_client(timeout_ms=int(timeout * 1000))
    except Exception as init_exc:
        logger.warning("Gemini AI client initialization failed: %s. Degrading to Tier 3 fallback.", init_exc)
        return dict(TIER_3_FORM_FALLBACK)

    models = get_fallback_models()
    if not models:
        models = list(DEFAULT_FALLBACK_MODELS)

    system_instruction = build_system_instruction(active_categories, valid_blocks)
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=[draft_ticket],
        temperature=0.2,
    )

    last_error: Exception | None = None

    # 2. Iterate through fallback models in priority order (429 Cascade)
    for idx, model_name in enumerate(models):
        elapsed = time.time() - start_time
        remaining_timeout = timeout - elapsed
        if remaining_timeout <= 0.1:
            logger.warning("Chatbot AI execution budget exhausted (%.2fs elapsed).", elapsed)
            break

        try:
            logger.info("Attempting AI generation with model: %s (remaining budget: %.2fs)", model_name, remaining_timeout)
            response = genai_client.models.generate_content(
                model=model_name,
                contents=message,
                config=config,
            )

            # 3. Check for structured tool call (`draft_ticket`)
            function_calls = getattr(response, "function_calls", None)
            if function_calls:
                for call in function_calls:
                    call_name = getattr(call, "name", "")
                    if call_name == "draft_ticket":
                        args = getattr(call, "args", {}) or {}
                        if not isinstance(args, dict):
                            if hasattr(args, "model_dump"):
                                args = args.model_dump()
                            elif hasattr(args, "__dict__"):
                                args = args.__dict__
                            else:
                                args = dict(args)

                        cat_id = args.get("category_id")
                        try:
                            cat_id = int(cat_id) if cat_id is not None else 0
                        except (ValueError, TypeError):
                            cat_id = 0

                        raw_block = str(args.get("location_block") or "").strip()
                        if raw_block.lower() in ("campus", "general", "all blocks", "all", "snist", "main campus", "n/a", "none"):
                            raw_block = ""

                        draft = {
                            "department": str(args.get("department") or "").strip(),
                            "category_id": cat_id,
                            "location_block": raw_block,
                            "room_no": str(args.get("room_no") or "").strip(),
                            "title": str(args.get("title") or "").strip(),
                            "description": str(args.get("description") or "").strip(),
                        }

                        return {
                            "type": "draft_ticket",
                            "model_used": model_name,
                            "ticket": draft,
                            "message": "I've drafted a ticket for your issue. Please review and confirm below.",
                        }

            # 4. Standard conversational text reply
            resp_text = getattr(response, "text", "") or ""
            return {
                "type": "text",
                "model_used": model_name,
                "message": resp_text.strip(),
                "ticket": None,
            }

        except Exception as exc:
            last_error = exc
            is_transient = is_retryable_error(exc)
            logger.warning(
                "Model %s failed with %s (retryable=%s). Elapsed: %.2fs.",
                model_name,
                exc,
                is_transient,
                time.time() - start_time,
            )

            # If not the last model and error is retryable/429, continue to next model in cascade
            if idx < len(models) - 1 and is_transient:
                continue
            elif not is_transient:
                # Fatal/non-retryable client error (e.g. invalid request format or 403)
                break

    # 5. OpenRouter AI Fallback
    if client is None and os.getenv("OPENROUTER_API_KEY"):
        remaining_timeout = max(3.0, timeout - (time.time() - start_time))
        logger.info("Falling back to OpenRouter AI (budget: %.2fs)", remaining_timeout)
        openrouter_res = generate_openrouter_response(
            message=message,
            active_categories=active_categories,
            valid_blocks=valid_blocks,
            timeout=remaining_timeout,
        )
        if openrouter_res:
            return openrouter_res

    # 6. Tier 3 Graceful Degradation Fallback
    logger.error(
        "All AI models exhausted or timed out (last_error: %s). Falling back to Tier 3 direct form.",
        last_error,
    )
    return dict(TIER_3_FORM_FALLBACK)


def generate_openrouter_response(
    message: str,
    active_categories: list[dict[str, Any]],
    valid_blocks: list[str],
    timeout: float = 8.0,
) -> dict[str, Any] | None:
    """Generate response via OpenRouter API using free or configured models."""
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return None

    model = os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3.5-lightning:free").strip()
    cat_lines = []
    for c in active_categories:
        c_id = c.get("id") or c.get("category_id") or ""
        c_name = c.get("category_name") or c.get("name") or "General"
        dept = c.get("department") or ""
        cat_lines.append(f"- ID {c_id}: {c_name} (Dept: {dept})")

    cats_str = "\n".join(cat_lines) if cat_lines else "None specified"
    blocks_str = ", ".join(valid_blocks) if valid_blocks else "Campus blocks"

    system_prompt = (
        "You are the SNIST Campus Helpdesk AI Assistant.\n"
        f"Active Categories:\n{cats_str}\n\n"
        f"Valid Campus Blocks:\n{blocks_str}\n\n"
        "Instructions:\n"
        "1. If the user reports a campus facility, hardware, network, software, electrical, or academic issue, "
        "reply strictly in JSON with:\n"
        '{"type": "draft_ticket", "ticket": {"department": "...", "category_id": <numeric_id>, "location_block": "...", "room_no": "...", "title": "...", "description": "..."}}\n'
        "2. If it is an informational question, reply strictly in JSON with:\n"
        '{"type": "text", "message": "..."}\n'
        "Output ONLY raw JSON with no extra commentary or markdown backticks."
    )

    req_data = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": message},
        ],
        "temperature": 0.1,
    }

    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(req_data).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost:5000",
            "X-Title": "SNIST Helpdesk",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = re.sub(r"^```(?:json)?\s*", "", content)
                content = re.sub(r"\s*```$", "", content)
            parsed = json.loads(content)
            parsed["model_used"] = f"openrouter/{model}"
            if parsed.get("type") == "draft_ticket":
                t = parsed.get("ticket") or {}
                raw_b = str(t.get("location_block") or "").strip()
                if raw_b.lower() in ("campus", "general", "all blocks", "all", "snist", "main campus", "n/a", "none"):
                    t["location_block"] = ""
                parsed["message"] = "I've drafted a ticket for your issue. Please review and confirm below."
            return parsed
    except Exception as exc:
        logger.warning("OpenRouter generation failed: %s", exc)
        return None
