"""Structured output for the brief, and the guardrails every model answer passes through.

The model is only ever asked for words: a headline, a cause summary, an action and an
owner. Which metrics are in the brief, how severe each one is, and whether any variance
is unexplained are facts the reconciliation already decided, so assemble_brief() copies
them from the deterministic payload instead of asking the model to repeat them.

Two checks then run on whatever the model wrote:
  check_brief()         the brief's facts still match the payload it was built from.
  unverified_numbers()  every figure in the text appears in a tool output, the payload,
                        the config or the question. A figure that appears in none of
                        them was invented or calculated, and the answer is rejected.
"""
import json
import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Owner = Literal["Finance", "Growth/GTM", "Fulfillment/Ops", "Engineering"]
Severity = Literal["ok", "warn", "critical"]


class VarianceActionItem(BaseModel):
    metric: str
    severity: Severity
    root_cause_summary: str = Field(description="Plain-English explanation grounded strictly in known_causes")
    recommended_action: str = Field(description="Concrete next step for Ops, Finance, or GTM")
    owner: Owner


class WeeklyExecutiveBrief(BaseModel):
    headline: str = Field(description="One-sentence status of revenue and funnel health")
    key_findings: list[VarianceActionItem]
    unexplained_variance_flag: bool = Field(
        description="True only if unexplained_amount != 0 in the deterministic payload"
    )


class FindingNarrative(BaseModel):
    """What the model writes about one exception. No severity and no numbers of its own."""
    model_config = ConfigDict(extra="forbid")

    metric: str = Field(description="The metric key exactly as given in the payload, e.g. refunds")
    root_cause_summary: str = Field(description="One or two plain sentences on why the systems disagree, "
                                                "using only the causes and figures in the payload")
    recommended_action: str = Field(description="One concrete next step")
    owner: Owner


class BriefNarrative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(description="One sentence on revenue and funnel health this week")
    findings: list[FindingNarrative] = Field(description="Exactly one entry per exception in the payload")


class GuardrailError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


# ---------------------------------------------------------------- facts from the payload

def payload_has_unexplained(payload: dict) -> bool:
    """Recomputed from the exceptions themselves, never read from a flag someone else set."""
    return any(not e["causes"] or e["unexplained"] not in (None, 0) for e in payload["exceptions"])


def assemble_brief(narrative: BriefNarrative, payload: dict) -> WeeklyExecutiveBrief:
    """Join the model's words to the payload's facts. Raises if they do not line up."""
    written = {f.metric: f for f in narrative.findings}
    expected = [e["metric"] for e in payload["exceptions"]]
    problems = [f"no finding written for {m}" for m in expected if m not in written]
    problems += [f"finding written for {m}, which is not an exception this week" for m in written if m not in expected]
    if len(written) != len(narrative.findings):
        problems.append("the same metric appears in more than one finding")
    if problems:
        raise GuardrailError(problems)
    return WeeklyExecutiveBrief(
        headline=narrative.headline,
        key_findings=[VarianceActionItem(
            metric=e["metric"],
            severity=e["severity"],
            root_cause_summary=written[e["metric"]].root_cause_summary,
            recommended_action=written[e["metric"]].recommended_action,
            owner=written[e["metric"]].owner,
        ) for e in payload["exceptions"]],
        unexplained_variance_flag=payload_has_unexplained(payload),
    )


def check_brief(brief: WeeklyExecutiveBrief, payload: dict, *number_sources) -> None:
    """Raise GuardrailError unless the brief agrees with the payload in every fact and figure."""
    problems = []
    truth = payload_has_unexplained(payload)
    if truth and not brief.unexplained_variance_flag:
        problems.append("unexplained_variance_flag is False but the payload has unexplained variance")
    if brief.unexplained_variance_flag and not truth:
        problems.append("unexplained_variance_flag is True but the payload explains every variance")

    severities = {e["metric"]: e["severity"] for e in payload["exceptions"]}
    found = [f.metric for f in brief.key_findings]
    if sorted(found) != sorted(severities):
        problems.append(f"findings cover {sorted(found)} but the exceptions are {sorted(severities)}")
    for f in brief.key_findings:
        if f.metric in severities and f.severity != severities[f.metric]:
            problems.append(f"{f.metric} is {severities[f.metric]} in the payload but {f.severity} in the brief")

    text = " ".join([brief.headline] + [f"{f.root_cause_summary} {f.recommended_action}" for f in brief.key_findings])
    loose = unverified_numbers(text, payload, *number_sources)
    if loose:
        problems.append(f"figures not found in any tool output or payload: {', '.join(loose)}")
    if problems:
        raise GuardrailError(problems)


# ---------------------------------------------------------------- the number guardrail

# A number: digits, optional thousands commas, optional decimals. Not part of a word or id.
_NUMBER = re.compile(r"(?<![A-Za-z_\d])\d+(?:,\d{3})*(?:\.\d+)?")
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)


def _as_text(source) -> str:
    return source if isinstance(source, str) else json.dumps(source, default=str)


def numbers_in(source) -> set[Decimal]:
    """Every number in a string or JSON-able object, as a value: 2,278.93 == 2278.93, 5.0 == 5."""
    return {Decimal(m.group().replace(",", "")).normalize() for m in _NUMBER.finditer(_as_text(source))}


def unverified_numbers(text: str, *sources) -> list[str]:
    """Figures in `text` that appear in none of `sources`, as written. Empty means it passes.

    Signs are ignored ("off by 285.53" matches a variance of -285.53) and so are the
    markers of a numbered list. Nothing else is: 72.3 does not match 72.34.
    """
    allowed = set().union(*(numbers_in(s) for s in sources)) if sources else set()
    loose = []
    for m in _NUMBER.finditer(_LIST_MARKER.sub("", text)):
        if Decimal(m.group().replace(",", "")).normalize() not in allowed and m.group() not in loose:
            loose.append(m.group())
    return loose
