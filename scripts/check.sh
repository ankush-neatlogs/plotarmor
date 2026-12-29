#!/usr/bin/env bash
set -u -o pipefail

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

tests() {
  local shard=${1:-}
  local -a test_targets=(discover -s tests)
  if [[ -n $shard ]]; then
    local -a modules=()
    while IFS= read -r module; do
      modules+=("$module")
    done < <(uv run --locked --group dev python scripts/shard.py "$shard")
    if (( ${#modules[@]} == 0 )); then
      echo "no tests selected for shard $shard"
      return 1
    fi
    test_targets=("${modules[@]}")
  fi
  uv run --locked --group dev python -m unittest "${test_targets[@]}" 2>&1 | tee "$log"
  local status=${PIPESTATUS[0]}
  # On a laptop without Chrome the page tests may be skipped. In CI a skipped test is a missing one.
  if [[ $status == 0 && -n ${CI:-} ]] && grep -qE '^OK \(.*skipped=' "$log"; then
    echo "some tests were skipped"
    return 1
  fi
  return "$status"
}

repository_checks() {
  run_step "ruff lint" uv run --locked --group dev ruff check . || exit $?
  run_step "mypy" uv run --locked --group dev mypy src || exit $?
  run_step "secret scan" uv run --locked --group dev python scripts/secret_scan.py || exit $?
  run_step "workflow rules" uv run --locked --group dev python scripts/check_workflow.py || exit $?
  run_step "dependency audit" uv run --locked --group dev python scripts/audit_dependencies.py || exit $?
}

leftover_check() {
  run_step "leftover process and port check" uv run --locked --group dev python scripts/check_leftovers.py "$$" || exit $?
}

log=$(mktemp)
trap 'rm -f "$log"' EXIT
case ${1:-all} in
  all)
    run_step "tests" tests || exit $?
    repository_checks
    leftover_check
    ;;
  tests)
    if [[ $# != 2 ]]; then
      echo "usage: scripts/check.sh tests N/M" >&2
      exit 2
    fi
    run_step "tests" tests "$2" || exit $?
    leftover_check
    ;;
  checks)
    if [[ $# != 1 ]]; then
      echo "usage: scripts/check.sh checks" >&2
      exit 2
    fi
    repository_checks
    ;;
  *)
    echo "usage: scripts/check.sh [tests N/M|checks]" >&2
    exit 2
    ;;
esac
