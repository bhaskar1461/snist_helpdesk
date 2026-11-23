"""Unit Tests for Gemini AI Fallback Service (Tier 2) & Graceful Degradation (Tier 3).

Verifies:
1. Valid draft_ticket tool call returns a structured draft dictionary.
2. 429 RESOURCE_EXHAUSTED on Model 1 automatically cascades to Model 2 and succeeds.
3. 429 on all models cleanly returns Tier 3 form_fallback payload without raising unhandled exceptions.
4. Conversational plain text response when no tool call is generated.
5. Missing GEMINI_API_KEY gracefully degrades to Tier 3 form fallback.
6. Execution budget timeout triggers graceful Tier 3 degradation.
7. Zero writes to institutional tables (teacher_info, branch_detail).
"""
import os
import time
from unittest.mock import MagicMock, patch
import pytest

from google.genai import errors, types
from app.services.chatbot_ai import (
    generate_ai_response,
    get_fallback_models,
    build_system_instruction,
    is_retryable_error,
    TIER_3_FORM_FALLBACK,
    draft_ticket,
)
from app.demo_engine import GLOBAL_DB_STATE


@pytest.fixture
def sample_categories():
    return [
        {"id": 1, "category_name": "Internet", "department": "CSE"},
        {"id": 5, "category_name": "Lab Equipment", "department": "ECE"},
        {"id": 6, "category_name": "Wi-Fi & Network", "department": "ICT"},
        {"id": 4, "category_name": "Electrical", "department": "Maintenance"},
    ]


@pytest.fixture
def sample_blocks():
    return ["Block-1", "Block-2", "Block-3", "Block-10", "Central Library"]


def test_draft_ticket_tool_call_returns_structured_draft(sample_categories, sample_blocks):
    """Verify that a valid draft_ticket function call returns the parsed draft dict."""
    mock_client = MagicMock()
    mock_response = MagicMock()

    # Create mock FunctionCall for draft_ticket
    mock_call = types.FunctionCall(
        name="draft_ticket",
        args={
            "department": "ICT",
            "category_id": 6,
            "location_block": "Block-1",
            "room_no": "102",
            "title": "Wi-Fi Access Point Offline",
            "description": "AP-102 not broadcasting SSID in Block 1 Room 102",
        },
    )
    mock_response.function_calls = [mock_call]
    mock_response.text = None
    mock_client.models.generate_content.return_value = mock_response

    result = generate_ai_response(
        message="Wi-Fi AP is offline in Block 1 Room 102",
        active_categories=sample_categories,
        valid_blocks=sample_blocks,
        client=mock_client,
    )

    assert result["type"] == "draft_ticket"
    assert "ticket" in result
    ticket = result["ticket"]
    assert ticket["department"] == "ICT"
    assert ticket["category_id"] == 6
    assert ticket["location_block"] == "Block-1"
    assert ticket["room_no"] == "102"
    assert ticket["title"] == "Wi-Fi Access Point Offline"
    assert "AP-102" in ticket["description"]
    assert "drafted a ticket" in result["message"]
    mock_client.models.generate_content.assert_called_once()


def test_429_on_model_1_cascades_to_model_2_and_succeeds(sample_categories, sample_blocks):
    """
    Verify 429 Model Cascade:
    Model 1 raises 429 RESOURCE_EXHAUSTED -> System cascades to Model 2 -> Succeeds.
    """
    mock_client = MagicMock()

    # Model 1 error: 429 APIError
    err_429 = errors.APIError(
        code=429,
        response_json={"error": {"code": 429, "message": "RESOURCE_EXHAUSTED", "status": "RESOURCE_EXHAUSTED"}},
    )

    # Model 2 success response
    mock_response_m2 = MagicMock()
    mock_call = types.FunctionCall(
        name="draft_ticket",
        args={
            "department": "Maintenance",
            "category_id": 4,
            "location_block": "Block-3",
            "room_no": "Seminar Hall",
            "title": "AC Leaking Water",
            "description": "Split AC in Block 3 Seminar Hall is leaking water",
        },
    )
    mock_response_m2.function_calls = [mock_call]
    mock_response_m2.text = None

    # Side effect: Model 1 fails with 429, Model 2 succeeds
    mock_client.models.generate_content.side_effect = [err_429, mock_response_m2]

    with patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "gemini-model-primary,gemini-model-secondary"}):
        result = generate_ai_response(
            message="AC is leaking in Block 3 seminar hall",
            active_categories=sample_categories,
            valid_blocks=sample_blocks,
            client=mock_client,
        )

    assert result["type"] == "draft_ticket"
    assert result["model_used"] == "gemini-model-secondary"
    assert result["ticket"]["department"] == "Maintenance"
    assert result["ticket"]["category_id"] == 4
    assert mock_client.models.generate_content.call_count == 2


def test_429_on_all_models_returns_tier_3_form_fallback(sample_categories, sample_blocks):
    """
    Verify Tier 3 Graceful Degradation:
    When all models in the cascade fail with 429 or transient errors, return
    the standardized Tier 3 form fallback payload without raising an exception.
    """
    mock_client = MagicMock()
    err_429 = errors.APIError(
        code=429,
        response_json={"error": {"code": 429, "message": "RESOURCE_EXHAUSTED", "status": "RESOURCE_EXHAUSTED"}},
    )

    # All configured models raise 429
    mock_client.models.generate_content.side_effect = err_429

    with patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "model-1,model-2"}):
        result = generate_ai_response(
            message="Projector lamp exploded in Block 2 Room 204",
            active_categories=sample_categories,
            valid_blocks=sample_blocks,
            client=mock_client,
        )

    assert result["type"] == "form_fallback"
    assert result["action_url"] == "/tickets/create"
    assert "AI assistant is currently busy" in result["message"]
    assert mock_client.models.generate_content.call_count == 2


def test_conversational_text_response_without_tool_call(sample_categories, sample_blocks):
    """Verify standard text queries return type='text' with the generated answer."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.function_calls = None
    mock_response.text = "The ICT Department office is located in Block 1, Room 102."
    mock_client.models.generate_content.return_value = mock_response

    result = generate_ai_response(
        message="Where is the ICT department office?",
        active_categories=sample_categories,
        valid_blocks=sample_blocks,
        client=mock_client,
    )

    assert result["type"] == "text"
    assert "Block 1, Room 102" in result["message"]
    assert result["ticket"] is None


def test_missing_api_key_gracefully_degrades_to_tier_3(sample_categories, sample_blocks):
    """Verify that when no API key is configured, Tier 3 form fallback is returned immediately."""
    with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}, clear=True):
        result = generate_ai_response(
            message="Need help with laptop setup",
            active_categories=sample_categories,
            valid_blocks=sample_blocks,
            client=None,
        )

    assert result == TIER_3_FORM_FALLBACK
    assert result["type"] == "form_fallback"
    assert result["action_url"] == "/tickets/create"


def test_strict_timeout_budget_triggers_tier_3_fallback(sample_categories, sample_blocks):
    """Verify that when the execution budget runs out, Tier 3 form fallback is returned."""
    mock_client = MagicMock()

    def slow_model_call(*args, **kwargs):
        time.sleep(0.15)
        raise errors.APIError(code=429, response_json={"error": {"message": "RESOURCE_EXHAUSTED"}})

    mock_client.models.generate_content.side_effect = slow_model_call

    with patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "model-1,model-2,model-3,model-4"}):
        result = generate_ai_response(
            message="Server switch is smoking",
            active_categories=sample_categories,
            valid_blocks=sample_blocks,
            client=mock_client,
            timeout=0.2,  # Strict short budget for testing
        )

    assert result["type"] == "form_fallback"
    assert result["action_url"] == "/tickets/create"


def test_is_retryable_error_identification():
    """Verify retryable vs non-retryable error classifier."""
    err_429 = errors.APIError(code=429, response_json={})
    err_503 = errors.APIError(code=503, response_json={})
    err_str = Exception("Resource has been exhausted: 429 Too Many Requests")
    non_retryable = errors.APIError(code=400, response_json={})

    assert is_retryable_error(err_429) is True
    assert is_retryable_error(err_503) is True
    assert is_retryable_error(err_str) is True
    assert is_retryable_error(non_retryable) is False


def test_zero_writes_to_institutional_tables(sample_categories, sample_blocks):
    """Verify that generate_ai_response never mutates institutional tables."""
    initial_teacher_count = len(GLOBAL_DB_STATE.tables.get("teacher_info", []))
    initial_branch_count = len(GLOBAL_DB_STATE.tables.get("branch_detail", []))

    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.function_calls = None
    mock_response.text = "Contact ICT for network assistance."
    mock_client.models.generate_content.return_value = mock_response

    generate_ai_response("Help with network", sample_categories, sample_blocks, client=mock_client)

    assert len(GLOBAL_DB_STATE.tables.get("teacher_info", [])) == initial_teacher_count
    assert len(GLOBAL_DB_STATE.tables.get("branch_detail", [])) == initial_branch_count
