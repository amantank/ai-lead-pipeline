"""
Lead qualification engine — scores and categorises leads using Ollama.

Uses temperature=0 for deterministic scoring and loads the prompt template
from ``brain/prompts/qualifier.txt``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from brain.llm_client import OllamaClient, LLMSettings
from monitors.base_monitor import Lead


# ── Result model ─────────────────────────────────────────────────────────────

class QualificationResult(BaseModel):
    """Structured output from the lead-qualification step."""

    score: int = Field(..., ge=0, le=100, description="Relevance score 0-100")
    intent: Literal["buying", "researching", "venting", "spam", "other"] = Field(
        ..., description="Classified intent of the author"
    )
    reasoning: str = Field(..., description="2-3 sentence explanation of the score")
    recommended_action: Literal["outreach", "monitor", "skip"] = Field(
        ..., description="Next-step recommendation"
    )
    pain_points: list[str] = Field(default_factory=list, description="Identified pain points")


# ── Prompt loader ────────────────────────────────────────────────────────────

_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "qualifier.txt"


def _load_prompt_template() -> str:
    """Read the qualifier prompt template from disk (cached after first call)."""
    if not _PROMPT_PATH.exists():
        raise FileNotFoundError(
            f"Qualifier prompt template not found at {_PROMPT_PATH}. "
            "Ensure brain/prompts/qualifier.txt exists."
        )
    return _PROMPT_PATH.read_text(encoding="utf-8")


# ── Qualifier class ──────────────────────────────────────────────────────────

class LeadQualifier:
    """
    Qualifies a :class:`Lead` against an Ideal Customer Profile (ICP) using
    a local Ollama model.

    Parameters
    ----------
    llm_client : OllamaClient, optional
        Pre-configured client. If ``None``, a new one is created with
        default settings.
    qualifier_model : str, optional
        Override the model used for qualification (e.g. a faster/smaller
        model dedicated to scoring).
    """

    def __init__(
        self,
        llm_client: OllamaClient | None = None,
        qualifier_model: str | None = None,
    ) -> None:
        self._llm = llm_client or OllamaClient(LLMSettings())
        self._model = qualifier_model
        self._template = _load_prompt_template()
        logger.info("LeadQualifier ready (model override={m})", m=self._model or "default")

    async def qualify(self, lead: Lead, icp_description: str) -> QualificationResult:
        """
        Score and classify *lead* against the given ICP.

        Returns a :class:`QualificationResult` with score, intent, reasoning,
        recommended action, and identified pain points.
        """

        prompt = self._render_prompt(lead, icp_description)

        logger.debug(
            "Qualifying lead id={id} from {platform} by @{author}",
            id=lead.id,
            platform=lead.platform,
            author=lead.author,
        )

        raw: dict = await self._llm.generate_json(
            prompt=prompt,
            system_prompt=(
                "You are a precise lead-qualification AI. "
                "Always respond with valid JSON matching the requested schema."
            ),
            temperature=0.0,  # deterministic scoring
            model=self._model,
        )

        result = self._parse_result(raw)

        logger.info(
            "Lead {id} qualified — score={score}, intent={intent}, "
            "action={action}",
            id=lead.id,
            score=result.score,
            intent=result.intent,
            action=result.recommended_action,
        )

        return result

    # ── Helpers ──────────────────────────────────────────────────────────

    def _render_prompt(self, lead: Lead, icp_description: str) -> str:
        """Fill the template with concrete lead data."""

        return self._template.format(
            icp_description=icp_description,
            platform=lead.platform,
            author=lead.author,
            channel=lead.metadata.get("subreddit") or lead.metadata.get("channel") or "N/A",
            title=lead.metadata.get("title") or "N/A",
            content=lead.content,
            keyword_matched=", ".join(lead.matched_keywords) if lead.matched_keywords else "N/A",
        )

    @staticmethod
    def _parse_result(raw: dict) -> QualificationResult:
        """
        Validate and coerce the raw JSON dict into a ``QualificationResult``.

        Gracefully handles minor LLM deviations (e.g. score as string,
        missing fields) to avoid pipeline crashes.
        """

        # Coerce score
        score = raw.get("score", 0)
        if isinstance(score, str):
            score = int(score)
        score = max(0, min(100, score))

        # Coerce intent
        valid_intents = {"buying", "researching", "venting", "spam", "other"}
        intent = str(raw.get("intent", "other")).lower().strip()
        if intent not in valid_intents:
            intent = "other"

        # Coerce action
        valid_actions = {"outreach", "monitor", "skip"}
        action = str(raw.get("recommended_action", "skip")).lower().strip()
        if action not in valid_actions:
            action = "skip"

        return QualificationResult(
            score=score,
            intent=intent,  # type: ignore[arg-type]
            reasoning=str(raw.get("reasoning", "No reasoning provided.")),
            recommended_action=action,  # type: ignore[arg-type]
            pain_points=[str(p) for p in raw.get("pain_points", [])],
        )
