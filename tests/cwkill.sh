#!/usr/bin/env bash
# tests/cwkill.sh — bin/cwkill gate: descendants of the calling cw process, CW_KILL_ALLOW prefixes, refusals.
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
t=$(mktemp -d)
pids=()
cleanup() { for p in "${pids[@]+"${pids[@]}"}"; do kill "$p" 2>/dev/null; done; rm -rf "$t"; }
trap cleanup EXIT
fails=0
ok() { echo "ok   $1"; }
no() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2"; then ok "$1"; else no "$1"; fi; }
alive() { kill -0 "$1" 2>/dev/null; }
spawn() { sleep "$1" & pids+=($!); echo $! > "$t/last"; }

# Fake worker: its command line is "bash .../cw coder ...". It starts a child and a grandchild sleep,
# then runs $CMD as its own child.
mkdir "$t/bin"
cat > "$t/bin/cw" <<'EOF2'
#!/usr/bin/env bash
echo $$ > "$T/cw.pid"
sleep 311 & echo $! > "$T/desc.pid"
sh -c 'sleep 312 & echo $! > "$T/grand.pid"; wait' &
for i in 1 2 3 4 5 6 7 8 9 10; do [ -s "$T/grand.pid" ] && break; sleep 0.2; done
bash -c "$CMD"; echo $? > "$T/rc"
kill "$(cat "$T/desc.pid")" 2>/dev/null; kill "$(cat "$T/grand.pid")" 2>/dev/null
EOF2
chmod +x "$t/bin/cw"
runcw() { rm -f "$t/rc" "$t/cw.pid" "$t/desc.pid" "$t/grand.pid"; T=$t CMD="$1" bash "$t/bin/cw" coder x > "$t/out" 2>&1; }

spawn 313; un=$(cat "$t/last")

runcw "$here/bin/cwkill \$(cat \$T/desc.pid) \$(cat \$T/grand.pid)"
check "kills a child and a grandchild of the cw process" 'grep -q "^0" "$t/rc" && [ "$(grep -c stopped "$t/out")" = 2 ]'

runcw "$here/bin/cwkill $un"
check "refuses an unrelated process" 'grep -q "^3" "$t/rc" && grep -q refused "$t/out" && alive $un'

runcw "$here/bin/cwkill \$(cat \$T/cw.pid)"
check "refuses the cw process itself (ancestor)" 'grep -q "^3" "$t/rc" && grep -q "worker itself" "$t/out"'

runcw "$here/bin/cwkill \$\$"
check "refuses its own shell" 'grep -q "^3" "$t/rc" && grep -q "worker itself" "$t/out"'

"$here/bin/cwkill" $un > "$t/out" 2>&1; rc=$?
check "refuses outside a cw worker" '[ $rc = 3 ] && alive $un'

runcw "$here/bin/cwkill 1"
check "refuses PID 1" 'grep -q "^3" "$t/rc"'

spawn 315; un3=$(cat "$t/last")
runcw "CW_KILL_ALLOW='sXYZ:xleep' $here/bin/cwkill $un3"
check "allow prefix sharing only the first letter does not match" 'grep -q "^3" "$t/rc" && alive $un3'

spawn 316; un4=$(cat "$t/last")
runcw "CW_KILL_ALLOW='sleep 316' $here/bin/cwkill $un4"
sleep 0.3
check "CW_KILL_ALLOW prefix allows a matching command" 'grep -q "^0" "$t/rc" && ! alive $un4'

echo; [ $fails = 0 ] && echo "all ok" || echo "$fails failed"; exit $((fails > 0))
