"""The analyst layer may read and may write words. These tests pin down everything else."""
import copy
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic")

import duckdb  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from src.agent import chat, narrator  # noqa: E402
from src.agent.schemas import (BriefNarrative, GuardrailError, WeeklyExecutiveBrief, assemble_brief,  # noqa: E402
                               check_brief, unverified_numbers)
from src.agent.tools import TOOL_SCHEMAS, Toolbox  # noqa: E402
from src.config import load_settings  # noqa: E402
from src.db import connect  # noqa: E402
from src.ingest.run import ingest_all  # noqa: E402
from src.model.build import build  # noqa: E402
from src.reconcile.metrics import METRIC_ORDER  # noqa: E402
from src.reconcile.reconcile import compute_metrics, explain  # noqa: E402

from .conftest import WINDOW  # noqa: E402

SETTINGS = load_settings()
AS_OF = SETTINGS["sample_as_of"]


@pytest.fixture
def ro_con(sample_dir, tmp_path):
    """The sample warehouse as the agent gets it: built, closed, reopened read-only."""
    path = tmp_path / "warehouse" / "sample.duckdb"
    con = connect(path)
    ingest_all(con, sample_dir)
    build(con)
    con.close()
    con = connect(path, read_only=True)
    yield con
    con.close()


@pytest.fixture
def toolbox(ro_con):
    return Toolbox(ro_con, *WINDOW, SETTINGS)


@pytest.fixture
def payload(ro_con):
    return narrator.build_payload(ro_con, AS_OF, SETTINGS, dry_run=True)


def model_json(payload, **overrides) -> str:
    """What a well-behaved model returns for this payload."""
    findings = [{"metric": e["metric"],
                 "root_cause_summary": f"{e['source']} disagrees with {e['source_of_truth']} by {e['variance']}.",
                 "recommended_action": "Review the listed orders.",
                 "owner": "Finance"} for e in payload["exceptions"]]
    return json.dumps({"headline": "Revenue is in line and every variance is explained.", "findings": findings} | overrides)


# ---------------------------------------------------------------- schema

def test_mocked_model_json_parses_into_the_brief_schema(payload):
    brief = assemble_brief(BriefNarrative.model_validate_json(model_json(payload)), payload)
    assert isinstance(brief, WeeklyExecutiveBrief)
    assert [f.metric for f in brief.key_findings] == [e["metric"] for e in payload["exceptions"]]
    # Severity is copied from SQL, not taken from the model.
    assert [f.severity for f in brief.key_findings] == [e["severity"] for e in payload["exceptions"]]
    check_brief(brief, payload)


def test_schema_rejects_an_unknown_owner_and_extra_fields(payload):
    bad_owner = json.loads(model_json(payload))
    bad_owner["findings"][0]["owner"] = "Marketing"
    with pytest.raises(ValidationError):
        BriefNarrative.model_validate(bad_owner)
    with pytest.raises(ValidationError):  # the model may not supply its own severity or flag
        BriefNarrative.model_validate_json(model_json(payload, unexplained_variance_flag=False))


def test_a_finding_for_the_wrong_metric_is_rejected(payload):
    data = json.loads(model_json(payload))
    data["findings"][0]["metric"] = "order_count"   # not an exception this week
    with pytest.raises(GuardrailError):
        assemble_brief(BriefNarrative.model_validate(data), payload)


# ---------------------------------------------------------------- unexplained variance flag

def test_flag_cannot_be_false_when_the_payload_has_unexplained_variance(payload):
    assert payload["unexplained_variance_flag"] is False   # the sample is fully explained
    leaky = copy.deepcopy(payload)
    leaky["exceptions"][0]["unexplained"] = 12.5

    brief = assemble_brief(BriefNarrative.model_validate_json(model_json(leaky)), leaky)
    assert brief.unexplained_variance_flag is True          # set from the payload

    with pytest.raises(GuardrailError, match="unexplained_variance_flag is False"):
        check_brief(brief.model_copy(update={"unexplained_variance_flag": False}), leaky)


def test_an_exception_with_no_known_cause_counts_as_unexplained(payload):
    orphan = copy.deepcopy(payload)
    orphan["exceptions"][0].update(causes=[], explained=None, unexplained=orphan["exceptions"][0]["variance"])
    assert assemble_brief(BriefNarrative.model_validate_json(model_json(orphan)), orphan).unexplained_variance_flag is True


def test_flag_cannot_be_true_when_everything_is_explained(payload):
    brief = assemble_brief(BriefNarrative.model_validate_json(model_json(payload)), payload)
    with pytest.raises(GuardrailError, match="explains every variance"):
        check_brief(brief.model_copy(update={"unexplained_variance_flag": True}), payload)


# ---------------------------------------------------------------- number guardrail

def test_number_guardrail_accepts_tool_figures_however_they_are_formatted():
    source = {"variance": -2278.93, "variance_pct": 11.08, "records": 6, "order": "#5012", "end": "2026-11-02"}
    text = "Klaviyo is off by $2,278.93 (11.08%) across 6 orders, including #5012, up to 2026-11-02."
    assert unverified_numbers(text, source) == []


def test_number_guardrail_catches_invented_rounded_and_calculated_figures():
    source = {"variance": 2278.93, "variance_pct": 11.08, "refunds": 20561.18}
    assert unverified_numbers("Off by about 2,300.", source) == ["2,300"]
    assert unverified_numbers("Roughly 11.1% out.", source) == ["11.1"]
    assert unverified_numbers("Klaviyo shows 22,840.11.", source) == ["22,840.11"]   # 20561.18 + 2278.93


def test_a_brief_with_an_invented_figure_fails_the_check(payload):
    data = json.loads(model_json(payload))
    data["findings"][0]["root_cause_summary"] = "Klaviyo double counted 9,999.99 of refunds."
    brief = assemble_brief(BriefNarrative.model_validate(data), payload)
    with pytest.raises(GuardrailError, match="9,999.99"):
        check_brief(brief, payload)


# ---------------------------------------------------------------- tools: read-only and deterministic

def test_the_agent_connection_rejects_every_write(ro_con, toolbox):
    for sql in ("INSERT INTO raw_shopify SELECT * FROM raw_shopify", "DELETE FROM fct_order",
                "UPDATE fct_order SET gross_amount = 0", "DROP TABLE fct_order", "CREATE TABLE x (a INT)"):
        with pytest.raises(duckdb.Error):
            ro_con.execute(sql)
    # And every tool still works on it.
    for schema in TOOL_SCHEMAS:
        args = {"metric": "refunds"} if "metric" in schema["input_schema"]["properties"] else {}
        text, is_error = toolbox.call(schema["name"], args)
        assert not is_error, text


def test_overview_matches_the_deterministic_reconciliation(ro_con, toolbox):
    rows = compute_metrics(ro_con, *WINDOW, SETTINGS)
    out = toolbox.get_reconciliation_overview()["rows"]
    assert [(r["metric"], r["source"], r["value"], r["variance"], r["variance_pct"], r["severity"]) for r in out] == \
           [(r.metric, r.source, r.value, r.variance, r.variance_pct, r.severity) for r in rows]


def test_cause_breakdown_matches_the_deterministic_attribution(ro_con, toolbox):
    rows = compute_metrics(ro_con, *WINDOW, SETTINGS)
    for e in explain(ro_con, rows, *WINDOW, SETTINGS):
        comparison = toolbox.check_known_cause_breakdown(e.metric)["comparisons"][0]
        assert comparison["variance"] == e.variance
        assert [(c["cause"], c["records"], c["effect"]) for c in comparison["causes"]] == \
               [(c.label, c.records, c.effect) for c in e.causes]
        assert comparison["explained"] == e.explained


def test_top_variance_records_add_up_to_each_cause(toolbox):
    for metric in METRIC_ORDER:
        totals = {c["cause"]: c for comp in toolbox.check_known_cause_breakdown(metric)["comparisons"]
                  for c in comp["causes"]}
        for cause in toolbox.get_top_variance_orders(metric, limit=20)["causes"]:
            assert cause["records_shown"] == cause["total_records"]
            if cause["cause"] in totals:
                assert cause["total_records"] == totals[cause["cause"]]["records"]
                if totals[cause["cause"]]["effect"] is not None:
                    assert round(sum(r["effect"] for r in cause["records"]), 2) == totals[cause["cause"]]["effect"]


def test_refund_drill_down_names_the_planted_orders(toolbox):
    ids = {r["id"] for c in toolbox.get_top_variance_orders("refunds")["causes"] for r in c["records"]}
    assert {"#5047", "#4990"} <= ids   # cancelled-and-refunded; cancelled in the window, placed before it


def test_metric_definition_comes_from_settings(toolbox):
    out = toolbox.explain_metric_definition("quiz_email_captures")
    assert out["source_of_truth"] == SETTINGS["source_of_truth"]["quiz_email_captures"] == "klaviyo"
    assert out["also_measured_in"] == ["posthog"]
    assert out["timezone_for_date_cutoffs"] == SETTINGS["timezone"]
    assert out["thresholds"] == SETTINGS["thresholds"]["count"]
    assert out["quiz_production_host"] == SETTINGS["quiz"]["host"]


def test_no_tool_ever_returns_an_email_address(toolbox):
    for metric in METRIC_ORDER:
        for name in ("check_known_cause_breakdown", "get_top_variance_orders", "explain_metric_definition"):
            text, _ = toolbox.call(name, {"metric": metric})
            assert "@" not in text, (name, metric)
    assert "@" not in toolbox.call("get_reconciliation_overview", {})[0]


def test_bad_tool_input_is_an_error_result_not_a_guess(toolbox):
    for name, args in (("check_known_cause_breakdown", {"metric": "profit"}),
                       ("get_top_variance_orders", {"metric": "refunds; DROP TABLE fct_order"}),
                       ("get_reconciliation_overview", {"start_date": "2026-11-02", "end_date": "2026-09-29"}),
                       ("get_reconciliation_overview", {"start_date": "last week"}),
                       ("run_sql", {"sql": "SELECT 1"})):
        text, is_error = toolbox.call(name, args)
        assert is_error and "error" in json.loads(text), (name, args)
    assert len(toolbox.get_top_variance_orders("quiz_store_taps", limit=10_000)["causes"][0]["records"]) <= 20


# ---------------------------------------------------------------- the brief, offline and live

def test_offline_brief_renders_and_passes_its_own_guardrail(ro_con):
    text, mode = narrator.produce(ro_con, AS_OF, SETTINGS, dry_run=True, offline=True)
    assert mode == "offline"
    assert "# Weekly executive brief, 2026-10-26 to 2026-11-01" in text
    assert "Unexplained variance: none." in text and "#5047" in text
    assert "@" not in text


class FakeClient:
    """Stands in for anthropic.Anthropic(): replays scripted responses, records requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = self.beta = SimpleNamespace(messages=None, create=self._create)
        self.beta.messages = self.messages

    def _create(self, **request):
        self.requests.append(request)
        return self.responses.pop(0)


def tool_call(name, **tool_input):
    return SimpleNamespace(stop_reason="tool_use", content=[
        SimpleNamespace(type="tool_use", id=f"tu_{name}", name=name, input=tool_input)])


def says(text):
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def test_live_brief_uses_the_tools_and_ships_when_every_figure_checks_out(ro_con, payload):
    client = FakeClient(tool_call("get_top_variance_orders", metric="refunds"), says(model_json(payload)))
    text, mode = narrator.produce(ro_con, AS_OF, SETTINGS, dry_run=True, client=client)
    assert mode == "live"
    assert "Revenue is in line and every variance is explained." in text
    # The tool result went back to the model, and it was asked for the narrative schema only.
    results = [m["content"][0] for m in client.requests[1]["messages"]
               if m["role"] == "user" and isinstance(m["content"], list)]
    assert results[0]["type"] == "tool_result" and "#5047" in results[0]["content"]
    schema = client.requests[0]["output_config"]["format"]["schema"]
    assert set(schema["properties"]) == {"headline", "findings"}
    assert set(schema["$defs"]["FindingNarrative"]["properties"]) == {
        "metric", "root_cause_summary", "recommended_action", "owner"}


def test_live_brief_falls_back_to_offline_when_the_model_keeps_inventing_figures(ro_con, payload):
    data = json.loads(model_json(payload))
    data["headline"] = "Net revenue fell by roughly 12,345 this week."
    invented = json.dumps(data)
    client = FakeClient(says(invented), says(invented))
    text, mode = narrator.produce(ro_con, AS_OF, SETTINGS, dry_run=True, client=client)
    assert mode == "offline" and "12,345" not in text
    assert "failed verification" in text
    told = [m["content"] for m in client.requests[1]["messages"] if m["role"] == "user" and isinstance(m["content"], str)]
    assert any("rejected by the guardrail" in t for t in told)   # the model was told why before the retry


# ---------------------------------------------------------------- ask

def test_offline_questions_route_to_the_right_tool():
    assert chat.route("Why is there an 11.08% refund variance between Klaviyo and Shopify?") == \
           ("check_known_cause_breakdown", {"metric": "refunds"})
    assert chat.route("Which specific orders caused the refund discrepancy?") == \
           ("get_top_variance_orders", {"metric": "refunds"})
    assert chat.route("Which system is the source of truth for quiz email captures?") == \
           ("explain_metric_definition", {"metric": "quiz_email_captures"})
    assert chat.route("How are we doing?") == ("get_reconciliation_overview", {})


def test_a_live_answer_with_an_untraceable_figure_is_retried_then_flagged(toolbox):
    client = FakeClient(tool_call("check_known_cause_breakdown", metric="refunds"),
                        says("Klaviyo overstates refunds by about 550."),
                        says("Klaviyo overstates refunds by about 550."))
    answer = chat.answer_live("Why are refunds off?", toolbox, [], "system", [], client=client)
    assert "[guardrail]" in answer and "550" in answer.split("[guardrail]")[1]

    client = FakeClient(tool_call("check_known_cause_breakdown", metric="refunds"),
                        says("Klaviyo is off by 541.06 (72.34%), all of it explained."))
    assert "[guardrail]" not in chat.answer_live("Why are refunds off?", toolbox, [], "system", [], client=client)
