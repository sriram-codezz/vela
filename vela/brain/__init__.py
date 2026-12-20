"""Rules, command router, and (Phase 5) LLM client."""

from .router import CommandRouter, RouteResult
from .rules import RuleMatch, TranscriptLike, match_rules

__all__ = ["CommandRouter", "RouteResult", "RuleMatch", "TranscriptLike", "match_rules"]
