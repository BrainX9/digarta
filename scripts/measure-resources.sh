#!/usr/bin/env bash
# Measures RAM and CPU of a running DIGARTA stack, idle and during OCR (NFR-03, #38).
#
# Usage: scripts/measure-resources.sh [docker compose options…]
#   e.g. scripts/measure-resources.sh -p digarta     (in the folder with compose.yaml and .env)
#
# Idle: samples every 2 s for IDLE_SECONDS (default 60). OCR: runs `digarta ocr-selftest` inside
# the running worker (the real OCR path with the sandbox) OCR_ROUNDS times in a row (default 5)
# and samples every 0.5 s meanwhile.
# Prints a Markdown report without host names or paths.
set -euo pipefail

IDLE_SECONDS="${IDLE_SECONDS:-60}"
OCR_ROUNDS="${OCR_ROUNDS:-5}"
SAMPLES="$(mktemp -d)"
trap 'rm -rf "$SAMPLES"' EXIT

compose() { docker compose "$@"; }
COMPOSE_ARGS=("$@")

# One line per container: service name, memory in MiB, CPU in %.
sample() {
  local ids
  ids="$(compose "${COMPOSE_ARGS[@]}" ps --quiet db app worker)"
  # shellcheck disable=SC2086
  docker stats --no-stream --format '{{.Name}} {{.MemUsage}} {{.CPUPerc}}' $ids |
    awk '{
      name = $1
      if (name ~ /db(-[0-9]+)?$/) svc = "db"; else if (name ~ /app(-[0-9]+)?$/) svc = "app"; else svc = "worker"
      mem = $2; unit = mem; gsub(/[0-9.]/, "", unit); gsub(/[A-Za-z]/, "", mem)
      if (unit == "GiB") mem *= 1024; else if (unit == "KiB") mem /= 1024; else if (unit == "B") mem /= 1048576
      cpu = $NF; sub(/%/, "", cpu)
      printf "%s %.1f %.1f\n", svc, mem, cpu
    }'
}

report() {
  # Per container: average and peak RAM, average and peak CPU; total = peak of the per-sample sums.
  awk -v title="$1" -v limit="$2" '
    { n[$1]++; m[$1] += $2; if ($2 > mx[$1]) mx[$1] = $2; c[$1] += $3; if ($3 > cx[$1]) cx[$1] = $3
      if ($4 != "") { sum[$4] += $2 } }
    END {
      printf "### %s\n\n| Container | RAM avg | RAM peak | CPU avg | CPU peak |\n|---|---|---|---|---|\n", title
      split("db app worker", order, " ")
      for (i = 1; i <= 3; i++) { s = order[i]; if (n[s])
        printf "| `%s` | %.0f MiB | %.0f MiB | %.1f %% | %.1f %% |\n", s, m[s]/n[s], mx[s], c[s]/n[s], cx[s] }
      peak = 0; for (k in sum) if (sum[k] > peak) peak = sum[k]
      printf "| **Total** | | **%.0f MiB** (peak of sums) | | |\n\n", peak
      printf "NFR-03 target: <= %d MB -> %s\n\n", limit, (peak * 1.048576 <= limit ? "met" : "**exceeded**")
    }' "$3"
}

collect() {  # $1 = file, $2 = round number
  sample | awk -v r="$2" '{print $0, r}' >> "$1"
}

echo "## DIGARTA resource measurement"
echo
echo "- Date: $(date -u +%Y-%m-%d), architecture: $(uname -m), CPUs: $(nproc), image: $(
  docker inspect --format '{{.Config.Image}}' "$(compose "${COMPOSE_ARGS[@]}" ps --quiet app)" | sed 's/@.*//')"
echo "- Idle: ${IDLE_SECONDS} s, a sample every 2 s. OCR: \`digarta ocr-selftest\` ${OCR_ROUNDS} times in the worker, a sample every 0.5 s."
echo

round=0
end=$((SECONDS + IDLE_SECONDS))
while ((SECONDS < end)); do
  round=$((round + 1)); collect "$SAMPLES/idle" "$round"; sleep 2
done

(
  for _ in $(seq "$OCR_ROUNDS"); do
    compose "${COMPOSE_ARGS[@]}" exec -T worker digarta ocr-selftest || exit 1
  done
) > "$SAMPLES/selftest.log" 2>&1 &
ocr=$!
start=$SECONDS
round=0
while kill -0 "$ocr" 2> /dev/null; do
  round=$((round + 1)); collect "$SAMPLES/ocr" "$round"; sleep 0.5
done
wait "$ocr" || { echo "OCR self-test failed:"; cat "$SAMPLES/selftest.log"; exit 1; }
duration=$((SECONDS - start))

report "Idle" 500 "$SAMPLES/idle"
report "During OCR (${OCR_ROUNDS} self-tests in ${duration} s, all passed)" 1536 "$SAMPLES/ocr"
echo "Note: docker stats samples; short peaks between samples are not seen."
