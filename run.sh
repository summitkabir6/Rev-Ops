#!/usr/bin/env bash
# One command for everything. Each step loads data (idempotently) and rebuilds the model.
#
#   ./run.sh report             weekly report from data/raw, last full week before today
#   ./run.sh report --dry-run   same, from the synthetic rows in data/sample
#   ./run.sh report --explain   also write the executive brief (model-written if API credentials
#                               are set, otherwise rendered offline; add --offline to force that)
#   ./run.sh ask "question"     plain-English Q&A over the reconciliation (--interactive, --dry-run)
#   ./run.sh quote --listing NUO80-PAIR-STAND --dest US    order engine reference slice (src/engine/)
#   ./run.sh reconcile [--start YYYY-MM-DD --end YYYY-MM-DD] [--dry-run]
#   ./run.sh test
set -euo pipefail
cd "$(dirname "$0")"

case "${1:-report}" in
  report)    shift || true; python -m src.report.weekly "$@" ;;
  reconcile) shift; python -m src.reconcile.reconcile "$@" ;;
  ask)       shift; python -m src.agent.chat "$@" ;;
  quote)     shift; python -m src.engine.quote "$@" ;;
  test)      python -m pytest -q ;;
  sample)    python data/sample/make_sample.py ;;
  *)         echo "usage: ./run.sh [report|reconcile|ask|quote|test|sample] [options]" >&2; exit 2 ;;
esac
