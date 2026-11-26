#!/usr/bin/env bash
# Compatibilidade: o laudo agora aceita placas AMD detectadas automaticamente.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$ROOT/laudo-gpu.sh" "$@"
