#!/usr/bin/env bash
# tests/cwgo.sh — bin/cwgo -A against a fake `claude` (coder edits a file in its cwd; reviewer verdict from $RV).
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
mkdir -p "$t/bin"
cat > "$t/bin/claude" <<'EOF2'
#!/usr/bin/env bash
printf '%s\n' "$@" >> "$FAKE/args"; p=$(cat)
if printf '%s' "$p" | grep -q 'Review against this task spec'; then
  [ -f "$CW_FLEET/$CW_NAME.pid" ] && kill -0 "$(cat "$CW_FLEET/$CW_NAME.pid")" 2>/dev/null && echo live > "$FAKE/rv.live"
  echo "$*" >> "$FAKE/rv.called"; txt=${RV:-DONE review: clean}
else
  printf 'one\ntwo\nthree\n' > a.txt; printf 'x\n' > new.txt; txt=${REPORT:-DONE}
fi
echo '{"type":"system","subtype":"init","session_id":"sid-1"}'
printf '{"type":"result","subtype":"success","is_error":false,"result":"%s","session_id":"sid-1","num_turns":1,"usage":{"input_tokens":1,"cache_creation_input_tokens":0,"cache_read_input_tokens":0,"output_tokens":1},"modelUsage":{"m":{}},"permission_denials":[],"total_cost_usd":0.01}\n' "$txt"
EOF2
chmod +x "$t/bin/claude"
export PATH="$t/bin:$PATH" FAKE=$t CW_LOG_DIR=$t/logs CW_WT_ROOT=$t/wt CW_JEV=0 CW_CODEX=0 CW_FLEET=$t/fleet
unset CW_PRIORITY CW_SKIP
unset CW_REVIEWER_MODEL CW_SCOUT_MODEL CW_CODER_MODEL CW_TIMEOUT CW_APPLY_LINES
fails=0
ok() { echo "ok   $1"; }
no() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2"; then ok "$1"; else no "$1"; fi; }

# Run a second launch while the first is about to write its task, before its worker starts.
mkdir "$t/race"
echo first > "$t/first.md"
echo second > "$t/second.md"
cat > "$t/race.env" <<'EOF2'
trap 'case $BASH_COMMAND in
  "cat "*) trap - DEBUG
    BASH_ENV= "$CWGO" race coder -P claude -- "$FAKE/second.md" > "$FAKE/second.out" ;;
esac' DEBUG
EOF2
(cd "$t/race" && CW_FLEET="$t/race-fleet" CWGO="$here/bin/cwgo" BASH_ENV="$t/race.env" "$here/bin/cwgo" race coder -P claude -- "$t/first.md") > "$t/first.out"
check "concurrent launches keep separate tasks and reports" '
  cmp -s "$t/first.md" "$t/race-fleet/race.task" &&
  cmp -s "$t/second.md" "$t/race-fleet/race.2.task" &&
  grep -q "^=== FINISHED: race$" "$t/first.out" &&
  grep -q "^=== FINISHED: race\.2$" "$t/second.out"'

r=$t/repo; mkdir -p "$r"; cd "$r" || exit 1
git init -q -b main && git config user.email t@t && git config user.name t
printf 'one\ntwo\n' > a.txt && git add a.txt && git commit -qm init
reset() { git checkout -q -- . 2>/dev/null; rm -f new.txt; rm -rf "$t/wt" "$t/fleet" "$t/rv.called"; git worktree prune; git branch -D wt/w >/dev/null 2>&1; }
echo "Add a line." > "$t/task.md"

# -A without -T / with wrong role
"$here/bin/cwgo" -A w coder -W w -- "$t/task.md" >/dev/null 2>"$t/err"
check "-A without -T exits 2" '[ $? = 2 ] && grep -q "needs role coder" "$t/err" && [ ! -d "$t/fleet" ]'
"$here/bin/cwgo" -A w scout -W w -T true -- "$t/task.md" >/dev/null 2>&1
check "-A with scout exits 2" '[ $? = 2 ]'

# light diff applies
cat > "$t/env" <<'EOF2'
trap 'case $BASH_COMMAND in "CW_NAME=\$n nohup "*) [ -f "$fleet/$n.pid" ] && kill -0 "$(cat "$fleet/$n.pid")" 2>/dev/null && echo live > "$FAKE/worker.live" ;; esac' DEBUG
EOF2
out=$(BASH_ENV="$t/env" "$here/bin/cwgo" -A w coder -W w -T 'grep -q three a.txt' -- "$t/task.md" 2>&1); echo "$out" | grep '^==='
check "worker: live pid before err redirect" '[ "$(cat "$t/worker.live")" = live ]'
check "light: APPLIED, review skipped" 'echo "$out" | grep -q "^=== APPLIED w:.*review=skipped (light)"'
check "light: main tree has the change, worktree gone" 'grep -q three a.txt && [ -f new.txt ] && [ ! -d "$t/wt/w" ] && [ ! -e "$t/rv.called" ]'
check "light: nothing committed" '[ "$(git rev-list --count HEAD)" = 1 ]'
reset

out=$(REPORT="UNDONE: incomplete" "$here/bin/cwgo" -A w coder -W w -T true -- "$t/task.md" 2>&1); echo "$out" | grep '^==='
check "UNDONE: NOT APPLIED, tree unchanged, worktree kept" 'echo "$out" | grep -q "^=== NOT APPLIED w: report is not DONE" && [ "$(cat a.txt)" = "$(printf "one\ntwo")" ] && [ ! -e new.txt ] && [ -d "$t/wt/w" ]'
reset

# acceptance fails in the main tree only (there .git is a directory, in the worktree a file)
out=$("$here/bin/cwgo" -A w coder -W w -T 'if [ -d .git ]; then echo boom; exit 1; fi' -- "$t/task.md" 2>&1); echo "$out" | grep '^==='
check "main accept fail: REVERTED" 'echo "$out" | grep -q "^=== APPLY REVERTED w:" && echo "$out" | grep -q boom'
check "main accept fail: tree unchanged, worktree kept" '[ "$(cat a.txt)" = "$(printf "one\ntwo")" ] && [ ! -e new.txt ] && [ -d "$t/wt/w" ]'
reset

# main-tree acceptance overwrites a patched file, so the reverse patch cannot apply
out=$("$here/bin/cwgo" -A w coder -W w -T 'if [ -d .git ]; then echo changed > a.txt; echo boom; exit 1; fi' -- "$t/task.md" 2>&1); rc=$?
echo "$out" | grep '^==='
check "rollback fail: nonzero, reports failure instead of REVERTED" '[ "$rc" -ne 0 ] && echo "$out" | grep -Fq "=== ROLLBACK FAILED w:" && echo "$out" | grep -Fq "$t/fleet/w.patch" && echo "$out" | grep -q boom && ! echo "$out" | grep -q "^=== APPLY REVERTED"'
check "rollback fail: patch and worktree kept, lock released" '[ -s "$t/fleet/w.patch" ] && [ -d "$t/wt/w" ] && [ ! -d "$t/fleet/.apply.lock" ]'

# open request: actionable hint with the real role and sid; closing via cwopen -x
reset; rm -rf "$t/logs"
out=$(REPORT="QUESTION: which file?" "$here/bin/cwgo" q coder -P claude -- "$t/task.md" 2>&1)
check "open request hint: exact resume + close commands" 'echo "$out" | grep -Fq "cwgo q.fix coder -r sid-1 <<<" && echo "$out" | grep -Fq "cwopen -x q" && ! echo "$out" | grep -q "ROLE"'
out=$("$here/bin/cwopen" 2>&1)
check "cwopen OPEN line: resume + close commands" 'echo "$out" | grep -q "^OPEN q:" && echo "$out" | grep -Fq "cwgo q.fix coder -r sid-1" && echo "$out" | grep -Fq "cwopen -x q"'
ask=$(ls "$t"/logs/*.ask | head -1)
mkdir -p "$t/logs-archive"; mv "$ask" "$t/logs-archive/"
check "cwopen: archived .ask still open" '"$here/bin/cwopen" >/dev/null'
rm -f "$t/logs-archive"/*.ask
check "cwopen: .ask in neither place is closed" '! "$here/bin/cwopen" >/dev/null'
rm -rf "$t/logs-archive"

# cwwait / cwls texts
mkdir -p "$t/empty"
out=$(CW_FLEET=$t/empty "$here/bin/cwwait" 2>&1 | cat)
check "cwwait idle mentions cwls" 'echo "$out" | grep -Fq "(cwls lists reported runs)"'
check "cwwait refusal mentions run_in_background" 'CW_FLEET=$t/empty "$here/bin/cwwait" >/dev/null 2>"$t/e" </dev/null; grep -q "run_in_background, no redirect" "$t/e"'
check "cwls shows ·reported" '"$here/bin/cwls" | grep -q "·reported"'

# a death: no apply, rc and err path shown
reset
out=$(CW_CODER_MODEL= CW_PRIORITY=nonesuch "$here/bin/cwgo" -A d coder -W d -T true -- "$t/task.md" 2>&1)
echo "$out" | grep -E "DIED|NOT APPLIED"
check "DIED: rc and err path shown, no apply attempted" 'echo "$out" | grep -Eq "^=== DIED without a result: d \(rc=[0-9]+, log: $t/fleet/d.err\)" && ! echo "$out" | grep -q "NOT APPLIED"'

reset
# heavy diff: reviewer clean -> applied
export CW_APPLY_LINES=1
out=$(RV="DONE review: clean" "$here/bin/cwgo" -A w coder -W w -T true -- "$t/task.md" 2>&1); echo "$out" | grep '^==='
check "heavy clean: reviewer ran, APPLIED review=clean" '[ -e "$t/rv.called" ] && echo "$out" | grep -q "^=== APPLIED w:.*review=clean" && grep -q three a.txt'
check "reviewer: live pid while running" '[ "$(cat "$t/rv.live")" = live ]'
check "review log is not a fleet .err (no phantom worker in cwls)" '[ ! -e "$t/fleet/w.rv.err" ] && ! "$here/bin/cwls" | grep -q "\.rv"'
reset
out=$(RV="DONE review: 1 blocker" "$here/bin/cwgo" -A w coder -W w -T true -- "$t/task.md" 2>&1); echo "$out" | grep '^==='
check "heavy blocker: NOT APPLIED, worktree kept" 'echo "$out" | grep -q "^=== NOT APPLIED w: review found blockers" && [ "$(cat a.txt)" = "$(printf "one\ntwo")" ] && [ -d "$t/wt/w" ]'
reset
out=$(RV="DONE review: 10 blocker, 0 suggest" "$here/bin/cwgo" -A w coder -W w -T true -- "$t/task.md" 2>&1)
check "10 blockers is not clean" 'echo "$out" | grep -q "^=== NOT APPLIED w: review found blockers"'

echo; [ $fails = 0 ] && echo "all ok" || echo "$fails failed"; exit $((fails > 0))
