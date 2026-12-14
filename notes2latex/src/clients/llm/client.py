"""LiteLLM client — thin async wrapper for model completions."""

import logging

import litellm

litellm.suppress_debug_info = True
logging.getLogger("LiteLLM").setLevel(logging.WARNING)


async def acompletion(
    model: str,
    messages: list[dict],
    temperature: float,
    max_tokens: int,
    api_key: str | None = None,
) -> str:
    """Run an async litellm completion and return the text content."""
    if model.lower().startswith("gemini-"):
        model = f"gemini/{model}"

    is_gemini = "gemini" in model.lower()
    prefix = "openrouter/google/" if model.startswith("openrouter/") else "gemini/"
    candidate_models = [model]
    if is_gemini:
        for backup in (f"{prefix}gemini-3.8-flash", f"{prefix}gemini-3.5-flash-lite"):
            if backup not in candidate_models:
                candidate_models.append(backup)

    last_error: Exception | None = None
    for candidate in candidate_models:
        kwargs: dict = {
            "model": candidate,
            "messages": messages,
            "max_tokens": max(max_tokens, 65536) if is_gemini else max_tokens,
            "num_retries": 2,
            "stream": True,
        }
        if is_gemini:
            kwargs["reasoning_effort"] = "low"
        else:
            kwargs["temperature"] = temperature

        if api_key is not None:
            kwargs["api_key"] = api_key

        try:
            response = await litellm.acompletion(**kwargs)
            parts: list[str] = []
            finish_reason = None
            async for chunk in response:
                choice = chunk.choices[0]
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
                delta = getattr(choice.delta, "content", None)
                if delta:
                    parts.append(delta)
            content = "".join(parts)
            if not content:
                raise RuntimeError(
                    f"LLM returned empty content (finish_reason={finish_reason}). "
                    "Try increasing max_tokens or verifying fewer steps at once."
                )
            return content
        except (
            litellm.APIConnectionError,
            litellm.ServiceUnavailableError,
            litellm.RateLimitError,
        ) as exc:
            last_error = exc
            continue

    raise last_error  # type: ignore[misc]
