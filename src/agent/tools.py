"""The four read-only tools the analyst agent may call. Nothing else reaches the warehouse.

There is no text-to-SQL here. Each tool runs fixed, parameterised queries that the
reconciliation already uses, on a connection the caller opened read-only, and returns
plain JSON. Three rules hold for every tool:

  1. Numbers come out finished. Shares, remainders and thresholds are computed here, so
     the model never has to add, subtract or divide.
  2. Records are named by order name, customer key or PostHog person id. No tool returns
     an email address.
  3. Bad input comes back as {"error": ...}, never as an exception or a guess.
"""
import json
from datetime import date

from src.config import load_settings
from src.reconcile.diagnostics import check_defs
from src.reconcile.metrics import DEFINITIONS, METRIC_ORDER, queries
from src.reconcile.reconcile import as_number, compute_metrics, explain, unexplained
from src.report.weekly import LABELS

MAX_LIMIT = 20

THRESHOLD_RULES = {
    "count": "Any difference from the source of truth is a warning; above {critical_pct}% it is critical.",
    "money": "A difference above {warn_pct}% is a warning; above {critical_pct}% it is critical.",
    "rate": "Any difference from the source of truth is a warning; above {critical_pct}% it is critical.",
}

_METRIC = {"type": "string", "enum": METRIC_ORDER, "description": "The metric to look at."}
_START = {"type": "string", "description": "First day, YYYY-MM-DD, shop local time. Omit to use the current window."}
_END = {"type": "string", "description": "Last day inclusive, YYYY-MM-DD. Omit to use the current window."}

TOOL_SCHEMAS = [
    {
        "name": "get_reconciliation_overview",
        "description": ("The metric comparison table for a date window: each metric's value in every system, "
                        "which system is the source of truth, the variance and variance % against it, and "
                        "the severity (ok, warn, critical). Call this first for any question about how the "
                        "numbers look or whether systems agree."),
        "input_schema": {"type": "object", "properties": {"start_date": _START, "end_date": _END},
                         "additionalProperties": False},
    },
    {
        "name": "check_known_cause_breakdown",
        "description": ("Why one metric disagrees between systems: the variance split by known cause, with the "
                        "record count, the exact effect and its share of the variance for each cause, plus how "
                        "much is explained and how much is left unexplained. Call this for any 'why' question."),
        "input_schema": {"type": "object",
                         "properties": {"metric": _METRIC, "start_date": _START, "end_date": _END},
                         "required": ["metric"], "additionalProperties": False},
    },
    {
        "name": "get_top_variance_orders",
        "description": ("The specific records behind a metric's variance: order names (e.g. #5012), customer "
                        "keys or PostHog person ids, grouped by cause, largest effect first. Call this when "
                        "someone asks which orders or leads caused a discrepancy."),
        "input_schema": {"type": "object",
                         "properties": {"metric": _METRIC,
                                        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT,
                                                  "description": "Records per cause. Default 5."},
                                        "start_date": _START, "end_date": _END},
                         "required": ["metric"], "additionalProperties": False},
    },
    {
        "name": "explain_metric_definition",
        "description": ("What a metric means in this system: its definition, which system is the source of "
                        "truth, which other systems are compared against it, the time zone used for date "
                        "cutoffs, and the variance thresholds that trigger a warning or critical alert."),
        "input_schema": {"type": "object", "properties": {"metric": _METRIC},
                         "required": ["metric"], "additionalProperties": False},
    },
]


class Toolbox:
    """The tools bound to one read-only connection and one default date window."""

    def __init__(self, con, start: date, end: date, settings: dict | None = None):
        self.con = con
        self.start = start
        self.end = end
        self.settings = settings or load_settings()
        self.calls: list[dict] = []   # every call and its output, for the number guardrail

    # ------------------------------------------------------------------ input checks

    def _window(self, start_date, end_date) -> tuple[date, date]:
        start = date.fromisoformat(start_date) if start_date else self.start
        end = date.fromisoformat(end_date) if end_date else self.end
        if start > end:
            raise ValueError(f"start_date {start} is after end_date {end}")
        return start, end

    @staticmethod
    def _metric(metric) -> str:
        if metric not in METRIC_ORDER:
            raise ValueError(f"unknown metric {metric!r}; choose one of {', '.join(METRIC_ORDER)}")
        return metric

    def _exceptions(self, metric: str, start: date, end: date):
        rows = [r for r in compute_metrics(self.con, start, end, self.settings) if r.metric == metric]
        return rows, explain(self.con, rows, start, end, self.settings)

    # ------------------------------------------------------------------ the four tools

    def get_reconciliation_overview(self, start_date: str | None = None, end_date: str | None = None) -> dict:
        start, end = self._window(start_date, end_date)
        rows = compute_metrics(self.con, start, end, self.settings)
        return {
            "window": {"start": start.isoformat(), "end": end.isoformat(), "timezone": self.settings["timezone"]},
            "rows": [{
                "metric": r.metric,
                "label": LABELS[r.metric],
                "kind": self.settings["metric_kind"][r.metric],
                "source": r.source,
                "is_source_of_truth": r.is_source_of_truth,
                "source_of_truth": self.settings["source_of_truth"][r.metric],
                "value": r.value,
                "source_of_truth_value": r.truth_value,
                "variance": r.variance,
                "variance_pct": r.variance_pct,
                "severity": r.severity,
            } for r in rows],
        }

    def check_known_cause_breakdown(self, metric: str, start_date: str | None = None,
                                    end_date: str | None = None) -> dict:
        metric = self._metric(metric)
        start, end = self._window(start_date, end_date)
        rows, exceptions = self._exceptions(metric, start, end)
        out = {
            "metric": metric,
            "label": LABELS[metric],
            "window": {"start": start.isoformat(), "end": end.isoformat()},
            "source_of_truth": self.settings["source_of_truth"][metric],
            "comparisons": [],
        }
        if not exceptions:
            out["note"] = "Every compared system is within threshold for this metric in this window."
        for e in exceptions:
            left = unexplained(e)
            out["comparisons"].append({
                "source": e.source,
                "severity": e.severity,
                "variance": e.variance,
                "variance_pct": e.variance_pct,
                "causes": [{
                    "cause": c.label,
                    "records": c.records,
                    "effect": c.effect,
                    "share_of_variance_pct": (round(c.effect / e.variance * 100, 1)
                                              if c.effect is not None and e.variance else None),
                } for c in e.causes],
                "explained": e.explained,
                "unexplained": left,
                "fully_explained": bool(e.causes) and left == 0,
                "effects_can_be_summed": e.explained is not None,
            })
        return out

    def get_top_variance_orders(self, metric: str, limit: int = 5, start_date: str | None = None,
                                end_date: str | None = None) -> dict:
        metric = self._metric(metric)
        start, end = self._window(start_date, end_date)
        limit = max(1, min(int(limit), MAX_LIMIT))
        params = {"start": start, "end": end}
        causes = []
        for check in check_defs(self.settings["timezone"])[metric]:
            total_records = self.con.execute(check.totals_sql(), params).fetchall()[0][0]
            if not total_records:
                continue
            records = self.con.execute(check.rows_sql(limit), params).fetchall()
            causes.append({
                "cause": check.label,
                "record_kind": check.record_kind,
                "total_records": total_records,
                "records_shown": len(records),
                "records": [{"id": rid, "effect": as_number(effect)} for rid, effect in records],
            })
        out = {
            "metric": metric,
            "label": LABELS[metric],
            "window": {"start": start.isoformat(), "end": end.isoformat()},
            "compared": f"other system minus {self.settings['source_of_truth'][metric]} (source of truth)",
            "causes": causes,
        }
        if not causes:
            out["note"] = "No record shows a known cause of variance for this metric in this window."
        return out

    def explain_metric_definition(self, metric: str) -> dict:
        metric = self._metric(metric)
        s = self.settings
        kind = s["metric_kind"][metric]
        truth = s["source_of_truth"][metric]
        out = {
            "metric": metric,
            "label": LABELS[metric],
            "definition": DEFINITIONS[metric],
            "source_of_truth": truth,
            "also_measured_in": sorted(src for (m, src) in queries(s["timezone"]) if m == metric and src != truth),
            "timezone_for_date_cutoffs": s["timezone"],
            "kind": kind,
            "thresholds": s["thresholds"][kind],
            "threshold_rule": THRESHOLD_RULES[kind].format(**s["thresholds"][kind]),
            "configured_in": "config/settings.yml",
        }
        if metric.startswith(("quiz_", "capture_")):
            out["quiz_production_host"] = s["quiz"]["host"]
            out["note"] = "Only traffic from the production host counts; preview domains are filtered out."
        return out

    # ------------------------------------------------------------------ dispatch

    def call(self, name: str, tool_input: dict | None) -> tuple[str, bool]:
        """Run one tool by name. Returns (JSON text, is_error)."""
        names = {t["name"] for t in TOOL_SCHEMAS}
        try:
            if name not in names:
                raise ValueError(f"unknown tool {name!r}")
            result = getattr(self, name)(**(tool_input or {}))
            is_error = False
        except (ValueError, TypeError) as exc:
            result, is_error = {"error": str(exc)}, True
        text = json.dumps(result, default=str)
        self.calls.append({"tool": name, "input": tool_input or {}, "output": result})
        return text, is_error
