"""Tests for evaluation metrics and source-only reporting."""

from pathlib import Path

import pytest

from kgp_student_assistant.knowledge.evaluate_rag import _evaluate_group, recall_at_k


def test_recall_at_k_counts_expected_sources_in_top_k():
    assert recall_at_k(["a", "b"], ["x", "b", "a"], 2) == 0.5
    assert recall_at_k(["a"], ["a", "b"], 1) == 1.0
    with pytest.raises(ValueError):
        recall_at_k([], ["a"], 2)


def test_reciprocal_rank_fusion_prefers_agreement_between_retrievers():
    # The SQL function uses 1 / (60 + rank) for each source list.
    agreed_candidate = 1 / (60 + 3) + 1 / (60 + 2)
    vector_only_candidate = 1 / (60 + 1)
    assert agreed_candidate > vector_only_candidate

    sql = Path(
        "src/kgp_student_assistant/supabase/migrations/20261217120000_email_hybrid_search.sql"
    ).read_text(encoding="utf-8")
    assert "sum(1.0 / (60 + hits.position))" in sql


def test_evaluation_report_keeps_only_source_metadata():
    report = _evaluate_group(
        [{"query": "private question", "expected_sources": ["message-1"]}],
        k=3,
        corpus="email",
        search=lambda _query: {
            "status": "ok",
            "results": [{"message_id": "message-1", "text": "private email body"}],
        },
    )
    assert report["cases"][0]["recall_at_k"] == 1.0
    assert "private email body" not in str(report)

