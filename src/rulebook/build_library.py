"""Build data/library.db from the PDFs in library/ (command line).

    uv run python -m rulebook.build_library            # parse new and changed documents (free)
    uv run python -m rulebook.build_library --rebuild  # parse every document again (free)
    uv run python -m rulebook.build_library --embed    # then embed passages without embedding (paid)
    uv run python -m rulebook.build_library --embed --yes   # … without asking

Parsing needs no model and costs nothing. Embedding is optional (search is keyword-only
without it); it prints the estimated cost and asks before spending, and every request is
written to the ledger (account "library").
"""

import argparse
import sys
import time

from rulebook import costs, ingest, library


def main() -> None:
    parser = argparse.ArgumentParser(prog="rulebook.build_library", description=__doc__.split("\n\n")[0])
    parser.add_argument("--rebuild", action="store_true", help="parse every document again")
    parser.add_argument("--embed", action="store_true", help="embed passages without an embedding (paid)")
    parser.add_argument("--yes", action="store_true", help="do not ask before embedding")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles: "≈", accents
    started = time.perf_counter()

    def progress(done: int, total: int, text: str) -> None:
        if text:
            print(f"[{done + 1}/{total}] {text}", flush=True)

    result = ingest.sync(rebuild=args.rebuild, progress=progress)
    print(f"Parsed {result['parsed']}, unchanged {result['unchanged']}, removed {result['removed']}"
          f" in {time.perf_counter() - started:.1f} s.")
    if result["parsed"] or result["removed"]:
        ingest.compact()
    for d in library.documents():
        print(f"  {d['id']}: {d['pages']} pages, {d['structure']}, {d['nodes']} nodes, {d['passages']} passages"
              f" ({d['commentary_passages']} commentary)")
    totals = library.summary()
    print(f"Library: {totals['documents']} documents, {totals['pages']} pages, {totals['passages']} passages,"
          f" {totals['embedded_passages']} with embeddings.")

    estimate = ingest.embedding_estimate()
    print(f"Without embedding: {estimate['passages']} passages, ≈ {estimate['tokens']:,} tokens,"
          f" ≈ {costs.format_usd(estimate['cost'])} with {estimate['model']}.")
    if not args.embed or not estimate["passages"]:
        return
    if not args.yes and input("Embed them now? [y/N] ").strip().lower() not in ("y", "yes", "s", "si", "sí"):
        print("Not embedded.")
        return
    result = ingest.embed_missing(progress=lambda done, total, _: print(f"  {done}/{total}", flush=True))
    print(f"Embedded {result['embedded']} passages for {costs.format_usd(result['cost'])}.")
    ingest.compact()


if __name__ == "__main__":
    main()
