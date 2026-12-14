"""Ask the reconciliation a question in plain English.

    ./run.sh ask "Why is there a refund variance between Klaviyo and Shopify?"
    ./run.sh ask "Which specific orders caused the refund discrepancy?"
    ./run.sh ask "Which system is the source of truth for quiz email captures?"
    ./run.sh ask --interactive            multi-turn session in the terminal
    ./run.sh ask --dry-run "..."          against the synthetic sample
    ./run.sh ask --offline "..."          no model: route the question to a tool and print its output

The data is loaded and the model rebuilt first (both idempotent), then the warehouse is
reopened read-only, so nothing the agent does can change it. With API credentials the
model answers using the four tools in tools.py and every figure in its answer is checked
against what those tools returned. Without credentials the question is matched to a tool
by keyword and the tool's output is printed as is, so the command always answers.
"""
import argparse
import sys
from datetime import date

from src.config import data_dir, load_settings, warehouse_path
from src.db import connect
from src.ingest.run import ingest_all
from src.model.build import build
from src.reconcile.reconcile import fmt

from . import llm
from .schemas import unverified_numbers
from .tools import Toolbox

# Most specific first: "which orders caused the refund gap" is about refunds, not orders.
METRIC_KEYWORDS = [
    ("capture_to_store_tap_rate", ("tap rate", "tap-rate", "conversion rate", "capture to store")),
    ("refunds", ("refund", "cancel")),
    ("net_revenue", ("net revenue", "net rev")),
    ("gross_revenue", ("gross", "revenue", "sales")),
    ("active_customers", ("active customer", "customers")),
    ("quiz_store_taps", ("store tap", "app store", "app-store", "taps")),
    ("quiz_email_captures", ("capture", "lead", "quiz", "email")),
    ("order_count", ("order count", "orders", "order")),
]
DEFINITION_WORDS = ("source of truth", "defin", "what is", "what does", "what counts", "threshold", "timezone",
                    "time zone", "mean")
RECORD_WORDS = ("which order", "which specific", "which lead", "which customer", "which record", "what order",
                "specific order", "list the", "show me the order", "who ")
WHY_WORDS = ("why", "cause", "varian", "discrepan", "differ", "off by", "gap", "mismatch", "explain")


def prepare(dry_run: bool):
    """Load and build with a writable connection, then hand back a read-only one."""
    path = warehouse_path(dry_run)
    con = connect(path)
    ingest_all(con, data_dir(dry_run))
    build(con)
    con.close()
    return connect(path, read_only=True)


# ---------------------------------------------------------------- offline: keyword routing

def route(question: str) -> tuple[str, dict]:
    """Pick the tool a question is asking for. Deterministic, and deliberately simple."""
    q = question.lower()
    metric = next((m for m, words in METRIC_KEYWORDS if any(w in q for w in words)), None)
    if metric and any(w in q for w in DEFINITION_WORDS):
        return "explain_metric_definition", {"metric": metric}
    if metric and any(w in q for w in RECORD_WORDS):
        return "get_top_variance_orders", {"metric": metric}
    if metric and any(w in q for w in WHY_WORDS):
        return "check_known_cause_breakdown", {"metric": metric}
    return "get_reconciliation_overview", {}


def render_tool_output(name: str, out: dict) -> str:
    if "error" in out:
        return f"error: {out['error']}"
    if name == "get_reconciliation_overview":
        w = out["window"]
        lines = [f"Reconciliation, {w['start']} to {w['end']} ({w['timezone']}):"]
        for r in out["rows"]:
            if r["is_source_of_truth"]:
                lines.append(f"  {r['label']}: {fmt(r['value'])} in {r['source']} (source of truth)")
            else:
                pct = "" if r["variance_pct"] is None else f", {r['variance_pct']:.2f}%"
                lines.append(f"      {r['source']}: {fmt(r['value'])}, variance {fmt(r['variance'])}{pct}, {r['severity']}")
        return "\n".join(lines)
    if name == "check_known_cause_breakdown":
        w = out["window"]
        lines = [f"{out['label']}, {w['start']} to {w['end']}. Source of truth: {out['source_of_truth']}."]
        if out.get("note"):
            lines.append(out["note"])
        for c in out["comparisons"]:
            pct = "" if c["variance_pct"] is None else f" ({c['variance_pct']:.2f}%)"
            lines.append(f"{c['source']} is off by {fmt(c['variance'])}{pct}, {c['severity']}. Known causes:")
            for cause in c["causes"]:
                detail = f"{cause['records']} records"
                if cause["effect"] is not None:
                    detail += f", effect {fmt(cause['effect'])}, {cause['share_of_variance_pct']:.1f}% of the variance"
                lines.append(f"  - {cause['cause']} ({detail})")
            if not c["causes"]:
                lines.append("  - none matched; needs a record-by-record review")
            if c["effects_can_be_summed"]:
                lines.append(f"  Explained: {fmt(c['explained'])} of {fmt(c['variance'])}. Unexplained: {fmt(c['unexplained'])}.")
        return "\n".join(lines)
    if name == "get_top_variance_orders":
        w = out["window"]
        lines = [f"Records behind the {out['label']} variance, {w['start']} to {w['end']} ({out['compared']}):"]
        if out.get("note"):
            lines.append(out["note"])
        for c in out["causes"]:
            lines.append(f"  {c['cause']} ({c['records_shown']} of {c['total_records']} shown, by {c['record_kind']}):")
            for r in c["records"]:
                effect = "" if r["effect"] is None else f"  effect {fmt(r['effect'])}"
                lines.append(f"    {r['id']}{effect}")
        return "\n".join(lines)
    lines = [f"{out['label']}: {out['definition']}",
             f"Source of truth: {out['source_of_truth']}. Also measured in: {', '.join(out['also_measured_in']) or 'no other system'}.",
             f"Dates are cut in {out['timezone_for_date_cutoffs']}.",
             f"Alert rule ({out['kind']}): {out['threshold_rule']}",
             f"Set in {out['configured_in']}."]
    if out.get("note"):
        lines.append(f"{out['note']} Production host: {out['quiz_production_host']}.")
    return "\n".join(lines)


def answer_offline(question: str, toolbox: Toolbox) -> str:
    name, tool_input = route(question)
    toolbox.call(name, tool_input)
    return f"[offline, no model: output of {name}]\n{render_tool_output(name, toolbox.calls[-1]['output'])}"


# ---------------------------------------------------------------- live: model + guardrail

def answer_live(question: str, toolbox: Toolbox, history: list, system: str, questions: list[str], client=None) -> str:
    """One question, one checked answer. `history` carries the conversation between turns."""
    questions.append(question)
    history.append({"role": "user", "content": question})
    answer = llm.run_turn(history, toolbox, system, client=client)
    sources = [[c["output"] for c in toolbox.calls], system, *questions]
    loose = unverified_numbers(answer, *sources)
    if loose:
        history.append({"role": "user", "content": (
            f"Your answer cited figures that no tool returned: {', '.join(loose)}. Answer again using only "
            "figures that appear verbatim in a tool output or the configuration. Do not calculate.")})
        answer = llm.run_turn(history, toolbox, system, client=client)
        loose = unverified_numbers(answer, *sources)
    if loose:
        answer += (f"\n\n[guardrail] These figures could not be traced to a tool output and should not be "
                   f"relied on: {', '.join(loose)}")
    return answer


def main() -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question", nargs="?", help="the question, in quotes")
    parser.add_argument("--interactive", action="store_true", help="multi-turn session; empty line or 'exit' ends it")
    parser.add_argument("--dry-run", action="store_true", help="use the synthetic sample in data/sample")
    parser.add_argument("--offline", action="store_true", help="do not call the model")
    parser.add_argument("--start", type=date.fromisoformat, default=settings["default_window"]["start"])
    parser.add_argument("--end", type=date.fromisoformat, default=settings["default_window"]["end"])
    args = parser.parse_args()
    if not args.question and not args.interactive:
        parser.error('give a question in quotes, or use --interactive')

    toolbox = Toolbox(prepare(args.dry_run), args.start, args.end, settings)
    live = not args.offline and llm.credentials_present()
    if not live and not args.offline:
        print("no API credentials set: answering offline from the tools alone "
              "(run `ant auth login` or set ANTHROPIC_API_KEY for model answers)", file=sys.stderr)
    if live and not args.dry_run:
        print("live mode: tool outputs (aggregates, order names, customer keys; no emails) "
              "are sent to the Anthropic API", file=sys.stderr)
    system = llm.system_prompt(toolbox) if live else ""
    history, questions = [], []

    def answer(question: str) -> str:
        if not live:
            return answer_offline(question, toolbox)
        try:
            return answer_live(question, toolbox, history, system, questions)
        except Exception as exc:  # a failed model call still gets the user an answer
            print(f"model call failed ({type(exc).__name__}: {exc}); answering offline", file=sys.stderr)
            return answer_offline(question, toolbox)

    if args.question:
        print(answer(args.question))
    while args.interactive:
        try:
            question = input("\nask> ").strip()
        except EOFError:
            break
        if question.lower() in ("", "exit", "quit"):
            break
        print(answer(question))


if __name__ == "__main__":
    main()
