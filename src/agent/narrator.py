"""The weekly executive brief: the weekly report's exceptions, triaged and assigned.

    ./run.sh report --explain             model-written if credentials are set, else offline
    ./run.sh report --dry-run --explain   same, from the synthetic sample
    ./run.sh report --explain --offline   never call the model

Every run starts by building one deterministic payload from SQL. In live mode the model
reads it, may call the read-only tools, and returns a headline plus one cause summary,
action and owner per exception. That narrative is then joined to the payload's facts and
checked figure by figure. If the model is unavailable, fails twice, or writes a number the
tools never returned, the brief is rendered from the payload alone. So a brief is always
produced, and no figure in it ever came from a model.
"""
import json
import sys
from datetime import date, datetime, timedelta

from pydantic import ValidationError

from src.config import REPORTS_DIR
from src.reconcile.reconcile import compute_metrics, explain, fmt, unexplained
from src.report.weekly import LABELS, change, last_full_week, truth_values
from src.reconcile.metrics import METRIC_ORDER

from . import llm
from .schemas import (BriefNarrative, FindingNarrative, GuardrailError, WeeklyExecutiveBrief,
                      assemble_brief, check_brief, payload_has_unexplained)
from .tools import Toolbox

EXAMPLES_PER_CAUSE = 3
SYSTEM_NAMES = {"shopify": "Shopify", "klaviyo": "Klaviyo", "posthog": "PostHog"}

# Who acts on a variance in each metric, and what they do, when no model is writing.
PLAYBOOK = {
    "order_count": ("Engineering", "Check the Shopify to Klaviyo order sync for the listed orders and confirm test orders are excluded in Klaviyo."),
    "gross_revenue": ("Engineering", "Check the Shopify to Klaviyo order sync for the listed orders and confirm test orders are excluded in Klaviyo."),
    "active_customers": ("Engineering", "Check the Shopify to Klaviyo order sync for the listed orders and confirm test orders are excluded in Klaviyo."),
    "refunds": ("Finance", "Report refunds from Shopify only, and review the listed orders before closing the week."),
    "net_revenue": ("Finance", "Report net revenue from Shopify only; the gap follows from the refund and order variances above."),
    "quiz_email_captures": ("Engineering", "Check that the quiz identifies the visitor in PostHog at the email step for the listed leads."),
    "quiz_store_taps": ("Growth/GTM", "Report store taps from PostHog; Klaviyo only sees visitors who gave an email."),
    "capture_to_store_tap_rate": ("Growth/GTM", "Quote the PostHog rate; the Klaviyo rate inherits the capture and tap gaps above."),
}


# ---------------------------------------------------------------- the deterministic payload

def build_payload(con, as_of: date, settings: dict, dry_run: bool) -> dict:
    """Everything the brief may say, computed by SQL before any model is involved."""
    start, end = last_full_week(as_of)
    prior_start, prior_end = start - timedelta(days=7), end - timedelta(days=7)
    current_rows = compute_metrics(con, start, end, settings)
    current = truth_values(current_rows)
    prior = truth_values(compute_metrics(con, prior_start, prior_end, settings))
    toolbox = Toolbox(con, start, end, settings)

    exceptions = []
    for e in explain(con, current_rows, start, end, settings):
        examples = {c["cause"]: c for c in
                    toolbox.get_top_variance_orders(e.metric, limit=EXAMPLES_PER_CAUSE)["causes"]}
        exceptions.append({
            "metric": e.metric,
            "label": LABELS[e.metric],
            "source": e.source,
            "source_of_truth": settings["source_of_truth"][e.metric],
            "severity": e.severity,
            "variance": e.variance,
            "variance_pct": e.variance_pct,
            "causes": [{
                "cause": c.label,
                "records": c.records,
                "effect": c.effect,
                "share_of_variance_pct": (round(c.effect / e.variance * 100, 1)
                                          if c.effect is not None and e.variance else None),
                "record_kind": examples.get(c.label, {}).get("record_kind"),
                "example_records": [r["id"] for r in examples.get(c.label, {}).get("records", [])],
            } for c in e.causes],
            "explained": e.explained,
            "unexplained": unexplained(e),
        })

    payload = {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "prior_window": {"start": prior_start.isoformat(), "end": prior_end.isoformat()},
        "timezone": settings["timezone"],
        "data": "synthetic sample" if dry_run else "real exports",
        "metrics": [{
            "metric": m,
            "label": LABELS[m],
            "this_week": current[m],
            "prior_week": prior[m],
            "change": change(current[m], prior[m]),
            "source_of_truth": settings["source_of_truth"][m],
        } for m in METRIC_ORDER],
        "exceptions": exceptions,
        "summary": {
            "exceptions": len(exceptions),
            "critical": sum(e["severity"] == "critical" for e in exceptions),
            "warn": sum(e["severity"] == "warn" for e in exceptions),
        },
    }
    payload["unexplained_variance_flag"] = payload_has_unexplained(payload)
    return payload


# ---------------------------------------------------------------- narrative without a model

def _cause_text(c: dict) -> str:
    text = f"{c['cause']} ({c['records']} records"
    if c["effect"] is not None:
        text += f", effect {fmt(c['effect'])}"
        if c["share_of_variance_pct"] is not None:
            text += f", {c['share_of_variance_pct']:.1f}% of the variance"
    text += ")"
    if c["example_records"]:
        text += f", e.g. {', '.join(c['example_records'])}"
    return text


def deterministic_narrative(payload: dict) -> BriefNarrative:
    """The same shape the model returns, filled in from the payload and the playbook."""
    s = payload["summary"]
    net = next(m for m in payload["metrics"] if m["metric"] == "net_revenue")
    if not s["exceptions"]:
        status = "every system agrees with its source of truth within threshold"
    else:
        state = ("some variance is unexplained" if payload["unexplained_variance_flag"]
                 else "all count and money variance is explained by known causes")
        status = f"{s['exceptions']} variances need attention ({s['critical']} critical, {s['warn']} warn) and {state}"
    headline = (f"Net revenue was {fmt(net['this_week'])} this week, a change of {net['change']} on the prior week; "
                f"{status}.")

    findings = []
    for e in payload["exceptions"]:
        pct = "" if e["variance_pct"] is None else f" ({e['variance_pct']:.2f}%)"
        summary = (f"{SYSTEM_NAMES[e['source']]} is off by {fmt(e['variance'])}{pct} "
                   f"against {SYSTEM_NAMES[e['source_of_truth']]}, the source of truth. ")
        if not e["causes"]:
            summary += "No known cause matched, so it needs a record-by-record review."
        else:
            summary += f"Largest cause: {_cause_text(e['causes'][0])}."
            if len(e["causes"]) > 1:
                summary += " Further known causes are listed below."
            if e["unexplained"] not in (None, 0):
                summary += f" {fmt(e['unexplained'])} is still unexplained."
        owner, action = PLAYBOOK[e["metric"]]
        findings.append(FindingNarrative(metric=e["metric"], root_cause_summary=summary,
                                         recommended_action=action, owner=owner))
    return BriefNarrative(headline=headline, findings=findings)


# ---------------------------------------------------------------- narrative from the model

def live_brief(payload: dict, toolbox: Toolbox, client=None) -> WeeklyExecutiveBrief:
    """Ask the model for the narrative, then verify it. One retry with the reasons, then give up."""
    system = llm.system_prompt(toolbox)
    messages = [{"role": "user", "content": (
        "Write this week's executive brief from the payload below. Return one finding for every entry "
        "in `exceptions` and no others, keyed by its `metric`. For each: a one or two sentence cause "
        "summary a non-technical reader can follow, one concrete next step, and the team that owns it. "
        "Use the tools if you need the specific orders or a definition. Quote figures exactly as they "
        "appear in the payload or a tool output.\n\n" + json.dumps(payload, default=str)
    )}]
    last_error = None
    for _ in range(2):
        text = llm.run_turn(messages, toolbox, system, BriefNarrative.model_json_schema(), client)
        try:
            brief = assemble_brief(BriefNarrative.model_validate_json(text), payload)
            check_brief(brief, payload, [c["output"] for c in toolbox.calls], system)
            return brief
        except (ValidationError, GuardrailError) as exc:
            last_error = exc
            messages.append({"role": "user", "content": (
                f"That brief was rejected by the guardrail: {exc}. Rewrite it. Use only figures that "
                "appear verbatim in the payload or a tool output, and one finding per exception.")})
    raise GuardrailError([f"model brief rejected twice: {last_error}"])


# ---------------------------------------------------------------- rendering

def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render(brief: WeeklyExecutiveBrief, payload: dict, produced_by: str) -> str:
    w, labels = payload["window"], {m["metric"]: m["label"] for m in payload["metrics"]}
    lines = [
        f"# Weekly executive brief, {w['start']} to {w['end']}",
        "",
        f"**{brief.headline}**",
        "",
        ("**Unexplained variance: yes.** At least one variance is not fully accounted for by a known cause."
         if brief.unexplained_variance_flag else
         "**Unexplained variance: none.** Every count and money variance is fully accounted for by a known cause."),
        "",
        "## Key findings",
        "",
    ]
    if not brief.key_findings:
        lines.append("None. Every system agrees with its source of truth within threshold this week.")
    else:
        lines += ["| metric | severity | owner | what happened | next step |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {labels[f.metric]} | {f.severity} | {f.owner} | {_cell(f.root_cause_summary)} | "
                  f"{_cell(f.recommended_action)} |" for f in brief.key_findings]

    lines += ["", "## The numbers behind it", "",
              "Straight from SQL. Nothing in this section was written by a model.", "",
              "| metric | this week | prior week | change | source of truth |",
              "| --- | ---: | ---: | ---: | --- |"]
    lines += [f"| {m['label']} | {fmt(m['this_week'])} | {fmt(m['prior_week'])} | {m['change']} | {m['source_of_truth']} |"
              for m in payload["metrics"]]

    if payload["exceptions"]:
        lines += ["", "### Variance by known cause", ""]
    for e in payload["exceptions"]:
        pct = "" if e["variance_pct"] is None else f" ({e['variance_pct']:.2f}%)"
        lines.append(f"- **{e['label']}**: {e['source']} is off by {fmt(e['variance'])}{pct} "
                     f"against {e['source_of_truth']}, {e['severity']}.")
        lines += [f"  - {_cause_text(c)}" for c in e["causes"]]
        if not e["causes"]:
            lines.append("  - No known cause matched.")
        elif e["unexplained"] is not None:
            lines.append(f"  - Explained: {fmt(e['explained'])} of {fmt(e['variance'])}. Unexplained: {fmt(e['unexplained'])}.")

    lines += ["", "---", "",
              f"Week runs Monday to Sunday, {payload['timezone']}, compared with "
              f"{payload['prior_window']['start']} to {payload['prior_window']['end']}. Data: {payload['data']}.",
              f"Generated {datetime.now():%Y-%m-%d %H:%M}. {produced_by}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- entry point

def produce(con, as_of: date, settings: dict, dry_run: bool, offline: bool = False, client=None) -> tuple[str, str]:
    """Build the brief on a read-only connection. Returns (markdown, 'live' or 'offline')."""
    payload = build_payload(con, as_of, settings, dry_run)
    start, end = (date.fromisoformat(payload["window"][k]) for k in ("start", "end"))
    reason = "the model was not called (--offline)" if offline else "no API credentials were set"
    if not offline and (client is not None or llm.credentials_present()):
        if not dry_run:
            print("live mode: sending weekly aggregates, order names and customer keys (no emails) "
                  "to the Anthropic API", file=sys.stderr)
        try:
            brief = live_brief(payload, Toolbox(con, start, end, settings), client)
            return render(brief, payload,
                          f"Findings written by {settings['agent']['model']} through read-only tools; "
                          "every figure in them was checked against the SQL output."), "live"
        except Exception as exc:  # the brief must still ship: any model failure falls back
            # The detail goes to stderr only. A rejected figure must never reach the document.
            reason = ("the model's draft failed verification" if isinstance(exc, GuardrailError)
                      else f"the model call failed ({type(exc).__name__})")
            print(f"brief: falling back to the offline renderer: {type(exc).__name__}: {exc}", file=sys.stderr)
    brief = assemble_brief(deterministic_narrative(payload), payload)
    check_brief(brief, payload)
    return render(brief, payload, f"Rendered without a model, from the SQL output and a fixed playbook: {reason}."), "offline"


def run(con, as_of: date, settings: dict, dry_run: bool, offline: bool = False) -> None:
    text, mode = produce(con, as_of, settings, dry_run, offline)
    REPORTS_DIR.mkdir(exist_ok=True)
    out = REPORTS_DIR / f"{'sample_' if dry_run else ''}weekly_executive_brief.md"
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"brief ({mode}) written: {out}")
