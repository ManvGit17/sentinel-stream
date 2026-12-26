"""The exchange: model calls as Messages-API-shaped records, answered outside this process.

The eval records the requests it cannot answer from the cache. A Claude Code subagent reads a
batch file, answers each request as the API would, and submits the answers. A later run finds
them by the hash of the request body, so one prompt is answered once.

  python -m eval.rag.judge_exchange status
  python -m eval.rag.judge_exchange batches [--size 25]
  python -m eval.rag.judge_exchange submit <answers.jsonl>

This module does not import ragas.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from sentinel_common.llm_exchange import (
    RESPONSE_KEYS,
    jsonl_line,
    read_jsonl,
    response_text,
    validate_answer,
    write_jsonl,
)
from sentinel_common.llm_exchange import request_id as canonical_id

HERE = Path(__file__).resolve().parent
RESPONSES = HERE / "judge" / "responses.jsonl"
PENDING = HERE / "judge" / "pending"
BATCH_SIZE = 25
__all__ = ["ExchangeStore", "canonical_id", "make_request", "response_text"]


def make_request(
    body: dict[str, Any], *, role: str, purpose: str, question_id: str, config: str
) -> dict[str, Any]:
    return {
        "id": canonical_id(body),
        "role": role,
        "purpose": purpose,
        "question_id": question_id,
        "config": config,
        "body": body,
    }


class ExchangeStore:
    def __init__(self, responses_path: Path = RESPONSES, pending_dir: Path = PENDING) -> None:
        self.responses_path = responses_path
        self.pending_dir = pending_dir
        self.requests_path = pending_dir / "requests.jsonl"
        self._responses = {r["id"]: r for r in read_jsonl(responses_path)}
        self._requests = {r["id"]: r for r in read_jsonl(self.requests_path)}
        self.used: set[str] = set()  # ids of responses this run has read

    def get(self, body: Mapping[str, Any]) -> dict[str, Any] | None:
        key = canonical_id(body)
        response = self._responses.get(key)
        if response is not None:
            self.used.add(key)
        return response

    def response(self, key: str) -> dict[str, Any]:
        return self._responses[key]

    def pending(self) -> list[dict[str, Any]]:
        return [r for key, r in self._requests.items() if key not in self._responses]

    def record_pending(self, request: dict[str, Any]) -> None:
        if request["id"] in self._requests or request["id"] in self._responses:
            return
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        with self.requests_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(jsonl_line(request))
        self._requests[request["id"]] = request

    def write_batches(self, size: int = BATCH_SIZE) -> list[Path]:
        """Replace the batch files with the pending requests, one role per batch."""
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        for old in self.pending_dir.glob("batch_*.jsonl"):
            old.unlink()
        by_role: dict[str, list[dict[str, Any]]] = {}
        for request in self.pending():
            by_role.setdefault(request["role"], []).append(request)
        paths: list[Path] = []
        for role in sorted(by_role):
            requests = by_role[role]
            for start in range(0, len(requests), size):
                path = self.pending_dir / f"batch_{len(paths) + 1:04d}_{role}.jsonl"
                write_jsonl(path, requests[start : start + size])
                paths.append(path)
        return paths

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        """Several subagents may submit at once."""
        self.responses_path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.responses_path.with_suffix(".lock")
        deadline = time.monotonic() + 60
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
                break
            except (FileExistsError, PermissionError):
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{lock} is held; delete it if no submit runs") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            lock.unlink()

    def _check(self, answer: Mapping[str, Any]) -> str | None:
        """Why an answer is not acceptable, or None."""
        if missing := [k for k in RESPONSE_KEYS if not answer.get(k)]:
            return f"missing {', '.join(missing)}"
        request = self._requests.get(answer["id"])
        if request is None or answer["id"] in self._responses:
            return "no pending request with this id"
        errors = validate_answer(request, answer)
        return errors[0] if errors else None

    def submit(self, answers_path: Path) -> tuple[list[str], list[tuple[str, str]]]:
        """Store the valid answers. Returns (accepted ids, [(id or line, reason)])."""
        accepted: list[str] = []
        rejected: list[tuple[str, str]] = []
        with self._lock():
            self._responses = {r["id"]: r for r in read_jsonl(self.responses_path)}
            self._requests = {r["id"]: r for r in read_jsonl(self.requests_path)}
            lines = answers_path.read_text(encoding="utf-8-sig").splitlines()
            with self.responses_path.open("a", encoding="utf-8", newline="\n") as handle:
                for number, line in enumerate(lines, 1):
                    if not line.strip():
                        continue
                    try:
                        answer = json.loads(line)
                        reason = self._check(answer)
                    except (json.JSONDecodeError, AttributeError) as error:
                        rejected.append((f"line {number}", f"not a JSON record: {error}"))
                        continue
                    if reason:
                        rejected.append((str(answer.get("id", f"line {number}")), reason))
                        continue
                    record = {k: answer[k] for k in RESPONSE_KEYS}
                    handle.write(jsonl_line(record))
                    self._responses[record["id"]] = record
                    accepted.append(record["id"])
        return accepted, rejected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The judge request/response exchange.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    batches = commands.add_parser("batches")
    batches.add_argument("--size", type=int, default=BATCH_SIZE)
    submit = commands.add_parser("submit")
    submit.add_argument("answers", type=Path)
    args = parser.parse_args(argv)
    store = ExchangeStore()
    if args.command == "status":
        pending = store.pending()
        roles = {
            role: sum(r["role"] == role for r in pending) for role in {r["role"] for r in pending}
        }
        print(f"{len(read_jsonl(store.responses_path))} answered, {len(pending)} pending {roles}")
    elif args.command == "batches":
        for path in store.write_batches(args.size):
            print(path)
    else:
        accepted, rejected = store.submit(args.answers)
        print(f"accepted {len(accepted)}, rejected {len(rejected)}")
        for key, reason in rejected:
            print(f"  {key}: {reason}")
        return 1 if rejected else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
