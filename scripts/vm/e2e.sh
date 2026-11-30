#!/bin/bash
# usage: e2e.sh BASE KEY
B=$1; K=$2
t(){ # name path [extra curl args]
  n=$1; p=$2; shift 2
  sleep 1.2; r=$(curl -s -m 150 -o /tmp/e2e_body -w "%{http_code} %{time_total}s %{size_download}B" -H "X-API-Key: $K" "$@" "$B$p")
  :
  echo "$n | $r | $(head -c 90 /tmp/e2e_body | tr '\n' ' ')"
}
echo "== auth"
echo "nokey: $(curl -s -m 20 -o /dev/null -w %{http_code} $B/api/races/2025/)"
echo "badkey: $(curl -s -m 20 -o /dev/null -w %{http_code} -H 'X-API-Key: 00000000-0000-0000-0000-000000000000' $B/api/races/2025/)"
t me /api/auth/me/
echo "== core"
for p in races/2025/ races/2025/5/ races/2025/5/results/ races/2025/5/qualifying/ drivers/2025/ constructors/2025/ drivers/VER/career/ drivers/VER/2025/ "drivers/search/?q=ver&year=2025" "drivers/search-by-name/?q=verstappen" races/2025/5/sprint/ races/2025/5/practice/FP1/; do t "$p" /api/$p; done
echo "== analysis 2025/5"
A=/api/analysis/races/2025/5
for p in laps/ stints/ pace/ tyre-strategy/ sector-analysis/ "telemetry/?driver=VER&lap=10" "telemetry/overlay/?driver_a=VER&driver_b=NOR&lap=10" telemetry/summary/ track-map/ "mini-sectors/?drivers=VER,NOR" "telemetry/delta/?ref=VER&cmp=NOR"; do t "$p" $A/$p; done
echo "== unified 2025/5"
for p in "full-session/?include=weather,pit_stops,incidents" weather pit-stops incidents positions drs track-status; do t $p /api/unified/races/2025/5/$p; done
echo "== chaos"
for p in races/2025/5/ races/2025/5/drivers/ races/2025/5/laps/ circuits/ circuits/summary/ drivers/VER/profile/ model/; do t "chaos/$p" /api/chaos/$p; done
echo "== fallback source 2019/5 (TI only?) and 2022/5"
for y in 2019/5 2020/5 2022/5; do t "laps $y" /api/analysis/races/$y/laps/; sleep 1.5; curl -s -m 5 -I -H "X-API-Key: $K" $B/api/analysis/races/$y/laps/ | grep -i x-data-source; done
echo "== 2024/8"
t "2024/8 laps" /api/analysis/races/2024/8/laps/
t "2024/8 track-map" /api/analysis/races/2024/8/track-map/
