"""Backfill missing/stale website vectors: python -m kgp_student_assistant.knowledge.embed_backfill."""

import argparse
import json

import httpx

from kgp_student_assistant.knowledge.embedding_worker import process_pending_embeddings


def main() -> None:
    parser = argparse.ArgumentParser(description="Embed existing IIT KGP website chunks.")
    parser.add_argument("--max-batches", type=int, default=1000)
    args = parser.parse_args()
    try:
        with httpx.Client(timeout=60) as client:
            result = process_pending_embeddings(client, max_batches=args.max_batches)
    except (ValueError, RuntimeError, httpx.HTTPError, OSError) as exc:
        parser.exit(1, f"Website embedding backfill failed: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
