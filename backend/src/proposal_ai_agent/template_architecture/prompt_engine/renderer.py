"""One configured Jinja environment for all global prompt policies."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError

from ..models import PromptRenderInput, PromptRenderResult


POLICY_DIRECTORY = Path(__file__).resolve().parent / "policies"

ENVIRONMENT = Environment(
    loader=FileSystemLoader(str(POLICY_DIRECTORY)),
    undefined=StrictUndefined,
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=False,
)


class PromptRenderingError(ValueError):
    pass


class JinjaPromptRenderer:
    """Render already-sanitized PromptRenderInput; no package metadata is accepted."""

    def render(
        self,
        *,
        policy_id: str,
        system_template: str,
        user_template: str,
        render_input: PromptRenderInput,
    ) -> PromptRenderResult:
        context = render_input.model_dump(mode="python")
        try:
            system = ENVIRONMENT.get_template(system_template).render(**context).strip()
            user = ENVIRONMENT.get_template(user_template).render(**context).strip()
        except TemplateError as error:
            raise PromptRenderingError(f"prompt policy rendering failed: {error}") from error
        return PromptRenderResult(
            policy_id=policy_id, system_prompt=system, user_prompt=user
        )

    def render_template(self, template_name: str, context: Mapping[str, Any]) -> str:
        """Narrow diagnostic seam used to prove StrictUndefined behavior."""
        try:
            return ENVIRONMENT.get_template(template_name).render(**dict(context)).strip()
        except TemplateError as error:
            raise PromptRenderingError(f"prompt policy rendering failed: {error}") from error


__all__ = ["ENVIRONMENT", "JinjaPromptRenderer", "PromptRenderingError"]
