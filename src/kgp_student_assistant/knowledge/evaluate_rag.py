"""Offline retrieval evaluation: python -m kgp_student_assistant.knowledge.evaluate_rag."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from kgp_student_assistant.knowledge.email_index import SupabaseEmailIndex
from kgp_student_assistant.knowledge.index import SupabaseWebsiteIndex


def recall_at_k(expected: list[str], retrieved: list[str], k: int) -> float:
    """Return the fraction of expected source ids found in the first k results."""
    if k < 1:
        raise ValueError("k must be at least one")
    expected_set = set(expected)
    if not expected_set:
        raise ValueError("Each evaluation question needs at least one expected source")
    return len(expected_set.intersection(retrieved[:k])) / len(expected_set)


def _website_source(source: str) -> str:
    parts = urlsplit(source)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def _evaluate_group(
    questions: list[dict],
    *,
    k: int,
    corpus: str,
    search,
) -> dict:
    cases = []
    recalls = []
    for item in questions:
        query = str(item.get("query", "")).strip()
        expected = [str(source) for source in item.get("expected_sources", [])]
        if not query or not expected:
            raise ValueError(f"Every {corpus} question needs query and expected_sources")
        result = search(query)
        if corpus == "website":
            retrieved = [_website_source(row["url"]) for row in result.get("results", [])]
            expected = [_website_source(source) for source in expected]
        else:
            retrieved = [str(row["message_id"]) for row in result.get("results", [])]
        score = recall_at_k(expected, retrieved, k)
        recalls.append(score)
        # Keep the report source-only; never include private email text or vectors.
        cases.append({
            "expected_sources": expected,
            "retrieved_sources": retrieved[:k],
            "recall_at_k": score,
            "search_status": result.get("status"),
        })
    return {
        "question_count": len(cases),
        "recall_at_k": sum(recalls) / len(recalls) if recalls else None,
        "cases": cases,
    }


def evaluate(questions: dict, *, k: int, email_user_id: str | None) -> dict:
    """Run website and optional private-email retrieval evaluations."""
    report: dict = {"k": k}
    with httpx.Client(timeout=30) as client:
        website_index = SupabaseWebsiteIndex(client)
        report["website"] = _evaluate_group(
            questions.get("website", []),
            k=k,
            corpus="website",
            search=lambda query: website_index.search(query, k),
        )
        email_questions = questions.get("email", [])
        if email_questions:
            if not email_user_id:
                raise ValueError("Set RAG_EVAL_USER_ID to evaluate private email retrieval")
            email_index = SupabaseEmailIndex(client)
            report["email"] = _evaluate_group(
                email_questions,
                k=k,
                corpus="email",
                search=lambda query: email_index.search(email_user_id, query, k),
            )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure website and email retrieval recall@k.")
    parser.add_argument(
        "--questions",
        type=Path,
        default=Path("data/evaluation/rag_questions.json"),
        help="JSON file with website/email questions and expected source URLs or message ids.",
    )
    parser.add_argument("--k", type=int, default=8, help="Number of retrieved sources to score.")
    args = parser.parse_args()
    if args.k < 1 or args.k > 10:
        parser.error("--k must be between 1 and 10")
    try:
        questions = json.loads(args.questions.read_text(encoding="utf-8"))
        report = evaluate(
            questions,
            k=args.k,
            email_user_id=os.getenv("RAG_EVAL_USER_ID"),
        )
    except (OSError, json.JSONDecodeError, ValueError, RuntimeError, httpx.HTTPError) as exc:
        parser.exit(1, f"RAG evaluation failed: {exc}\n")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
