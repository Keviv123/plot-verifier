"""
Pluggable vision-model backends for PDF extraction.

Two backends supported:
    - LMStudioBackend: talks to a local LM Studio instance (OpenAI-compatible API)
    - AnthropicBackend: talks to Anthropic's Claude API

Both conform to the VisionBackend protocol:
    extract(image_bytes, prompt) -> (raw_text_response, usage_metadata)

The extraction pipeline uses these interchangeably. The primary/fallback
arrangement is handled at a higher layer.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional, Protocol


logger = logging.getLogger(__name__)


@dataclass
class BackendResponse:
    """What every backend returns."""
    raw_text: str                        # Model's raw text response
    backend_name: str                    # e.g. "lmstudio/gemma-4-26b-a4b"
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    error: Optional[str] = None          # If the call failed


class VisionBackend(Protocol):
    """All backends implement this."""
    name: str

    def extract(self, image_bytes: bytes, prompt: str,
                media_type: str = "image/jpeg") -> BackendResponse:
        ...


# ============================================================================
# JSON schema for structured extraction output
# ============================================================================
# Mirrors the SyNoExtraction dataclass in schema.py. LM Studio and compatible
# servers use this to constrain the model's output to exactly this shape —
# which is both more reliable than free-form JSON and produces better results
# because the model knows precisely what fields to fill.
#
# Note on JSON schema in LM Studio: when strict=True, the model cannot emit
# any field outside this schema. Missing optional fields should be set to null
# rather than omitted.

_SYNO_EXTRACTION_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "lake_id": {"type": ["string", "null"]},
        "lake_name": {"type": ["string", "null"]},
        "village": {"type": ["string", "null"]},
        "mandal": {"type": ["string", "null"]},
        "surveys": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "survey_number_raw": {"type": "string"},
                    "zone": {
                        "type": "string",
                        "enum": ["FTL", "BUFFER"],
                    },
                    "extent_acres_guntas": {"type": ["string", "null"]},
                    "ownership_raw": {"type": ["string", "null"]},
                    "ownership": {
                        "type": "string",
                        "enum": ["PATTA", "GOVT_CEILING", "GOVT_FREE",
                                 "GOVT_OTHER", "UNKNOWN"],
                    },
                    "remarks": {"type": ["string", "null"]},
                    "row_unclear": {"type": "boolean"},
                    "row_notes": {"type": ["string", "null"]},
                },
                "required": ["survey_number_raw", "zone", "extent_acres_guntas",
                             "ownership_raw", "ownership", "remarks",
                             "row_unclear", "row_notes"],
                "additionalProperties": False,
            },
        },
        "abstract": {
            "type": "object",
            "properties": {
                "ftl_total_raw": {"type": ["string", "null"]},
                "ftl_govt_raw": {"type": ["string", "null"]},
                "ftl_patta_raw": {"type": ["string", "null"]},
                "buffer_total_raw": {"type": ["string", "null"]},
                "buffer_govt_raw": {"type": ["string", "null"]},
                "buffer_patta_raw": {"type": ["string", "null"]},
            },
            "required": ["ftl_total_raw", "ftl_govt_raw", "ftl_patta_raw",
                         "buffer_total_raw", "buffer_govt_raw", "buffer_patta_raw"],
            "additionalProperties": False,
        },
        "extractor_concerns": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["lake_id", "lake_name", "village", "mandal", "surveys",
                 "abstract", "extractor_concerns"],
    "additionalProperties": False,
}


# ============================================================================
# LM Studio backend (local Gemma 4 via OpenAI-compatible API)
# ============================================================================
class LMStudioBackend:
    """
    Talks to LM Studio's local server. LM Studio exposes an OpenAI-compatible
    /v1/chat/completions endpoint.

    We use the openai Python SDK pointed at localhost. No API key needed for
    local, but the SDK requires one to be set, so we pass a dummy.

    JSON output: LM Studio requires response_format type to be 'json_schema'
    or 'text' (NOT OpenAI's legacy 'json_object'). We pass a full JSON schema
    matching our SyNoExtraction shape, which both constrains the output
    structurally AND helps the model know precisely what to produce.

    If the loaded model doesn't support json_schema mode (rare but possible),
    we automatically fall back to text mode and parse defensively.
    """

    def __init__(
        self,
        model_id: str = "gemma-4-26b-a4b-it",
        base_url: str = "http://localhost:1234/v1",
        request_timeout: float = 600.0,  # local models can be slow on large images
    ):
        try:
            from openai import OpenAI
        except ImportError as e:
            raise RuntimeError(
                "openai package not installed. Run: pip install openai"
            ) from e

        self.model_id = model_id
        self.base_url = base_url
        self.client = OpenAI(
            base_url=base_url,
            api_key="lm-studio",  # dummy, LM Studio doesn't check
            timeout=request_timeout,
        )
        self.name = f"lmstudio/{model_id}"

    def extract(self, image_bytes: bytes, prompt: str,
                media_type: str = "image/jpeg") -> BackendResponse:
        img_b64 = base64.b64encode(image_bytes).decode("ascii")

        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {
                     "url": f"data:{media_type};base64,{img_b64}"
                 }},
            ],
        }]

        # LM Studio requires 'json_schema' or 'text' (not OpenAI's legacy
        # 'json_object'). We pass a full schema that matches our SyNoExtraction
        # shape — this both enforces structure AND helps the model produce
        # better output than free-form JSON would.
        try:
            response = self.client.chat.completions.create(
                model=self.model_id,
                messages=messages,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "syno_extraction",
                        "strict": True,
                        "schema": _SYNO_EXTRACTION_JSON_SCHEMA,
                    },
                },
                temperature=0.0,
            )
        except Exception as e:
            # If the model doesn't support json_schema at all, fall back to
            # plain text mode with aggressive prompt-based JSON coercion.
            err_str = str(e)
            if "json_schema" in err_str.lower() or "response_format" in err_str.lower():
                logger.warning(
                    "LM Studio rejected json_schema mode, falling back to text: %s",
                    err_str,
                )
                try:
                    response = self.client.chat.completions.create(
                        model=self.model_id,
                        messages=messages,
                        response_format={"type": "text"},
                        temperature=0.0,
                    )
                except Exception as e2:
                    logger.exception("LM Studio call failed (both schema and text modes)")
                    return BackendResponse(raw_text="", backend_name=self.name,
                                           error=str(e2))
            else:
                logger.exception("LM Studio call failed")
                return BackendResponse(raw_text="", backend_name=self.name,
                                       error=err_str)

        text = response.choices[0].message.content or ""
        usage = response.usage
        return BackendResponse(
            raw_text=text,
            backend_name=self.name,
            input_tokens=getattr(usage, "prompt_tokens", None) if usage else None,
            output_tokens=getattr(usage, "completion_tokens", None) if usage else None,
        )


# ============================================================================
# Anthropic backend (Claude Sonnet 4.6 via Anthropic API)
# ============================================================================
class AnthropicBackend:
    """
    Talks to Anthropic's API for escalation / fallback. Uses tool-use to force
    structured JSON output rather than parsing prose.
    """

    def __init__(
        self,
        model_id: str = "claude-sonnet-4-6",
        api_key: Optional[str] = None,
        max_output_tokens: int = 4000,
    ):
        try:
            from anthropic import Anthropic
        except ImportError as e:
            raise RuntimeError(
                "anthropic package not installed. Run: pip install anthropic"
            ) from e

        api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY not set. Either pass api_key= or set env var."
            )

        self.model_id = model_id
        self.max_output_tokens = max_output_tokens
        self.client = Anthropic(api_key=api_key)
        self.name = f"anthropic/{model_id}"

    def extract(self, image_bytes: bytes, prompt: str,
                media_type: str = "image/jpeg") -> BackendResponse:
        img_b64 = base64.b64encode(image_bytes).decode("ascii")

        # We use a tool to force structured JSON output. The tool schema says
        # "you must call this tool with these exact fields" and Claude obliges.
        # Response parsing becomes: find the tool_use block and read its input.

        extraction_tool = {
            "name": "record_syno_extraction",
            "description": ("Record the extracted SyNo document data. Call this "
                            "tool exactly once with the complete structured extraction."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "extraction_json": {
                        "type": "string",
                        "description": ("The complete extraction as a JSON string, "
                                        "matching the schema given in the prompt."),
                    },
                },
                "required": ["extraction_json"],
            },
        }

        try:
            response = self.client.messages.create(
                model=self.model_id,
                max_tokens=self.max_output_tokens,
                tools=[extraction_tool],
                tool_choice={"type": "tool", "name": "record_syno_extraction"},
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "image",
                         "source": {"type": "base64",
                                    "media_type": media_type,
                                    "data": img_b64}},
                        {"type": "text", "text": prompt},
                    ],
                }],
            )
        except Exception as e:
            logger.exception("Anthropic call failed")
            return BackendResponse(raw_text="", backend_name=self.name,
                                   error=str(e))

        # Pull the tool_use block out of the response
        tool_input = None
        for block in response.content:
            if block.type == "tool_use" and block.name == "record_syno_extraction":
                tool_input = block.input
                break

        if tool_input is None:
            # Model didn't use the tool — fall back to text content
            text_parts = [b.text for b in response.content if b.type == "text"]
            return BackendResponse(
                raw_text="\n".join(text_parts),
                backend_name=self.name,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                error="Model didn't use the extraction tool",
            )

        return BackendResponse(
            raw_text=tool_input.get("extraction_json", ""),
            backend_name=self.name,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )


# ============================================================================
# Helpers
# ============================================================================
def parse_json_response(raw_text: str) -> Optional[dict]:
    """
    Defensively parse a JSON response that might be wrapped in markdown fences
    or have preamble prose.

    Returns None if no valid JSON could be extracted.
    """
    if not raw_text:
        return None

    text = raw_text.strip()

    # Strip markdown code fences
    if text.startswith("```"):
        lines = text.split("\n")
        # Remove first line (```json or ```) and last line if it's ```
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    # Try direct parse
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Last resort: find first { and last } and try parsing that slice
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass

    return None


# ============================================================================
# Self-test (no network)
# ============================================================================
if __name__ == "__main__":
    # Test JSON parser
    tests = [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('```\n{"a": 1}\n```', {"a": 1}),
        ('Here is your answer:\n{"a": 1}\nHope it helps!', {"a": 1}),
        ('', None),
        ('not json at all', None),
        ('{"surveys": [{"sy": "327/1"}]}', {"surveys": [{"sy": "327/1"}]}),
    ]
    passed = failed = 0
    for raw, expected in tests:
        actual = parse_json_response(raw)
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"FAIL: parse({raw!r}) = {actual!r}, expected {expected!r}")

    print(f"JSON parser: {passed}/{len(tests)} passed")
    import sys
    sys.exit(0 if failed == 0 else 1)
