"""Finance — personal-finance pipeline.

Pipeline:  Akahu API → data/raw/*.json → categorise → spending analyses (CLI).

Public surface is the `finance` CLI (see `finance.cli`). The internal
modules are also importable for unit tests and ad-hoc analysis.
"""

__version__ = "0.3.0"
