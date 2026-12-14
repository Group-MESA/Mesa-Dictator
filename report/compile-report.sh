#!/usr/bin/env bash

set -euo pipefail

SRC="./report.typ"
OUT="."
DOCS_OUT="$OUT/report.pdf"

if ! command -v typst >/dev/null 2>&1; then
    echo "Error: typst not in PATH" >&2
    exit 1
fi

case "${1:-}" in
    --watch)
    exec typst watch "$SRC" "$DOCS_OUT"
    ;;
    --release)
    exec typst compile "$SRC" "$DOCS_OUT"
    ;;
    "")
    exec typst compile "$SRC" "$DOCS_OUT"
    ;;
    *)
    echo "Use: $0 [--watch | --release]" >&2
    exit 1
    ;;
esac