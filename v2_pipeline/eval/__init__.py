"""LS v2 Phase 1 evaluation pipeline (02-eval).

Exclusive write scope: v2_pipeline/eval/.
Read-only contracts: contracts/corpus_schema.sql, contracts/sag2_decision.gbnf,
contracts/answer_group.schema.json.
"""

__all__ = ["contract", "corpus_source", "chain_planner", "local_model"]

SCHEMA_VERSION = "sag2-eval-pipeline-1"