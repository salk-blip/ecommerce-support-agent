"""Retrieval scores are candidate signals; reranking still decides answerability."""
import math

MIN_LEXICAL_SCORE = 0.05


def lexical_evidence(candidate):
    score = candidate.get("hybrid_score")
    return type(score) in (int, float) and math.isfinite(score) and score >= MIN_LEXICAL_SCORE
