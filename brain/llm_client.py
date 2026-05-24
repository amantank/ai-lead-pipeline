"""
Reusable async Ollama LLM client with retry logic, fallback model support,
timeout handling, and structured JSON generation.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

import ollama
from loguru import logger
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings


# ── Configuration ────────────────────────────────────────────────────────────

class LLMSettings(BaseSettings):
    """LLM configuration loaded from environment variables."""

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_temperature: float = 0.7
    ollama_timeout: int = 120  # seconds
    ollama_max_retries: int = 3
    ollama_fallback_model: str = "llama3.2:3b"

    class Config:
        env_file = ".env"
        extra = "ignore"


class LLMResponse(BaseModel):
    """Wrapper around a raw Ollama response with usage metadata."""

    content: str = Field(..., description="Generated text content")
    model: str = Field(..., description="Model that produced the response")
    tokens_prompt: int = Field(0, description="Prompt token count")
    tokens_completion: int = Field(0, description="Completion token count")
    latency_ms: float = Field(0.0, description="End-to-end latency in milliseconds")


# ── Client ───────────────────────────────────────────────────────────────────

class OllamaClient:
    """
    Async wrapper around the ``ollama`` Python package.

    Features
    --------
    * Configurable base URL, model, and temperature.
    * ``generate`` / ``chat`` / ``generate_json`` methods.
    * Automatic retries with exponential back-off.
    * Timeout handling (raises ``asyncio.TimeoutError``).
    * Fallback model support — if the primary model fails, the client
      transparently retries with the configured fallback model.
    * Structured logging of token usage and latency via *loguru*.
    """

    def __init__(self, settings: LLMSettings | None = None) -> None:
        self.settings = settings or LLMSettings()
        self._client = ollama.AsyncClient(host=self.settings.ollama_base_url)
        logger.info(
            "OllamaClient initialised — model={model}, fallback={fallback}, "
            "base_url={url}, timeout={timeout}s",
            model=self.settings.ollama_model,
            fallback=self.settings.ollama_fallback_model,
            url=self.settings.ollama_base_url,
            timeout=self.settings.ollama_timeout,
        )

    # ── Public API ───────────────────────────────────────────────────────

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        *,
        temperature: float | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        """Generate a completion for a single prompt (optionally with a system prompt)."""

        messages = self._build_messages(prompt, system_prompt)
        return await self._call_with_retry(
            messages=messages,
            temperature=temperature,
            model=model,
        )

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        """Send a multi-turn conversation and return the assistant reply."""

        return await self._call_with_retry(
            messages=messages,
            temperature=temperature,
            model=model,
        )

    async def generate_json(
        self,
        prompt: str,
        system_prompt: str | None = None,
        *,
        temperature: float | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """
        Generate a completion and parse the output as JSON.

        The model is instructed to respond *only* with valid JSON.
        Falls back to extracting the first ``{…}`` block if the model
        wraps its answer in markdown fences.
        """

        json_system = (
            (system_prompt + "\n\n" if system_prompt else "")
            + "IMPORTANT: You MUST respond with valid JSON only. "
            "Do NOT include any text outside the JSON object. "
            "Do NOT wrap your answer in markdown code fences."
        )
        response = await self.generate(
            prompt,
            system_prompt=json_system,
            temperature=temperature,
            model=model,
        )
        return self._parse_json(response.content)

    # ── Internals ────────────────────────────────────────────────────────

    @staticmethod
    def _build_messages(
        prompt: str, system_prompt: str | None
    ) -> list[dict[str, str]]:
        msgs: list[dict[str, str]] = []
        if system_prompt:
            msgs.append({"role": "system", "content": system_prompt})
        msgs.append({"role": "user", "content": prompt})
        return msgs

    async def _call_with_retry(
        self,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        """
        Call Ollama with exponential back-off.  If all retries fail on the
        primary model, transparently retry once with the fallback model.
        """

        target_model = model or self.settings.ollama_model
        temp = temperature if temperature is not None else self.settings.ollama_temperature

        try:
            return await self._attempt(messages, target_model, temp)
        except Exception as primary_err:
            fallback = self.settings.ollama_fallback_model
            if target_model == fallback:
                raise
            logger.warning(
                "Primary model '{model}' exhausted retries ({err}). "
                "Falling back to '{fallback}'.",
                model=target_model,
                err=primary_err,
                fallback=fallback,
            )
            return await self._attempt(messages, fallback, temp)

    async def _attempt(
        self,
        messages: list[dict[str, str]],
        model: str,
        temperature: float,
    ) -> LLMResponse:
        """Try up to ``max_retries`` times with exponential back-off."""

        last_exc: Exception | None = None
        for attempt in range(1, self.settings.ollama_max_retries + 1):
            try:
                return await self._single_call(messages, model, temperature)
            except asyncio.TimeoutError:
                last_exc = asyncio.TimeoutError(
                    f"Ollama call timed out after {self.settings.ollama_timeout}s"
                )
                logger.warning(
                    "Timeout on attempt {attempt}/{max} for model '{model}'",
                    attempt=attempt,
                    max=self.settings.ollama_max_retries,
                    model=model,
                )
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Error on attempt {attempt}/{max} for model '{model}': {err}",
                    attempt=attempt,
                    max=self.settings.ollama_max_retries,
                    model=model,
                    err=exc,
                )

            if attempt < self.settings.ollama_max_retries:
                backoff = 2 ** (attempt - 1)
                logger.debug("Backing off for {sec}s before retry", sec=backoff)
                await asyncio.sleep(backoff)

        raise last_exc  # type: ignore[misc]

    async def _single_call(
        self,
        messages: list[dict[str, str]],
        model: str,
        temperature: float,
    ) -> LLMResponse:
        """Execute one Ollama chat call with a timeout."""

        t0 = time.perf_counter()
        raw: dict[str, Any] = await asyncio.wait_for(
            self._client.chat(
                model=model,
                messages=messages,
                options={"temperature": temperature},
            ),
            timeout=self.settings.ollama_timeout,
        )
        latency_ms = (time.perf_counter() - t0) * 1000

        content: str = raw.get("message", {}).get("content", "")
        prompt_tokens: int = raw.get("prompt_eval_count", 0) or 0
        completion_tokens: int = raw.get("eval_count", 0) or 0

        logger.info(
            "LLM response — model={model} | prompt_tokens={pt} | "
            "completion_tokens={ct} | latency={lat:.0f}ms",
            model=model,
            pt=prompt_tokens,
            ct=completion_tokens,
            lat=latency_ms,
        )

        return LLMResponse(
            content=content,
            model=model,
            tokens_prompt=prompt_tokens,
            tokens_completion=completion_tokens,
            latency_ms=latency_ms,
        )

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        """
        Parse JSON from LLM output, tolerating markdown fences and
        leading/trailing whitespace.
        """

        cleaned = text.strip()

        # Strip markdown code fences (```json ... ``` or ``` ... ```)
        if cleaned.startswith("```"):
            first_newline = cleaned.index("\n") if "\n" in cleaned else 3
            cleaned = cleaned[first_newline + 1 :]
        if cleaned.endswith("```"):
            cleaned = cleaned[: -3]
        cleaned = cleaned.strip()

        # Try direct parse first
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass

        # Fallback: extract the first top-level { … } block
        start = cleaned.find("{")
        if start == -1:
            raise ValueError(f"No JSON object found in LLM output: {text[:200]!r}")
        depth, end = 0, start
        for i, ch in enumerate(cleaned[start:], start=start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        return json.loads(cleaned[start : end + 1])
