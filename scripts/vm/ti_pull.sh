#!/bin/bash
# usage: ti_pull.sh year...   pulls each event of a TracingInsights season one at a time, keeps json only, no .git
OUT=$HOME/f1-raw-data/ti-data; mkdir -p $OUT; MIN_FREE_GB=25
for Y in "$@"; do
  W=$HOME/f1-raw-data/ti-work/$Y; rm -rf $W; mkdir -p $(dirname $W)
  git clone -q --depth 1 --filter=blob:none --sparse https://github.com/TracingInsights/$Y $W || { echo "clone fail $Y"; continue; }
  EVENTS=$(cd $W && git -c core.quotepath=off ls-tree --name-only HEAD | grep -vE '\.(md|json|txt|py|ipynb)$|^(LICENSE|cache.*|images|\..*)$')
  echo "$Y events: $(echo "$EVENTS" | wc -l)"
  while IFS= read -r E; do
    [ -z "$E" ] && continue
    [ -d "$OUT/$Y/$E" ] && { echo "skip $Y/$E (have)"; continue; }
    FREE=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
    [ "$FREE" -lt "$MIN_FREE_GB" ] && { echo "STOP low disk ${FREE}G"; exit 3; }
    T=$HOME/f1-raw-data/ti-work/clone-$Y; rm -rf "$T"
    git clone -q --depth 1 --filter=blob:none --sparse https://github.com/TracingInsights/$Y "$T" && (cd "$T" && git sparse-checkout set --no-cone "/$E/" "!/$E/**/radio/" "!/$E/**/*.mp3" && git checkout -q 2>&1 | tail -1)
    if [ -d "$T/$E" ]; then mkdir -p "$OUT/$Y"; mv "$T/$E" "$OUT/$Y/$E"; echo "ok $Y/$E $(du -sm "$OUT/$Y/$E" | cut -f1) MB free ${FREE}G"; else echo "FAIL $Y/$E"; fi
    rm -rf "$T"
  done <<< "$EVENTS"
  rm -rf $W
done
echo DONE
