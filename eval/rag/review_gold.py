"""Show gold entries beside the documents they name, and record the user's verification.

  make rag-gold-review ARGS="--unverified"
  make rag-gold-review ARGS="--only g001,g007"
  make rag-gold-review ARGS="--mark g001,g004-g010"
  make rag-gold-review ARGS='--note g012 "also T1021"'

It changes only `verified` and `verified_note`, never a question or a relevant id.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rag.chunking import WhitespaceTokenizer, structured_chunks
from rag.cli import load_documents
from rag.documents import Chunk, Document

from eval.rag.run_eval import GOLD, load_gold

SHOWN_CHARS = 600


def expand_ids(spec: str, known: Sequence[str]) -> list[str]:
    """'g001,g004-g006' -> ids. Unknown ids and backward ranges are errors."""
    chosen: list[str] = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        match = re.fullmatch(r"g(\d+)-g(\d+)", part)
        if match:
            first, last = int(match[1]), int(match[2])
            if last < first:
                raise ValueError(f"backward range {part}")
            wanted = [f"g{n:03d}" for n in range(first, last + 1)]
        else:
            wanted = [part]
        if unknown := [i for i in wanted if i not in known]:
            raise ValueError(f"unknown ids: {', '.join(unknown)}")
        chosen += wanted
    return chosen


def save_gold(entries: Sequence[Mapping[str, Any]], path: Path = GOLD) -> None:
    """One object per line, keys in their original order."""
    path.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries),
        encoding="utf-8",
        newline="\n",
    )


def show(entry: Mapping[str, Any], documents: Mapping[str, Document], chunks: list[Chunk]) -> None:
    mark = "verified" if entry["verified"] else "NOT verified"
    print(f"\n=== {entry['id']} [{entry['category']}] {mark}")
    print(f"Question:  {entry['question']}")
    print(f"Filter:    {entry['filter']}")
    print(f"Reference: {entry['reference_answer']}")
    print(f"Notes:     {entry['notes']}")
    if entry["verified_note"]:
        print(f"Your note: {entry['verified_note']}")
    for doc_id in entry["relevant"]:
        doc = documents.get(doc_id)
        if doc is None:
            print(f"--- {doc_id}: NOT IN THE CORPUS")
            continue
        print(f"--- {doc_id}: {doc.title}\n    {doc.url}")
        for chunk in (c for c in chunks if c.doc_id == doc_id):
            print(f"  [{chunk.chunk_id}] {chunk.text[:SHOWN_CHARS]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify the gold set.")
    parser.add_argument("--only", help="ids to show, e.g. g001,g004-g010")
    parser.add_argument("--unverified", action="store_true", help="show only unverified entries")
    parser.add_argument("--mark", help="set verified on these ids")
    parser.add_argument("--note", nargs=2, metavar=("ID", "TEXT"), help="set verified_note")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    entries = load_gold()
    known = [e["id"] for e in entries]
    try:
        marked = expand_ids(args.mark, known) if args.mark else []
        noted = expand_ids(args.note[0], known) if args.note else []
        only = expand_ids(args.only, known) if args.only else None
    except ValueError as error:
        parser.error(str(error))

    if marked or noted:
        for entry in entries:
            if entry["id"] in marked:
                entry["verified"] = True
            if entry["id"] in noted:
                entry["verified_note"] = args.note[1]
        save_gold(entries)
    else:
        documents = {d.doc_id: d for d in load_documents()}
        wanted = {d for e in entries for d in e["relevant"]}
        # Whitespace tokens only decide where an over-long section is cut for display.
        chunks, _ = structured_chunks(
            [documents[d] for d in wanted if d in documents], WhitespaceTokenizer()
        )
        for entry in entries:
            if only is not None and entry["id"] not in only:
                continue
            if args.unverified and entry["verified"]:
                continue
            show(entry, documents, chunks)
    verified = sum(e["verified"] for e in entries)
    print(f"\n{verified} of {len(entries)} entries verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
