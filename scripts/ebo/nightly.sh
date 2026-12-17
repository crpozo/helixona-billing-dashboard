#!/usr/bin/env bash
# Refresh from a working session: download the five eBO reports, rebuild data.js (totals only) and publish it.
# The dashboard in AWS does this by itself every night (aws/pipeline/ecw.py); this is the same thing by hand.
# Needs ECW_EBO_URL, ECW_BOT_USER and ECW_BOT_PASSWORD in the environment. The downloaded reports contain
# patient information: they are written to a temporary folder outside the repository and deleted at the end.
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT=$(mktemp -d); trap 'rm -rf "$OUT"' EXIT
TODAY=$(TZ=America/Los_Angeles date +%F)
export TZ=America/Los_Angeles

python3 aws/pipeline/ecw.py "$OUT"
for f in claims aging visits visits_daily denials payments schedule slots; do
  [ "$(wc -l < "$OUT/$f.csv")" -gt 50 ] || { echo "The $f report came back empty; nothing was published."; exit 1; }
done

cp data.js "$OUT/before.js"; cp data.js "$OUT/data.js"
python3 scripts/build_data.py "$OUT/claims.csv" --lock-from "$OUT/visits_daily.csv" --aging "$OUT/aging.csv" --visits "$OUT/visits.csv" \
  --visits-daily "$OUT/visits_daily.csv" --visits-daily-span "2021-01-01..$TODAY" \
  --denials "$OUT/denials.csv" --payments "$OUT/payments.csv" --schedule "$OUT/schedule.csv" --slots "$OUT/slots.csv" --reports-as-of "$TODAY" --out "$OUT/data.js"

# refuse to publish a build that lost data compared with what is live
python3 - "$OUT/before.js" "$OUT/data.js" <<'PY'
import json, sys
def load(p):
    s = open(p).read(); return json.loads(s[s.index('{'):s.rindex('}') + 1])
o, n = load(sys.argv[1]), load(sys.argv[2])
checks = [("claims", o["claimCount"], n["claimCount"]), ("patients", o["patientCount"], n["patientCount"]),
          ("visits", o["visits"]["total"][0], n["visits"]["total"][0]), ("balance", o["aging"]["total"][0], n["aging"]["total"][0])]
bad = [f"{k}: {a} -> {b}" for k, a, b in checks if b < a * (0.9 if k == "balance" else 0.995)]
print("; ".join(f"{k} {a} -> {b}" for k, a, b in checks))
if bad: sys.exit("The new figures dropped (" + "; ".join(bad) + "); nothing was published.")
PY

cp "$OUT/data.js" data.js
if git diff --quiet -- data.js; then echo "No change since the last run."; exit 0; fi
git add data.js
git commit -q -m "Data as of $TODAY (nightly eBO refresh)" -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_015KJbG7QL6aNcZHr2bFxA5q"
git push -q origin HEAD:main
git push -q origin "HEAD:$(git rev-parse --abbrev-ref HEAD)" || true
echo "Published data as of $TODAY."
