#!/usr/bin/env bash
# Claude plan usage in a few lines, from quota-axi. No arguments.
# Prints percent USED per window, the reset time and the pace; never the account.
set -euo pipefail

command -v quota-axi >/dev/null || {
  echo "quota-axi is not installed: npm i -g quota-axi" >&2
  exit 127
}

# --max-age: reuse a reading younger than this. The vendor rate-limits, and a
# refused read falls back to the last one, marked STALE.
quota-axi --provider claude --json --full --max-age "${USAGE_MAX_AGE:-10m}" | jq -er '
  def at: sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdateiso8601 | strflocaltime("%a %b %-d, %-I:%M %p %Z");
  [.providers[]? | select(.provider == "claude")][0] // error("quota-axi returned no claude provider")
  | (.windows // []) as $w
  | if ($w | length) == 0 then error("quota-axi has no windows: \(.state | {status, stale, error} | tojson)") else . end
  | ($w[] | "\(.label): \(.percentUsed // (100 - .percentRemaining) | round)% used, resets \(.resetsAt | at)"
      + (if .pace.elapsedPercent then " (\(.pace.elapsedPercent | round)% of the window gone)" else "" end)
      + (if .pace.projectedExhaustedAt then "\n  at this pace it runs out \(.pace.projectedExhaustedAt | at)" else "" end)),
    "read \(.state.refreshedAt | at)" + (if .state.stale then ", STALE: the last read failed" else "" end)
'
