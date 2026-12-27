#!/usr/bin/env bash
# Pure-Blood verification suite for memd (run from repository root).
set -euo pipefail

repo_root=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo_root"

tmp_base="/tmp"
if [[ $(uname -s) == "Darwin" && -d /private/tmp ]]; then
  tmp_base="/private/tmp"
fi
work=$(mktemp -d "$tmp_base/memd-verify.XXXXXX")
trap 'rm -rf -- "$work"' EXIT

echo "==> blood check"
blood check

echo "==> blood test --engine vm"
blood test --engine vm

echo "==> blood build memd.main"
blood build memd.main -o "$work/memd"

rev=c23ababb479aecbd4fc5ec76bec06b9ac4e40392
echo "==> fetch pinned memory v1 exchanges fixture"
curl -fsSL --retry 2 --retry-max-time 30 --connect-timeout 5 --max-time 15 \
  "https://raw.githubusercontent.com/odonckers/botd/$rev/docs/specs/fixtures/memory/v1/exchanges.json" \
  -o "$work/exchanges.json"

echo "==> replay pinned exchanges"
python3 -B tests/replay.py "$work/exchanges.json" "$work/memd"

for script in \
  paths_test.py \
  order_test.py \
  ranking_test.py \
  protocol_test.py \
  framing_test.py \
  deadline_test.py \
  access_test.py \
  ownership_test.py \
  duplicate_test.py \
  transfer_test.py \
  citation_test.py \
  pin_test.py \
  damage_test.py \
  recovery.py \
  mcp_test.py \
  backup_test.py \
  kinds_test.py \
  index_cache_test.py \
  tcp_test.py \
  memory_model_test.py \
  dream_and_mechanisms_test.py \
  standalone_priming_test.py
do
  echo "==> tests/$script"
  python3 -B "tests/$script" "$work/memd"
done

if [[ -n ${MEMLIB_CLIENT:-} ]]; then
  echo "==> replay via MEMLIB_CLIENT=$MEMLIB_CLIENT"
  python3 -B tests/replay.py "$work/exchanges.json" "$work/memd" --client "$MEMLIB_CLIENT"
fi

echo "==> all memd verification checks passed"
