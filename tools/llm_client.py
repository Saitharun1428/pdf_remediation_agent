"""
Thin wrapper around the Google Gemini SDK (google-genai).

Responsibilities:
  - Lazy-load the API key from `GEMINI_API_KEY` or `GOOGLE_API_KEY` (or .env).
  - Expose a tiny `complete()` helper that returns text + token usage.
  - Provide token estimation and USD cost estimation for any text payload,
    so the rest of the system can preview a cost before spending.
  - Gracefully no-op when no key is configured (so heuristic paths work
    on machines with zero credentials).

Default model: Gemini 2.5 Flash — free tier available, ~$0.30 / $2.50 per
million tokens (input / output) on the paid tier. Native JSON mode for
structured verifier responses.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

load_dotenv(override=False)


# ---------------------------------------------------------------------------
# Pricing — keep in sync with https://ai.google.dev/pricing
# ---------------------------------------------------------------------------

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

# Tried in order when the requested model is quota-exhausted (HTTP 429)
# or temporarily unavailable. Each model has its own free-tier quota
# bucket, so a daily cap on one does not have to stall the pipeline.
FALLBACK_MODELS = [
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]

# USD per million tokens (paid tier)
PRICING_USD_PER_M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-preview-05-20": (0.30, 2.50),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.0-flash": (0.10, 0.40),
}

CHARS_PER_TOKEN_APPROX = 4
TOKENS_PER_IMAGE_APPROX = 258  # Gemini vision token estimate per image


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    model: str


@dataclass(frozen=True)
class CostEstimate:
    input_tokens: int
    output_tokens: int
    cost_usd: float
    model: str


# ---------------------------------------------------------------------------
# Estimation helpers (no network)
# ---------------------------------------------------------------------------


def estimate_tokens_from_text(text: str) -> int:
    """Crude character-based token estimate. Off by 10-20% but free."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN_APPROX)


def estimate_tokens_from_images(num_images: int) -> int:
    return max(0, num_images) * TOKENS_PER_IMAGE_APPROX


def estimate_cost(
    input_tokens: int,
    output_tokens: int,
    model: str = DEFAULT_MODEL,
) -> CostEstimate:
    in_rate, out_rate = PRICING_USD_PER_M.get(model, PRICING_USD_PER_M[DEFAULT_MODEL])
    cost = (input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate
    return CostEstimate(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=round(cost, 6),
        model=model,
    )


# ---------------------------------------------------------------------------
# API availability
# ---------------------------------------------------------------------------


def _get_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()


def is_available() -> bool:
    """True if a non-empty Gemini API key is present in the environment."""
    return bool(_get_api_key())


# ---------------------------------------------------------------------------
# Network call — kept tiny on purpose so it's easy to mock in tests
# ---------------------------------------------------------------------------


def complete(
    prompt: str,
    *,
    model: str = DEFAULT_MODEL,
    max_tokens: int = 1024,
    system: Optional[str] = None,
    json_mode: bool = False,
    images: Optional[list[bytes]] = None,
) -> LLMResponse:
    """Send a single-turn request to Gemini.

    Raises `RuntimeError` if no API key is set. Callers should check
    `is_available()` first when they want to fail soft.
    """
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set. Either configure "
            "it in .env or call is_available() before invoking complete()."
        )

    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types

    client = genai.Client(api_key=api_key)

    contents: list[types.Part | str] = [prompt]
    if images:
        for img in images:
            contents.append(types.Part.from_bytes(data=img, mime_type="image/png"))

    config_kwargs: dict = {"max_output_tokens": max_tokens}
    if system:
        config_kwargs["system_instruction"] = system
    if json_mode:
        config_kwargs["response_mime_type"] = "application/json"

    candidates = [model] + [m for m in FALLBACK_MODELS if m != model]
    response = None
    last_error: Optional[Exception] = None
    for candidate in candidates:
        try:
            response = client.models.generate_content(
                model=candidate,
                contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            model = candidate
            break
        except genai_errors.APIError as exc:
            # Only quota/temporary failures justify trying a sibling
            # model; anything else (bad key, bad request) is fatal.
            if getattr(exc, "code", None) in (429, 500, 503):
                last_error = exc
                continue
            raise
    if response is None:
        raise last_error if last_error else RuntimeError("LLM call failed")

    text = (response.text or "").strip()
    usage = getattr(response, "usage_metadata", None)
    in_tok = getattr(usage, "prompt_token_count", 0) if usage else 0
    out_tok = getattr(usage, "candidates_token_count", 0) if usage else 0
    in_tok = in_tok or 0
    out_tok = out_tok or 0
    cost = estimate_cost(in_tok, out_tok, model).cost_usd

    return LLMResponse(
        text=text,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cost_usd=cost,
        model=model,
    )
