"""
Message drafter — generates hyper-personalised outreach messages using Ollama.

Loads the prompt template from ``brain/prompts/outreach.txt``, supports
multiple tone settings, and runs anti-spam checks on the generated copy.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

from brain.llm_client import OllamaClient, LLMSettings


# ── Result model ─────────────────────────────────────────────────────────────

class DraftedMessage(BaseModel):
    """Structured output from the message-drafting step."""

    subject: str = Field(..., description="Short, specific email subject line")
    body: str = Field(..., description="Outreach message body (plain text)")
    tone: str = Field(..., description="Tone used: casual / professional / consultative")
    personalization_hooks: list[str] = Field(
        default_factory=list,
        description="Specific details referenced to personalise the message",
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Model's self-assessed confidence in the draft quality",
    )


# ── Anti-spam blocklist ──────────────────────────────────────────────────────

_GENERIC_PHRASES: list[str] = [
    "i hope this message finds you well",
    "i hope this email finds you well",
    "i came across your post",
    "i noticed you were looking for",
    "i stumbled upon your",
    "i wanted to reach out",
    "just wanted to touch base",
    "i'd love to connect",
    "let's schedule a call",
    "synergy",
    "game-changer",
    "circle back",
    "low-hanging fruit",
    "move the needle",
    "leverage our platform",
    "revolutionary solution",
    "industry-leading",
    "best-in-class",
]


def _check_spam(body: str) -> list[str]:
    """Return a list of generic phrases found in *body* (case-insensitive)."""
    lower = body.lower()
    return [phrase for phrase in _GENERIC_PHRASES if phrase in lower]


# ── Prompt loader ────────────────────────────────────────────────────────────

_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "outreach.txt"


def _load_prompt_template() -> str:
    if not _PROMPT_PATH.exists():
        raise FileNotFoundError(
            f"Outreach prompt template not found at {_PROMPT_PATH}. "
            "Ensure brain/prompts/outreach.txt exists."
        )
    return _PROMPT_PATH.read_text(encoding="utf-8")


# ── Drafter ──────────────────────────────────────────────────────────────────

class MessageDrafter:
    """
    Drafts personalised outreach messages by feeding an enriched lead dossier,
    the client's service description, and a tone setting into an Ollama model.

    Anti-spam safeguards
    --------------------
    After generation the draft is scanned for generic/spammy phrases.
    If any are found, the drafter automatically re-generates with an explicit
    instruction to avoid those phrases (up to ``max_rewrites`` times).

    Parameters
    ----------
    llm_client : OllamaClient, optional
        Pre-configured client; a default one is created otherwise.
    drafter_model : str, optional
        Override the model used for drafting.
    max_rewrites : int
        Maximum number of anti-spam re-generation attempts (default 2).
    """

    VALID_TONES: set[str] = {"casual", "professional", "consultative"}

    def __init__(
        self,
        llm_client: OllamaClient | None = None,
        drafter_model: str | None = None,
        max_rewrites: int = 2,
    ) -> None:
        self._llm = llm_client or OllamaClient(LLMSettings())
        self._model = drafter_model
        self._max_rewrites = max_rewrites
        self._template = _load_prompt_template()
        logger.info(
            "MessageDrafter ready (model override={m}, max_rewrites={r})",
            m=self._model or "default",
            r=self._max_rewrites,
        )

    async def draft(
        self,
        dossier: dict[str, Any],
        service_description: str,
        tone: Literal["casual", "professional", "consultative"] = "professional",
    ) -> DraftedMessage:
        """
        Generate a personalised outreach message.

        Parameters
        ----------
        dossier : dict
            Enriched lead profile produced by :class:`ProfileEnricher`.
        service_description : str
            One-paragraph description of what the client offers.
        tone : str
            One of ``casual``, ``professional``, ``consultative``.

        Returns
        -------
        DraftedMessage
            The drafted message with subject, body, personalization hooks,
            and confidence score.

        Raises
        ------
        ValueError
            If the tone is not one of the valid options.
        """

        if tone not in self.VALID_TONES:
            raise ValueError(
                f"Invalid tone '{tone}'. Must be one of {self.VALID_TONES}"
            )

        prompt = self._render_prompt(dossier, service_description, tone)
        extra_instructions: str = ""

        for attempt in range(1, self._max_rewrites + 2):  # +1 for initial try
            full_prompt = prompt
            if extra_instructions:
                full_prompt += f"\n\n## Additional Instructions\n{extra_instructions}"

            raw: dict = await self._llm.generate_json(
                prompt=full_prompt,
                system_prompt=(
                    "You are an expert outreach copywriter. "
                    "Always respond with valid JSON matching the requested schema."
                ),
                temperature=0.7,
                model=self._model,
            )

            drafted = self._parse_result(raw, tone)

            # Anti-spam check
            spam_hits = _check_spam(drafted.body)
            if not spam_hits:
                logger.info(
                    "Draft passed anti-spam check on attempt {a}",
                    a=attempt,
                )
                return drafted

            logger.warning(
                "Draft attempt {a} contained generic phrases: {phrases}. Rewriting.",
                a=attempt,
                phrases=spam_hits,
            )

            if attempt <= self._max_rewrites:
                extra_instructions = (
                    "Your previous draft contained these BANNED generic phrases "
                    "that you MUST NOT use: "
                    + ", ".join(f'"{p}"' for p in spam_hits)
                    + ". Rewrite the message completely, avoiding all of them."
                )
            else:
                # Accept the last draft even with spam hits, but lower confidence
                logger.warning(
                    "Max rewrites reached — accepting draft with lowered confidence"
                )
                drafted.confidence = max(0.0, drafted.confidence - 0.3)
                return drafted

        # Should never reach here, but satisfy type checker
        return drafted  # type: ignore[possibly-undefined]

    # ── Helpers ──────────────────────────────────────────────────────────

    def _render_prompt(
        self,
        dossier: dict[str, Any],
        service_description: str,
        tone: str,
    ) -> str:
        """Fill the outreach prompt template with real data."""

        # Build a readable dossier summary for the prompt
        dossier_text = json.dumps(dossier, indent=2, default=str)

        # Extract key fields with safe fallbacks
        pain_points = dossier.get("pain_points", [])
        if isinstance(pain_points, list):
            pain_str = ", ".join(str(p) for p in pain_points) or "Not identified"
        else:
            pain_str = str(pain_points)

        return self._template.format(
            service_description=service_description,
            author=dossier.get("author", "Unknown"),
            platform=dossier.get("platform", "Unknown"),
            original_post=dossier.get("original_content", "N/A"),
            pain_points=pain_str,
            dossier=dossier_text,
            tone=tone,
        )

    @staticmethod
    def _parse_result(raw: dict, tone: str) -> DraftedMessage:
        """Validate and coerce the raw JSON into a ``DraftedMessage``."""

        # Coerce confidence
        confidence = raw.get("confidence", 0.5)
        if isinstance(confidence, str):
            try:
                confidence = float(confidence)
            except ValueError:
                confidence = 0.5
        confidence = max(0.0, min(1.0, float(confidence)))

        return DraftedMessage(
            subject=str(raw.get("subject", "Quick question")),
            body=str(raw.get("body", "")),
            tone=str(raw.get("tone", tone)),
            personalization_hooks=[
                str(h) for h in raw.get("personalization_hooks", [])
            ],
            confidence=confidence,
        )
