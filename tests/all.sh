#!/bin/zsh
# All simulator scenarios, 7 at a time: tests/all.sh [first port]
cd "${0:h}/.."; p=${1:-8900}; k=0
T=(basic copies cancel paper door power bad gray gray_fast heavy misfeed misfeed5 misfeed_all misfeed_cancel giveup queue queue_misfeed queue_power queue_cancel)
for t in $T; do k=$((k+1)); while [ $(jobs -r | wc -l) -ge 10 ]; do sleep .2; done; python3 tests/e2e.py $t $((p+k)) > build/run/e2e.$t.log 2>&1 & done; wait
for t in $T; do grep -h "PASS\|FAIL" build/run/e2e.$t.log || { echo "ERROR | $t"; tail -4 build/run/e2e.$t.log; }; done
