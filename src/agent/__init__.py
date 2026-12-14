"""The analyst layer: a weekly executive brief and plain-English Q&A over the reconciliation.

SQL stays the only source of numbers. The model calls four read-only tools (tools.py),
writes the words, and every figure it writes is checked against what the tools returned
(schemas.py) before anyone sees it.
"""
