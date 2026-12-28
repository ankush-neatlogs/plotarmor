#!/usr/bin/env bash
set -u

run_step() {
  local label=$1
  shift
  printf '%s ... ' "$label"
  local output status
  output=$("$@" 2>&1)
  status=$?
  if (( status == 0 )); then
    printf 'ok\n'
  else
    printf 'failed\n%s\n' "$output" >&2
    return "$status"
  fi
}

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

run_step "tests" uv run --extra dev python -m unittest discover -s tests || exit $?
run_step "ruff lint" uv run --extra dev ruff check . || exit $?
run_step "ruff format" uv run --extra dev ruff format --check . || exit $?
run_step "mypy" uv run --extra dev mypy src || exit $?
run_step "secret scan" uv run --extra dev python scripts/secret_scan.py || exit $?
run_step "dependency audit" uv run --extra dev pip-audit --strict || exit $?
run_step "leftover process and port check" uv run --extra dev python scripts/check_leftovers.py "$$" || exit $?
