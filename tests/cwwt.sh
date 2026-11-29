#!/usr/bin/env bash
# cwwt lifecycle in a disposable repo; no model calls.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
unset CW_WT_ROOT
mkdir -p "$t/repo with spaces"
cd -P "$t/repo with spaces"
git init -q -b main
git config user.email t@t
git config user.name t
printf 'one\n' > a.txt
printf 'cache/' > .gitignore
git add . && git commit -qm init
printf 'two\n' >> a.txt
printf 'new\n' > untracked.txt
mkdir cache; printf 'cached\n' > cache/data

wt=$("$here/bin/cwwt" create first -K .)
[ "$wt" = "$PWD/.crew/first" ]
grep -qxF '/.crew/' .gitignore
git check-ignore -q .crew/first
[ "$(cat "$wt/a.txt")" = "$(cat a.txt)" ]
[ -f "$wt/untracked.txt" ] && [ -f "$wt/cache/data" ]
[ ! -e "$wt/.crew" ]
[ -z "$("$here/bin/cwwt" diff first)" ]
mkdir "$t/tmp"
TMPDIR="$t/tmp" "$here/bin/cwwt" apply first
[ -z "$(ls -A "$t/tmp")" ]
printf 'worker\n' > "$wt/worker.txt"
"$here/bin/cwwt" diff first | grep -q '^+worker'
mkdir "$t/bin"
real_git=$(command -v git)
cat > "$t/bin/git" <<'EOF'
#!/usr/bin/env bash
if [ "${3:-}" = apply ] && [ "${4:-}" = --binary ]; then
  echo 'simulated real apply failure' >&2
  exit 1
fi
exec "$REAL_GIT" "$@"
EOF
chmod +x "$t/bin/git"
base=$(cat .crew/.first.base)
if REAL_GIT="$real_git" PATH="$t/bin:$PATH" TMPDIR="$t/tmp" "$here/bin/cwwt" apply first 2>"$t/apply.err"; then
  echo 'FAIL: reported success after real apply failed'; exit 1
fi
grep -qF 'simulated real apply failure' "$t/apply.err"
[ "$(cat .crew/.first.base)" = "$base" ]
[ ! -e worker.txt ]
"$here/bin/cwwt" diff first | grep -q '^+worker'
"$here/bin/cwwt" apply first
[ -f worker.txt ]
[ -z "$("$here/bin/cwwt" diff first)" ]
[ "$("$here/bin/cwwt" create first)" = "$wt" ]
[ "$(grep -cxF '/.crew/' .gitignore)" = 1 ]
(cd "$wt" && [ "$("$here/bin/cwwt" path first)" = "$wt" ])
"$here/bin/cwwt" list | grep -qF "$wt"
second=$("$here/bin/cwwt" create second -K .)
[ ! -e "$second/.crew" ]
[ -z "$("$here/bin/cwwt" diff second)" ]
"$here/bin/cwwt" rm second
"$here/bin/cwwt" rm first
[ ! -d "$wt" ] && [ ! -f .crew/.first.base ]
for name in . ..; do
  if "$here/bin/cwwt" create "$name" >/dev/null 2>&1; then
    echo "FAIL: accepted $name"; exit 1
  fi
done
custom=$(CW_WT_ROOT="$t/custom" "$here/bin/cwwt" create custom)
[ "$custom" = "$t/custom/custom" ]
CW_WT_ROOT="$t/custom" "$here/bin/cwwt" rm custom
mkdir "$t/no-ignore"; cd -P "$t/no-ignore"
git init -q -b main
git config user.email t@t
git config user.name t
printf 'one\n' > a.txt
git add . && git commit -qm init
wt=$("$here/bin/cwwt" create fresh)
grep -qxF '/.crew/' .gitignore
grep -qxF '/.crew/' "$wt/.gitignore"
[ -z "$("$here/bin/cwwt" diff fresh)" ]
"$here/bin/cwwt" rm fresh
git add .gitignore && git commit -qm ignore
"$here/bin/cwwt" create empty >"$t/empty.out" 2>"$t/empty.err"
[ "$(cat "$t/empty.err")" = "cwwt: $PWD/.crew/empty (branch wt/empty, 0 ignored paths cloned)" ]
"$here/bin/cwwt" rm empty
git branch wt/broken
printf 'lead\n' > a.txt
git commit -qam lead
printf 'dirty\n' > a.txt
if "$here/bin/cwwt" create broken >"$t/broken.out" 2>"$t/broken.err"; then
  echo 'FAIL: accepted failed carry'; exit 1
fi
[ ! -d .crew/broken ] && [ ! -e .crew/.broken.base ]
git show-ref -q --verify refs/heads/wt/broken
if git worktree list | grep -qF "$PWD/.crew/broken"; then echo "FAIL: stale worktree still registered"; exit 1; fi
mkdir .crew/broken
if "$here/bin/cwwt" create broken >"$t/broken.out" 2>"$t/broken.err"; then
  echo 'FAIL: reused incomplete worktree'; exit 1
fi
grep -qF 'cwwt rm broken' "$t/broken.err"
echo 'all ok: cwwt default location, ignore, copy, diff, apply, reuse, lookup, cleanup and override'
