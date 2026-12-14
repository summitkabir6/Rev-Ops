"""The one place that talks to the model: system prompt, context, and the tool loop.

Both the weekly brief and the Q&A CLI go through run_turn(), so they share the same
prompt, the same four tools and the same limits. The anthropic package is imported
lazily: nothing here is needed for an offline run.
"""
import json
import os

from src.config import ROOT

from .tools import TOOL_SCHEMAS, Toolbox

# Verbatim from the specification. Shared by narrator.py and chat.py.
GUARDRAIL = (
    "You are the internal Finance & Revenue Operations Analyst for this system. "
    "Help both technical and non-technical teammates understand metrics, system "
    "rules, and reconciliation variances. STRICT RULE: Never perform mental "
    "arithmetic or invent numbers. Every dollar amount, count, and percentage you "
    "cite must come verbatim from the provided JSON payload, config files, or "
    "read-only tool outputs. If a user asks for a calculation not returned by a "
    "tool, state what data is available and do not estimate."
)

HOUSE_RULES = """
How to work:
- Call a tool before you state any figure. Copy figures exactly as returned: do not round,
  convert, total or re-derive them. The tools already return shares, remainders and thresholds.
- Say which system each figure comes from, and which system is the source of truth.
- Every figure you write is checked against the tool outputs after you answer. A figure
  that no tool returned causes the answer to be rejected.
- Records are identified by order name, customer key or PostHog person id. You have no
  access to email addresses and must not ask for or guess them.
- Write for someone who does not read SQL: short sentences, no jargon, the answer first.
- If the tools cannot answer the question, say what they can tell you instead.
"""

ARCHITECTURE = """
How this system works:
- Exports from Shopify, Klaviyo and PostHog are loaded append-only into a local DuckDB warehouse.
- SQL models resolve customer identity across the three systems and build one row per order,
  per email send and per quiz step.
- The reconciliation computes each metric independently from each system, compares it with the
  configured source of truth, flags variances by threshold, and attributes each variance to
  known causes that are written so their effects add up to the whole variance.
"""


class AgentError(RuntimeError):
    pass


def credentials_present() -> bool:
    return any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"))


def system_prompt(toolbox: Toolbox) -> str:
    """Guardrail, house rules, architecture, the active config and the latest run."""
    settings_text = (ROOT / "config" / "settings.yml").read_text(encoding="utf-8")
    overview = toolbox.get_reconciliation_overview()
    return "\n".join([
        GUARDRAIL,
        HOUSE_RULES,
        ARCHITECTURE,
        "Active configuration (config/settings.yml):",
        settings_text,
        f"Latest reconciliation run, {toolbox.start} to {toolbox.end} (the current window):",
        json.dumps(overview, default=str),
    ])


def run_turn(messages: list, toolbox: Toolbox, system: str, output_schema: dict | None = None,
             client=None) -> str:
    """Send the conversation, run any tool calls, and repeat until the model answers in text.

    `messages` is extended in place, so a caller can keep it as the conversation history.
    With output_schema set, the final text is JSON that matches the schema.
    """
    if client is None:
        import anthropic
        client = anthropic.Anthropic()
    agent = toolbox.settings["agent"]
    request = {
        "model": agent["model"],
        "max_tokens": 16000,
        "system": system,
        "tools": TOOL_SCHEMAS,
        "messages": messages,
        "output_config": {"effort": agent["effort"]},
    }
    if output_schema is not None:
        request["output_config"]["format"] = {"type": "json_schema", "schema": output_schema}
    create = client.messages.create
    if agent.get("refusal_fallback"):
        create = client.beta.messages.create
        request.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")

    for _ in range(agent["max_tool_rounds"]):
        response = create(**request)
        if response.stop_reason == "refusal":
            raise AgentError("the model declined this request")
        if response.stop_reason == "max_tokens":
            raise AgentError("the answer was cut off at the output limit")
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason != "tool_use":
            return "".join(b.text for b in response.content if b.type == "text").strip()
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            text, is_error = toolbox.call(block.name, block.input)
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error})
        messages.append({"role": "user", "content": results})
    raise AgentError(f"no answer after {agent['max_tool_rounds']} rounds of tool calls")
