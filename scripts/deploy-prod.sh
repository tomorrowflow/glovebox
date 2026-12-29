#!/bin/bash
# Glovebox production deploy on the Mac mini (GLB-4.08), as `frogger`, in the GUI session.
# It does what docs/environments.md says: "Production runbook" steps 2, 3, 4, 8 and 9, "Deploying a
# release that migrates the database" and, where the Contacts sync agent is installed, its
# deployment notes ("The Contacts sync: the LaunchAgent"). Run it in the tmux session `glb` started
# from Terminal.app.
#
#   bash scripts/deploy-prod.sh [--url URL] [--skip-ci] [COMMIT]
#
#   COMMIT      what to deploy; default origin/main
#   --url URL   the production MCP URL for `env.py check`; else GLOVEBOX_PROD_URL. It is never kept
#               in the repository.
#   --skip-ci   deploy a commit whose GitHub check-runs are not green (the log says it was skipped)
#
# It shows counts, yes/no and fixed words only, never a token, a label, a name or a secret, and
# writes commits and outcomes only to ~/glovebox-deploy/deploy.log. macOS bash 3.2 compatible.

R=$HOME/glovebox
REPO_API=https://api.github.com/repos/tomorrowflow/glovebox
GATE=glovebox.prod.gate
SYNC=glovebox.prod.contacts-sync
LA=$HOME/Library/LaunchAgents
ENVFILE=$HOME/.config/glovebox/gate.env
SYNC_LOG=$HOME/Library/Logs/glovebox/contacts-sync.log
LOGDIR=$HOME/glovebox-deploy
LOG=$LOGDIR/deploy.log
BACKUPS=$HOME/.local/share/glovebox/backups
CI_STATE='
import json, sys
data = json.load(sys.stdin)
runs = data["check_runs"]
if not runs:
    print("none")
elif data.get("total_count", len(runs)) > len(runs):
    print("incomplete")
elif any(run["status"] != "completed" for run in runs):
    print("pending")
elif all(run["conclusion"] in ("success", "skipped", "neutral") for run in runs):
    print("green")
else:
    print("red")
'
PLIST_ARG='
import plistlib, sys
args = plistlib.load(open(sys.argv[1], "rb"))["ProgramArguments"]
if args[3] != "--config":
    sys.exit(1)
print(args[4])
'

umask 077
SKIP_CI=0
TARGET=
URL=${GLOVEBOX_PROD_URL:-}
SERVICES_DOWN=0
CHECK_LABEL=
RENDERED_GATE=0
RENDERED_SYNC=0
DATA_CHANGED=0

usage() {
  echo "usage: bash scripts/deploy-prod.sh [--url URL] [--skip-ci] [COMMIT]   (URL: or GLOVEBOX_PROD_URL)" >&2
  exit "${1:-2}"
}
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-ci) SKIP_CI=1 ;;
    --url) [ $# -ge 2 ] || usage; URL=$2; shift ;;
    -h | --help) usage 0 ;;
    -*) echo "unknown option $1" >&2; usage 2 ;;
    *) [ -z "$TARGET" ] || usage; TARGET=$1 ;;
  esac
  shift
done

D=gui/$(id -u)
mkdir -p "$LOGDIR" && chmod 700 "$LOGDIR"

step() { echo; echo "===== $*"; }
ask() { local r; printf '%s [y/N] ' "$*"; read -r r; [ "$r" = y ] || [ "$r" = Y ]; }
note() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
# an agent that is not installed is never asked about
loaded() { { [ "$1" != "$SYNC" ] || [ "$SYNC_INSTALLED" = 1 ]; } && launchctl print "$D/$1" >/dev/null 2>&1; }
running() { launchctl print "$D/$1" 2>/dev/null | grep -q "state = running"; }
listening() { lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; }
# Anything that runs from the checkout's virtualenv: the gate, a sync run and its worker (the
# worker is `python -m glovebox`, which names the interpreter and not the virtualenv).
busy() { pgrep -f "$R/.venv/bin/" >/dev/null || pgrep -f "[Pp]ython.* -m glovebox " >/dev/null; }
counts() {
  sqlite3 "$1" "select (select count(*) from contact_labels)||' '||(select count(*) from accounts)||' '||(select count(*) from tokens)"
}
schema() { local text; text=$(sqlite3 "$1" ".schema") || return 1; printf %s "$text" | shasum | cut -c1-12; }
mode_of() { ls -ld "$1" | cut -c1-10; }
short() { git -C "$R" rev-parse --short "$1"; }
gb() { "$R/.venv/bin/glovebox" "$@"; }
runs() { local n; n=$(grep -c "scheduled run at" "$SYNC_LOG" 2>/dev/null); echo "${n:-0}"; }

die() {
  echo; echo "STOP: $*"; note "STOP $*"
  if [ "$SERVICES_DOWN" = 1 ]; then
    echo "gate loaded: $(loaded $GATE && echo yes || echo NO); sync agent loaded: $(loaded $SYNC && echo yes || echo no)"
    [ -n "${BACKUP:-}" ] && echo "backup: $(basename "$BACKUP"), taken at the commit in $(basename "$BACKUP").commit"
  fi
  exit 1
}

# A check token that is issued is revoked on every way out of the script.
revoke_check_token() {
  local id listing unrevoked="CHECK TOKEN NOT REVOKED: find it with 'glovebox token list' (label deploy-check-...) and revoke it"
  [ -n "$CHECK_LABEL" ] || return 0
  listing=$(gb token list 2>/dev/null) || { echo "$unrevoked"; return 1; }
  id=$(printf %s "$listing" | awk -F'\t' -v l="$CHECK_LABEL" '$6==l && $2=="active"{print $1}')
  if [ -z "$id" ]; then CHECK_LABEL=; return 0; fi
  if gb token revoke "$id" >/dev/null 2>&1; then
    CHECK_LABEL=; echo "check token revoked: yes"
  else
    echo "$unrevoked"
    return 1
  fi
}
trap revoke_check_token EXIT
trap 'revoke_check_token; exit 130' INT TERM

# --- before anything is touched -----------------------------------------------------------------

case "$URL" in
  http://?* | https://?*) ;;
  *) echo "the production URL is missing: --url URL or GLOVEBOX_PROD_URL" >&2; usage 2 ;;
esac
case "$HOME" in *[\&\|\<]*) die "the home directory has a character that sed does not escape for XML" ;; esac
[ -r "$ENVFILE" ] || die "no $ENVFILE"
set -a; . "$ENVFILE" || die "$ENVFILE could not be read"; set +a
[ -n "${GLOVEBOX_DB:-}" ] || die "GLOVEBOX_DB is not set by gate.env (the gate would write into the checkout)"
PORT=${GLOVEBOX_PORT:-8765}
launchctl print "$D" >/dev/null 2>&1 || die "no GUI session for $(id -un): run this from Terminal.app (tmux glb), not plain SSH"
git -C "$R" rev-parse --git-dir >/dev/null 2>&1 || die "$R is not a checkout: a first deployment is the runbook by hand"
P0=$(readlink -f "$R/.venv/bin/python")
[ -n "$P0" ] && [ -x "$P0" ] || die "no interpreter behind $R/.venv/bin/python"
[ -f "$LA/$GATE.plist" ] || die "the gate's plist is not installed: a first deployment is the runbook by hand"
[ -f "$GLOVEBOX_DB" ] || die "there is no production database to back up: a first deployment is the runbook by hand"
SYNC_INSTALLED=0; [ -f "$LA/$SYNC.plist" ] && SYNC_INSTALLED=1
SYNC_WAS_LOADED=0; [ $SYNC_INSTALLED = 1 ] && loaded $SYNC && SYNC_WAS_LOADED=1

step "1 what is deployed, what would be"
DIRTY=$(git -C "$R" status --porcelain) || die "git status failed"
[ -z "$DIRTY" ] || die "the checkout has local changes or files of its own (git status)"
git -C "$R" fetch -q origin || die "git fetch failed"
OLD=$(git -C "$R" rev-parse HEAD)
NEW=$(git -C "$R" rev-parse --verify -q "${TARGET:-origin/main}^{commit}") || die "unknown commit ${TARGET:-origin/main}"
echo "deployed: $(git -C "$R" log --oneline -1 "$OLD" | cut -c1-70)"
echo "target:   $(git -C "$R" log --oneline -1 "$NEW" | cut -c1-70)"
[ "$OLD" != "$NEW" ] || { echo "already deployed - nothing to do"; exit 0; }
git -C "$R" merge-base --is-ancestor "$OLD" "$NEW" || echo "NOTE: the target is not a descendant of the deployed commit"
echo "commits: $(git -C "$R" rev-list --count "$OLD..$NEW")"
git -C "$R" log --oneline --no-merges "$OLD..$NEW" | cut -c1-90 | head -20
# 0: the file is the same in both commits; 1: it differs
differs() {
  git -C "$R" diff --quiet "$OLD" "$NEW" -- "$@"
  case $? in 0) return 1 ;; 1) return 0 ;; *) die "git diff failed" ;; esac
}
GATE_TPL=0; differs "deploy/launchd/$GATE.plist" && GATE_TPL=1
SYNC_TPL=0; differs "deploy/launchd/$SYNC.plist" && SYNC_TPL=1
differs pyproject.toml constraints.txt && echo "dependencies changed: yes"
[ $GATE_TPL = 1 ] && echo "gate plist template changed: yes (the installed plist is re-rendered)"
if [ $SYNC_INSTALLED = 1 ]; then
  [ $SYNC_TPL = 1 ] && echo "sync agent plist template changed: yes (the installed plist is re-rendered)"
  echo "sync agent: installed, $([ $SYNC_WAS_LOADED = 1 ] && echo loaded || echo 'not loaded (it stays so)')"
else
  echo "sync agent: not installed"
fi

step "2 CI of the target"
if [ $SKIP_CI = 1 ]; then
  echo "skipped (--skip-ci)"; note "CI skipped (--skip-ci)"
else
  CR=$(curl -fsS --max-time 30 -H "Accept: application/vnd.github+json" "$REPO_API/commits/$NEW/check-runs?per_page=100") \
    || die "could not read CI (retry, or --skip-ci after checking GitHub)"
  CI=$(printf %s "$CR" | /usr/bin/python3 -c "$CI_STATE") || die "the CI answer could not be read (retry, or --skip-ci after checking GitHub)"
  echo "CI: $CI"
  [ "$CI" = green ] || die "CI of the target is $CI"
fi
ask "deploy $(short "$NEW") now? (the gate is down for a few minutes)" || die "not confirmed"
note "deploy start $(short "$OLD") -> $(short "$NEW")"

# --- stop -----------------------------------------------------------------------------------------

stop_services() {
  local i
  [ $SYNC_INSTALLED = 1 ] && { launchctl bootout "$D/$SYNC" 2>/dev/null || true; }
  launchctl bootout "$D/$GATE" 2>/dev/null || true
  for i in 1 2 3 4 5 6 7 8 9 10; do loaded $GATE || loaded $SYNC || break; sleep 1; done
  loaded $GATE && { echo "the gate is still loaded"; return 1; }
  loaded $SYNC && { echo "the sync agent is still loaded"; return 1; }
  for i in $(seq 1 30); do listening || busy || break; sleep 1; done
  listening && { echo "something still listens on port $PORT"; return 1; }
  busy && { echo "a glovebox process of the checkout is still running"; return 1; }
  return 0
}

step "3 stop the gate and the sync agent"
if [ $SYNC_INSTALLED = 1 ] && running $SYNC; then
  echo "a sync run is in progress: waiting for it to end (up to 6 min)"
  for i in $(seq 1 72); do sleep 5; running $SYNC || break; done
  running $SYNC && die "the sync run is still going after 6 minutes; nothing was stopped: rerun later"
fi
SERVICES_DOWN=1
stop_services || die "shutdown is not confirmed; no backup was taken"
echo "gate stopped: yes; sync agent stopped: $([ $SYNC_INSTALLED = 1 ] && echo yes || echo 'not installed'); nothing listens on the port: yes"

step "4 backup (old release still checked out)"
install -d -m 700 "$BACKUPS" || die "no backup directory"
BACKUP=$BACKUPS/gate-$(date +%Y%m%dT%H%M)-before-$(short "$NEW").db
[ ! -e "$BACKUP" ] || die "$(basename "$BACKUP") exists: wait a minute and rerun"
sqlite3 "$GLOVEBOX_DB" ".timeout 10000" ".backup '$BACKUP'" || die "backup failed"
chmod 600 "$BACKUP" || die "backup failed"
echo "$OLD" > "$BACKUP.commit"
IC=$(sqlite3 "$BACKUP" "pragma integrity_check")
CB=$(counts "$BACKUP")
CL=$(counts "$GLOVEBOX_DB")
S0=$(schema "$GLOVEBOX_DB")
MODE_OK=NO; [ "$(mode_of "$BACKUP")" = "-rw-------" ] && MODE_OK=yes
echo "backup: mode 600: $MODE_OK, integrity $IC, counts labels/accounts/tokens $CB, equal to the live ones: $([ "$CB" = "$CL" ] && echo yes || echo NO)"
[ $MODE_OK = yes ] || die "backup mode is not 600"
[ "$IC" = ok ] || die "backup integrity check failed"
[ -n "$CB" ] && [ "$CB" = "$CL" ] || die "backup counts differ from the live database"
[ -n "$S0" ] || die "the live database's schema could not be read"
[ "$(cat "$BACKUP.commit")" = "$OLD" ] || die "backup commit file does not hold the deployed commit"
note "backup $(basename "$BACKUP")"

# --- build, render, start, check, roll back --------------------------------------------------

build() { # $1 commit: the same interpreter, with the contacts extra where the sync agent is installed
  local target out
  target=$R; [ $SYNC_INSTALLED = 1 ] && target="$R[contacts]"
  git -C "$R" checkout -q --detach "$1" || return 1
  "$P0" -m venv --clear "$R/.venv" || return 1
  out=$("$R/.venv/bin/pip" -q --disable-pip-version-check install -c "$R/constraints.txt" -e "$target" 2>&1) \
    || { echo "$out" | grep -v -i -e notice -e '^$' | tail -n 15; return 1; }
  [ "$(readlink -f "$R/.venv/bin/python")" = "$P0" ] || { echo "the virtualenv now points at another interpreter"; return 1; }
}

fill() { # $1 template, $2 output, then the sed expressions
  local template=$1 output=$2
  shift 2
  sed "$@" "$template" > "$output" && plutil -lint "$output" >/dev/null && ! grep -q @ "$output"
}

render() { # only the templates that changed, and only for what is installed; the old plists stay beside
  local f cfg
  if [ $GATE_TPL = 1 ]; then
    f=$LA/$GATE.plist
    cp -p "$f" "$f.before-deploy" || return 1
    RENDERED_GATE=1
    fill "$R/deploy/launchd/$GATE.plist" "$f" -e "s|@REPO@|$R|g" -e "s|@HOME@|$HOME|g" -e "s|@SECRETS@|$ENVFILE|g" || return 1
  fi
  if [ $SYNC_INSTALLED = 1 ] && [ $SYNC_TPL = 1 ]; then
    f=$LA/$SYNC.plist
    cfg=$(/usr/bin/python3 -c "$PLIST_ARG" "$f") && [ -n "$cfg" ] || return 1
    case "$cfg" in *[\&\|\<]*) return 1 ;; esac
    cp -p "$f" "$f.before-deploy" || return 1
    RENDERED_SYNC=1
    fill "$R/deploy/launchd/$SYNC.plist" "$f" -e "s|@REPO@|$R|g" -e "s|@HOME@|$HOME|g" -e "s|@CONFIG@|$cfg|g" || return 1
  fi
}

start_gate() {
  local i
  launchctl bootstrap "$D" "$LA/$GATE.plist" || return 1
  for i in $(seq 1 30); do sleep 2; listening && return 0; done
  echo "nothing listens on port $PORT after 60 seconds"
  return 1
}

check() { # a temporary token: issued, used, revoked; its value is never shown
  local acct tok rc
  acct=$(gb account list | head -1 | cut -f1)
  [ -n "$acct" ] || { echo "no account to issue a check token for"; return 1; }
  CHECK_LABEL=deploy-check-$(date +%H%M%S)-$$
  tok=$(gb token issue --account "$acct" --operation list_accounts --label "$CHECK_LABEL" 2>/dev/null)
  if [ -z "$tok" ]; then
    revoke_check_token
    echo "could not issue a check token"
    return 1
  fi
  GLOVEBOX_PROD_TOKEN=$tok "$R/.venv/bin/python" "$R/scripts/env.py" check --url "$URL" --token-env GLOVEBOX_PROD_TOKEN
  rc=$?
  tok=
  revoke_check_token || rc=1
  return $rc
}

rollback() { # the order of "Rolling back" in docs/environments.md
  step "ROLLBACK to $(short "$OLD")"
  note "rollback to $(short "$OLD") begins"
  SERVICES_DOWN=1
  stop_services || die "shutdown is not confirmed; nothing was rolled back"
  echo "services stopped: yes"
  build "$OLD" || die "the old release did not build; the database is untouched and the services stay stopped"
  echo "old commit checked out and virtualenv rebuilt: yes"
  if [ $RENDERED_GATE = 1 ]; then cp -p "$LA/$GATE.plist.before-deploy" "$LA/$GATE.plist" || die "the old gate plist could not be put back"; fi
  if [ $RENDERED_SYNC = 1 ]; then cp -p "$LA/$SYNC.plist.before-deploy" "$LA/$SYNC.plist" || die "the old sync plist could not be put back"; fi
  # the backup goes back only if the schema is not the old one's, or the counts said the data is not
  # what it was before the release started (the check of step 6)
  if [ "$(schema "$GLOVEBOX_DB")" != "$S0" ] || [ $DATA_CHANGED = 1 ]; then
    echo "the database was migrated or changed: restoring the backup (the migrated file is kept beside it)"
    [ "$(sqlite3 "$BACKUP" "pragma integrity_check")" = ok ] && [ "$(counts "$BACKUP")" = "$CB" ] \
      || die "the backup no longer verifies; nothing was restored"
    mv "$GLOVEBOX_DB" "$GLOVEBOX_DB.migrated" || die "the migrated file could not be put aside"
    if [ -e "$GLOVEBOX_DB-journal" ]; then
      mv "$GLOVEBOX_DB-journal" "$GLOVEBOX_DB.migrated-journal" || die "the journal could not be put aside"
    fi
    cp "$BACKUP" "$GLOVEBOX_DB" && chmod 600 "$GLOVEBOX_DB" || die "the backup could not be put back; the migrated file is $GLOVEBOX_DB.migrated"
    [ "$(counts "$GLOVEBOX_DB")" = "$CB" ] || die "the restored counts are not the backup's: the gate is not started; the migrated file is $GLOVEBOX_DB.migrated"
    echo "restored counts equal to the backup's: yes"
    echo "note: labels, tokens or handles written since the backup are not in it"
    note "database restored from $(basename "$BACKUP")"
  else
    echo "the database was not migrated: it stays as it is"
  fi
  if start_gate && check; then
    echo "old release answers: yes"
    SERVICES_DOWN=0
    if [ $SYNC_WAS_LOADED = 1 ]; then
      if launchctl bootstrap "$D" "$LA/$SYNC.plist"; then echo "sync agent loaded again"; else echo "the sync agent did not load: bootstrap it by hand"; fi
    fi
    note "rolled back to $(short "$OLD"), check pass"
  else
    echo "OLD RELEASE CHECK FAILED: stop here and investigate (the sync agent stays unloaded)"
    note "rolled back to $(short "$OLD"), check FAILED"
  fi
  [ ! -e "$GLOVEBOX_DB.migrated" ] || echo "delete $(basename "$GLOVEBOX_DB").migrated by hand once the old release is confirmed healthy (it holds the same secrets)"
  exit 1
}

failed() { # $1 what failed
  echo "$1"; note "FAILED $1"
  ask "roll back to $(short "$OLD")?" && rollback
  die "$1; the new release is checked out and the gate may be stopped"
}

step "5 check out and build $(short "$NEW") (same interpreter)"
build "$NEW" || failed "build failed or the interpreter changed"
echo "interpreter unchanged: yes"
if [ $SYNC_INSTALLED = 1 ]; then
  "$R/.venv/bin/python" -c "import Contacts" 2>/dev/null || failed "the contacts extra is missing"
  echo "contacts extra: yes"
fi
if [ $GATE_TPL = 1 ] || { [ $SYNC_INSTALLED = 1 ] && [ $SYNC_TPL = 1 ]; }; then
  render || failed "plist render failed"
  echo "plists re-rendered: yes (the old ones: *.before-deploy)"
else
  echo "plists re-rendered: no (templates unchanged)"
fi

step "6 start the gate and check it"
start_gate || failed "the gate did not start"
S1=$(schema "$GLOVEBOX_DB")
echo "database migrated by this release: $([ "$S1" != "$S0" ] && echo yes || echo no)"
CN=$(counts "$GLOVEBOX_DB")
echo "counts labels/accounts/tokens equal to before: $([ "$CN" = "$CB" ] && echo yes || echo NO)"
[ "$CN" = "$CB" ] || { DATA_CHANGED=1; failed "the counts are not what they were before the release"; }
if check; then
  echo "check: pass"; note "check pass"
else
  failed "check failed"
fi
SERVICES_DOWN=0

step "7 the sync agent"
if [ $SYNC_INSTALLED = 1 ] && [ $SYNC_WAS_LOADED = 1 ]; then
  N0=$(runs)
  launchctl bootstrap "$D" "$LA/$SYNC.plist" || die "sync agent bootstrap failed (the gate is fine)"
  echo "loaded; waiting for its first run (up to 3 min)"
  for i in $(seq 1 36); do sleep 5; [ "$(runs)" -gt "$N0" ] && ! running $SYNC && break; done
  [ "$(runs)" -gt "$N0" ] && echo "first run seen: yes" || echo "first run seen: NO (look at the log of the agent)"
  tail -n 12 "$SYNC_LOG" 2>/dev/null | grep -E "scheduled run at|state:|stopped|left as they are|could not be read|denied|longer than"
  SYNC_CFG=$(/usr/bin/python3 -c "$PLIST_ARG" "$LA/$SYNC.plist") && gb contacts status --config "$SYNC_CFG" | head -1
  echo "interpreter path unchanged: $([ "$(readlink -f "$R/.venv/bin/python")" = "$P0" ] && echo yes || echo NO)"
elif [ $SYNC_INSTALLED = 1 ]; then
  echo "installed but was not loaded: left unloaded"
else
  echo "not installed"
fi

note "deploy done at $(short HEAD)"
echo; echo "deployed $(short HEAD). Backup: $(basename "$BACKUP") (delete by hand once you no longer want to go back)."
