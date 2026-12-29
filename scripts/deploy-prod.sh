#!/bin/bash
# Glovebox production deploy on the Mac mini (GLB-4.08), as `frogger`, in the GUI session.
# It does what docs/environments.md says: "Production runbook" steps 2, 3, 4, 8 and 9, "Deploying a
# release that migrates the database" and, where the Contacts sync agent is installed, its
# deployment notes ("The Contacts sync: the LaunchAgent"). Run it in the tmux session `glb` started
# from Terminal.app.
#
#   bash scripts/deploy-prod.sh [--url URL] [--skip-ci] [--resume] [COMMIT]
#
#   COMMIT      what to deploy; default origin/main
#   --url URL   the production MCP URL for `env.py check`; else GLOVEBOX_PROD_URL. It is never kept
#               in the repository.
#   --skip-ci   deploy a commit whose GitHub check-runs are not green (the log says it was skipped)
#   --resume    continue a deployment that stopped after its backup (a failed install, say): the
#               file ~/glovebox-deploy/unfinished says which; without it such a run is refused, and
#               a target that is already checked out is never taken for a deployed one. It also
#               finishes a deployment or a rollback whose sync agent reload failed or was interrupted:
#               `unfinished` stays until launchd lists the agent as loaded again, and a retry
#               without --resume is refused
#
# Exit status: 0 done; 1 stopped or rolled back; 3 deployed, but the sync agent's first run is not
# known to have finished.
#
# It shows counts, yes/no and fixed words only, never a token, a name or a secret (the label of its
# own temporary token, deploy-check-..., is named only when that token could not be revoked), and
# writes commits and outcomes only to ~/glovebox-deploy/deploy.log. Beside it, in the same mode 0600
# directory, it keeps `unfinished` (where an interrupted deployment stopped) and `pending-tokens` (the
# labels, never the values, of check tokens not yet seen revoked). macOS bash 3.2 compatible.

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
PENDING=
RENDERED_GATE=0
RENDERED_SYNC=0
RESUME=0
MARK=$LOGDIR/unfinished
PENDING_FILE=$LOGDIR/pending-tokens
DB_READY=0

usage() {
  echo "usage: bash scripts/deploy-prod.sh [--url URL] [--skip-ci] [--resume] [COMMIT]   (URL: or GLOVEBOX_PROD_URL)" >&2
  exit "${1:-2}"
}
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-ci) SKIP_CI=1 ;;
    --resume) RESUME=1 ;;
    --url) [ $# -ge 2 ] || usage; URL=$2; shift ;;
    -h | --help) usage 0 ;;
    -*) echo "unknown option $1" >&2; usage 2 ;;
    *) [ -z "$TARGET" ] || usage; TARGET=$1 ;;
  esac
  shift
done

D=gui/$(id -u)
mkdir -p "$LOGDIR" && chmod 700 "$LOGDIR"
# The labels of check tokens that an earlier run issued and did not see revoked (it was killed, say):
# a run that starts reads them back and revokes those tokens before it reports anything done.
if [ -f "$PENDING_FILE" ]; then PENDING=$(echo $(grep -E '^deploy-check-[0-9A-Za-z-]+$' "$PENDING_FILE")); fi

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
# What a run that is interrupted leaves for the next one: where it stopped (`stopped`: the services,
# nothing else; `building`: after the backup; `rollback`; `reload` and `rollback-reload`: the gate
# answers its check and only the sync agent is not confirmed loaded again) and what the next needs
# to go on from there. `sync_was_loaded` is the original obligation, kept by every later mark.
mark() {
  printf 'phase=%s\nold=%s\nnew=%s\nbackup=%s\nsync_was_loaded=%s\nrendered_gate=%s\nrendered_sync=%s\nsync_runs=%s\n' \
    "$1" "$OLD" "$NEW" "${BACKUP:-}" "$SYNC_WAS_LOADED" "$RENDERED_GATE" "$RENDERED_SYNC" "${SYNC_RUNS:-}" > "$MARK.tmp" \
    && mv "$MARK.tmp" "$MARK" || die "could not write $MARK"
}
markval() { sed -n "s/^$1=//p" "$MARK"; }
# PENDING is kept on disk, label by label and never a token value, from before a token is issued
# (mode 0600 by the umask above, the directory 0700)
pending_save() {
  if [ -z "$PENDING" ]; then rm -f "$PENDING_FILE"; return 0; fi
  printf '%s\n' $PENDING > "$PENDING_FILE.tmp" && mv "$PENDING_FILE.tmp" "$PENDING_FILE"
}
runs() { local n; n=$(grep -c "scheduled run at" "$SYNC_LOG" 2>/dev/null); echo "${n:-0}"; }
# The sync agent is back only when launchd lists it again: a bootstrap that answered is not that.
load_sync() {
  if loaded $SYNC; then echo "sync agent: loaded"; return 0; fi
  [ -f "$LA/$SYNC.plist" ] || { echo "the sync agent's plist is gone"; return 1; }
  launchctl bootstrap "$D" "$LA/$SYNC.plist" || return 1
  loaded $SYNC || { echo "launchctl accepted the sync agent, but it is not listed as loaded"; return 1; }
}

die() {
  echo; echo "STOP: $*"; note "STOP $*"
  if [ "$SERVICES_DOWN" = 1 ]; then
    echo "gate loaded: $(loaded $GATE && echo yes || echo NO); sync agent loaded: $(loaded $SYNC && echo yes || echo no)"
    [ -n "${BACKUP:-}" ] && echo "backup: $(basename "$BACKUP"), taken at the commit in $(basename "$BACKUP").commit"
  fi
  exit 1
}

# Every check token that is issued is revoked on every way out of the script: its label stays in
# PENDING until a listing shows it is not active, however many checks (the release's, the rollback's)
# were made meanwhile, and each attempt (before the rollback, after it, at exit) takes them all.
revoke_check_token() {
  local label id ids listing left=
  [ -n "$PENDING" ] || return 0
  # a listing of whatever database the CLI falls back on is no confirmation of anything
  [ "$DB_READY" = 1 ] || {
    echo "CHECK TOKEN NOT REVOKED: the production database is not known yet, so nothing was looked at (labels: $PENDING)"
    return 1
  }
  listing=$(gb token list 2>/dev/null) || {
    echo "CHECK TOKEN NOT REVOKED: it is active until 'glovebox token list' and 'token revoke' (labels: $PENDING)"
    return 1
  }
  for label in $PENDING; do
    ids=$(printf %s "$listing" | awk -F'\t' -v l="$label" '$6==l && $2=="active"{print $1}')
    for id in $ids; do
      if gb token revoke "$id" >/dev/null 2>&1; then echo "check token revoked: yes"; else left="$left $label"; fi
    done
  done
  PENDING=${left# }
  pending_save || echo "could not update $PENDING_FILE: delete it by hand if no token is left to revoke"
  [ -z "$PENDING" ] || { echo "CHECK TOKEN NOT REVOKED: revoke by hand with 'glovebox token revoke' (labels: $PENDING)"; return 1; }
}
trap revoke_check_token EXIT
trap 'revoke_check_token; exit 130' INT TERM

# Step 7, and the end of a deployment whose gate answers its check. A sync agent that was loaded
# when the deployment began keeps `unfinished` (phase `reload`) until it is listed as loaded again:
# a failed or interrupted reload is neither a finished deployment nor something a retry reports as one.
finish_deploy() {
  local i
  step "7 the sync agent"
  SYNC_SETTLED=1
  if [ "$SYNC_WAS_LOADED" = 1 ]; then
    N0=$SYNC_RUNS
    load_sync || die "the sync agent is not confirmed loaded again (the gate is fine): the deployment stays unfinished; run again with --resume, or bootstrap it by hand (launchctl bootstrap $D $LA/$SYNC.plist) and then run with --resume"
    SERVICES_DOWN=0
    rm -f "$MARK"
    echo "loaded; waiting for its first run (up to 3 min)"
    for i in $(seq 1 36); do sleep 5; [ "$(runs)" -gt "$N0" ] && ! running $SYNC && break; done
    # The run says when it began, first, and its state last: a start with no state is not an outcome.
    BLOCK=$(awk -v n=$((N0 + 1)) '/scheduled run at/ {c++} c == n' "$SYNC_LOG" 2>/dev/null)
    RUN_STATE=$(printf '%s\n' "$BLOCK" | sed -n 's/^state: //p' | tail -n 1)
    printf '%s\n' "$BLOCK" | grep -E "scheduled run at|state:|stopped|left as they are|could not be read|denied|longer than"
    if [ "$(runs)" -le "$N0" ]; then
      SYNC_OUTCOME="NOT SEEN: no scheduled run began (look at the log of the agent)"; SYNC_SETTLED=0
    elif running $SYNC; then
      SYNC_OUTCOME="UNFINISHED: the run began and is still running"; SYNC_SETTLED=0
    elif [ -z "$RUN_STATE" ]; then
      SYNC_OUTCOME="UNKNOWN: the run began and ended without a state (look at the log of the agent)"; SYNC_SETTLED=0
    else
      SYNC_OUTCOME="finished, state $RUN_STATE"
    fi
    echo "first run: $SYNC_OUTCOME"
    if SYNC_CFG=$(/usr/bin/python3 -c "$PLIST_ARG" "$LA/$SYNC.plist"); then
      gb contacts status --config "$SYNC_CFG" | head -1
    else
      echo "status: the sync agent's config could not be read from its plist"
    fi
    echo "interpreter path unchanged: $([ "$(readlink -f "$R/.venv/bin/python")" = "$P0" ] && echo yes || echo NO)"
  elif [ $SYNC_INSTALLED = 1 ]; then
    echo "installed but was not loaded: left unloaded"
  else
    echo "not installed"
  fi

  if [ $SYNC_SETTLED = 1 ]; then
    note "deploy done at $(short HEAD)${SYNC_OUTCOME:+; sync first run $SYNC_OUTCOME}"
    echo; echo "deployed $(short HEAD). Backup: $(basename "$BACKUP") (delete by hand once you no longer want to go back)."
  else
    note "deployed $(short HEAD); sync first run $SYNC_OUTCOME"
    echo; echo "deployed $(short HEAD), gate checked, BUT the sync agent's first run is not known to have finished: $SYNC_OUTCOME. Backup: $(basename "$BACKUP")."
    exit 3
  fi
}

# The end of a rollback whose old release answers its check: it is finished only when the sync agent
# that was loaded is listed as loaded again (phase `rollback-reload` until then). 0: finished.
finish_rollback() {
  if [ "$SYNC_WAS_LOADED" = 1 ]; then
    load_sync || {
      echo "THE SYNC AGENT IS NOT CONFIRMED LOADED: the rollback is not finished (run again with --resume, or bootstrap it by hand: launchctl bootstrap $D $LA/$SYNC.plist, and then run with --resume)"
      note "rolled back to $(short "$OLD"), check pass; sync agent NOT confirmed loaded"
      return 1
    }
    echo "sync agent loaded again"
  fi
  SERVICES_DOWN=0
  note "rolled back to $(short "$OLD"), check pass"
  rm -f "$MARK"
}

# A run with --resume after `reload` or `rollback-reload`: everything else is done, so only the
# sync agent is brought back, and success is reported only once it is.
resume_reload() { # $1 the phase
  local at
  OLD=$(markval old); NEW=$(markval new); BACKUP=$(markval backup)
  SYNC_WAS_LOADED=$(markval sync_was_loaded)
  SYNC_RUNS=$(markval sync_runs); [ -n "$SYNC_RUNS" ] || SYNC_RUNS=$(runs)
  SERVICES_DOWN=1
  [ -z "$TARGET" ] || die "the unfinished $1 takes no other target: run --resume alone"
  [ -z "$PENDING" ] || die "a temporary check token is not confirmed revoked (labels: $PENDING): revoke it, then run --resume again"
  at=$NEW; [ "$1" = rollback-reload ] && at=$OLD
  [ "$(git -C "$R" rev-parse HEAD)" = "$at" ] || die "the checkout is not at $(short "$at") any more: $MARK is of an earlier run"
  listening || die "the gate is not listening on port $PORT any more: start it, then run --resume again"
  echo "resuming: the gate answered its check; only the sync agent is not confirmed loaded again"
  if [ "$1" = reload ]; then
    finish_deploy
    exit 0
  fi
  finish_rollback || exit 1
  [ ! -e "$GLOVEBOX_DB.migrated" ] || echo "delete $(basename "$GLOVEBOX_DB").migrated by hand once the old release is confirmed healthy (it holds the same secrets)"
  echo "rolled back to $(short "$OLD"): the release is NOT deployed"
  exit 1
}

# --- before anything is touched -----------------------------------------------------------------

case "$URL" in
  http://?* | https://?*) ;;
  *) echo "the production URL is missing: --url URL or GLOVEBOX_PROD_URL" >&2; usage 2 ;;
esac
case "$HOME" in *[\&\|\<\\]*) die "the home directory has a character that sed does not escape for XML" ;; esac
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
DB_READY=1
SYNC_INSTALLED=0; [ -f "$LA/$SYNC.plist" ] && SYNC_INSTALLED=1
SYNC_WAS_LOADED=0; [ $SYNC_INSTALLED = 1 ] && loaded $SYNC && SYNC_WAS_LOADED=1
if [ -n "$PENDING" ]; then
  echo "an earlier run left a temporary check token to revoke"
  revoke_check_token || true  # a virtualenv that is not whole cannot say: it is tried again below and at the check
fi

step "1 what is deployed, what would be"
DIRTY=$(git -C "$R" status --porcelain) || die "git status failed"
[ -z "$DIRTY" ] || die "the checkout has local changes or files of its own (git status)"
git -C "$R" fetch -q origin || die "git fetch failed"
# A checkout at the target is a deployed one only if no deployment was left unfinished: after a
# failed install the target is checked out, the gate is stopped and the virtualenv is not whole.
RESUMING=0
if [ -f "$MARK" ]; then
  case "$(markval phase)" in
    stopped)
      echo "an earlier attempt stopped the services and went no further; the old release is still checked out: starting again"
      [ $SYNC_WAS_LOADED = 1 ] || SYNC_WAS_LOADED=$(markval sync_was_loaded)  # loaded by hand since: still loaded
      ;;
    building)
      [ $RESUME = 1 ] || die "an earlier deployment of $(markval new | cut -c1-7) (from $(markval old | cut -c1-7)) did not finish: the gate may be stopped and the virtualenv incomplete; backup $(basename "$(markval backup)"). Run again with --resume to go on from the backup, or roll back by hand (Rolling back in docs/environments.md) and delete $MARK"
      RESUMING=1
      ;;
    reload)
      [ $RESUME = 1 ] || die "an earlier deployment of $(markval new | cut -c1-7) (from $(markval old | cut -c1-7)) passed its check, but the sync agent that it stopped is not confirmed loaded again, so it did not finish. Run again with --resume to load it (or bootstrap it by hand, launchctl bootstrap $D $LA/$SYNC.plist, and then run with --resume)"
      resume_reload reload
      ;;
    rollback-reload)
      [ $RESUME = 1 ] || die "an earlier rollback to $(markval old | cut -c1-7) answered its check, but the sync agent that it stopped is not confirmed loaded again, so it did not finish. Run again with --resume to load it (or bootstrap it by hand, launchctl bootstrap $D $LA/$SYNC.plist, and then run with --resume)"
      resume_reload rollback-reload
      ;;
    *) die "an earlier rollback did not finish: finish it by hand (Rolling back in docs/environments.md)$([ "$(markval sync_was_loaded)" = 1 ] && echo ", which includes loading the sync agent again (it was loaded when the deployment began: launchctl bootstrap $D $LA/$SYNC.plist)"), then delete $MARK" ;;
  esac
elif [ $RESUME = 1 ]; then
  die "nothing to resume: no deployment was left unfinished"
fi
if [ $RESUMING = 1 ]; then
  OLD=$(markval old); NEW=$(markval new); BACKUP=$(markval backup)
  [ $SYNC_WAS_LOADED = 1 ] || SYNC_WAS_LOADED=$(markval sync_was_loaded)
  RENDERED_GATE=$(markval rendered_gate); RENDERED_SYNC=$(markval rendered_sync)
  [ -z "$TARGET" ] || [ "$(git -C "$R" rev-parse --verify -q "$TARGET^{commit}")" = "$NEW" ] \
    || die "the unfinished deployment is of $(short "$NEW"): resume it without another target"
  echo "resuming the unfinished deployment of $(short "$NEW")"
else
  OLD=$(git -C "$R" rev-parse HEAD)
  NEW=$(git -C "$R" rev-parse --verify -q "${TARGET:-origin/main}^{commit}") || die "unknown commit ${TARGET:-origin/main}"
fi
echo "deployed: $(git -C "$R" log --oneline -1 "$OLD" | cut -c1-70)"
echo "target:   $(git -C "$R" log --oneline -1 "$NEW" | cut -c1-70)"
if [ "$OLD" = "$NEW" ]; then
  [ ! -f "$MARK" ] || die "the target is checked out, but an earlier attempt stopped the services and did not finish: the gate may be stopped (start it by hand, launchctl bootstrap $D $LA/$GATE.plist, and the sync agent if it was loaded), then delete $MARK"
  [ -z "$PENDING" ] || die "nothing to deploy, but a temporary check token is not confirmed revoked (labels: $PENDING): revoke it, then run again"
  echo "already deployed - nothing to do"; exit 0
fi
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
[ $RESUMING = 1 ] || mark stopped
stop_services || die "shutdown is not confirmed; no backup was taken"
echo "gate stopped: yes; sync agent stopped: $([ $SYNC_INSTALLED = 1 ] && echo yes || echo 'not installed'); nothing listens on the port: yes"

step "4 backup (old release still checked out)"
if [ $RESUMING = 1 ]; then
  # the backup of the deployment that stopped: the live file may be migrated, or written to, since,
  # so the schema to go back to is the backup's, which is what the old release had
  [ -f "$BACKUP" ] || die "the backup of the unfinished deployment, $(basename "$BACKUP"), is gone"
  S0=$(schema "$BACKUP")
else
  install -d -m 700 "$BACKUPS" || die "no backup directory"
  # one that is there (an earlier try of the same second) is never overwritten
  BACKUP=$BACKUPS/gate-$(date +%Y%m%dT%H%M%S)-before-$(short "$NEW")
  n=1; stem=$BACKUP; BACKUP=$stem.db
  while [ -e "$BACKUP" ]; do n=$((n + 1)); BACKUP=$stem-$n.db; done
  sqlite3 "$GLOVEBOX_DB" ".timeout 10000" ".backup '$BACKUP'" || die "backup failed"
  chmod 600 "$BACKUP" || die "backup failed"
  echo "$OLD" > "$BACKUP.commit"
  S0=$(schema "$GLOVEBOX_DB")
fi
# what the live file holds with the services stopped: the release's start is compared with it
CSTART=$(counts "$GLOVEBOX_DB")
IC=$(sqlite3 "$BACKUP" "pragma integrity_check")
CB=$(counts "$BACKUP")
MODE_OK=NO; [ "$(mode_of "$BACKUP")" = "-rw-------" ] && MODE_OK=yes
if [ $RESUMING = 1 ]; then
  echo "backup: mode 600: $MODE_OK, integrity $IC, counts labels/accounts/tokens $CB (resumed: the live file is not compared with it)"
else
  echo "backup: mode 600: $MODE_OK, integrity $IC, counts labels/accounts/tokens $CB, equal to the live ones: $([ "$CB" = "$CSTART" ] && echo yes || echo NO)"
fi
[ $MODE_OK = yes ] || die "backup mode is not 600"
[ "$IC" = ok ] || die "backup integrity check failed"
[ -n "$CB" ] || die "the backup's counts could not be read"
[ $RESUMING = 1 ] || [ "$CB" = "$CSTART" ] || die "backup counts differ from the live database"
[ -n "$S0" ] || die "the schema to go back to could not be read"
[ "$(cat "$BACKUP.commit")" = "$OLD" ] || die "backup commit file does not hold the deployed commit"
note "backup $(basename "$BACKUP")"
mark building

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
  # a resumed deployment may have rendered before: the copy beside is then the old plist, kept
  if [ $GATE_TPL = 1 ]; then
    f=$LA/$GATE.plist
    if [ $RENDERED_GATE = 0 ]; then
      cp -p "$f" "$f.before-deploy" || return 1
      RENDERED_GATE=1; mark building
    fi
    fill "$R/deploy/launchd/$GATE.plist" "$f" -e "s|@REPO@|$R|g" -e "s|@HOME@|$HOME|g" -e "s|@SECRETS@|$ENVFILE|g" || return 1
  fi
  if [ $SYNC_INSTALLED = 1 ] && [ $SYNC_TPL = 1 ]; then
    f=$LA/$SYNC.plist
    if [ $RENDERED_SYNC = 1 ]; then cfg=$(/usr/bin/python3 -c "$PLIST_ARG" "$f.before-deploy"); else cfg=$(/usr/bin/python3 -c "$PLIST_ARG" "$f"); fi
    [ -n "$cfg" ] || return 1
    case "$cfg" in *[\&\|\<\\]*) return 1 ;; esac
    if [ $RENDERED_SYNC = 0 ]; then
      cp -p "$f" "$f.before-deploy" || return 1
      RENDERED_SYNC=1; mark building
    fi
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
  local acct tok rc label before
  acct=$(gb account list | head -1 | cut -f1)
  [ -n "$acct" ] || { echo "no account to issue a check token for"; return 1; }
  label=deploy-check-$(date +%H%M%S)-$$-$RANDOM
  # the label is on disk before the token exists: a kill after the issue still leaves it to revoke
  before=$PENDING
  PENDING="$PENDING $label"; PENDING=${PENDING# }
  pending_save || { PENDING=$before; echo "could not record the check token's label: none was issued"; return 1; }
  tok=$(gb token issue --account "$acct" --operation list_accounts --label "$label" 2>/dev/null)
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
  mark rollback
  # a check token of the new release that is still active is revoked now, by the release that
  # issued it, in the file it is in; whatever remains is tried again after the rollback and at exit
  revoke_check_token || true
  stop_services || die "shutdown is not confirmed; nothing was rolled back"
  echo "services stopped: yes"
  build "$OLD" || die "the old release did not build; the database is untouched and the services stay stopped"
  echo "old commit checked out and virtualenv rebuilt: yes"
  if [ $RENDERED_GATE = 1 ]; then cp -p "$LA/$GATE.plist.before-deploy" "$LA/$GATE.plist" || die "the old gate plist could not be put back"; fi
  if [ $RENDERED_SYNC = 1 ]; then cp -p "$LA/$SYNC.plist.before-deploy" "$LA/$SYNC.plist" || die "the old sync plist could not be put back"; fi
  # the backup goes back only if the schema is not the old one's
  if [ "$(schema "$GLOVEBOX_DB")" != "$S0" ]; then
    echo "the database was migrated: restoring the backup (the migrated file is kept beside it)"
    [ "$(sqlite3 "$BACKUP" "pragma integrity_check")" = ok ] && [ "$(counts "$BACKUP")" = "$CB" ] \
      || die "the backup no longer verifies; nothing was restored"
    [ ! -e "$GLOVEBOX_DB.migrated" ] || die "$(basename "$GLOVEBOX_DB").migrated of an earlier rollback is still there (it holds secrets) and is not overwritten: nothing was restored; move or delete it, then restore by hand (Rolling back, step 3 in docs/environments.md)"
    mv "$GLOVEBOX_DB" "$GLOVEBOX_DB.migrated" || die "the migrated file could not be put aside"
    if [ -e "$GLOVEBOX_DB-journal" ]; then
      mv "$GLOVEBOX_DB-journal" "$GLOVEBOX_DB.migrated-journal" || die "the journal could not be put aside"
    fi
    cp "$BACKUP" "$GLOVEBOX_DB" && chmod 600 "$GLOVEBOX_DB" || die "the backup could not be put back; the migrated file is $GLOVEBOX_DB.migrated"
    [ "$(counts "$GLOVEBOX_DB")" = "$CB" ] || die "the restored counts are not the backup's: the gate is not started; the migrated file is $GLOVEBOX_DB.migrated"
    echo "restored counts equal to the backup's: yes"
    echo "note: labels, tokens or handles written since the backup are not in it"
    if [ -n "$PENDING" ]; then
      echo "WARNING: a check token is still active in $(basename "$GLOVEBOX_DB").migrated (labels: $PENDING): delete that file"
      # the live file no longer holds it, so a listing of it can no longer confirm anything: the log
      # keeps the labels, and the kept file is what has to go
      note "check token not confirmed revoked, in $(basename "$GLOVEBOX_DB").migrated: $PENDING"
      PENDING=; pending_save
    fi
    note "database restored from $(basename "$BACKUP")"
  else
    echo "the database was not migrated: it stays as it is"
  fi
  if start_gate && check; then
    echo "old release answers: yes"
    # the mark says what is left: only the sync agent, if it was loaded when the deployment began
    [ "$SYNC_WAS_LOADED" != 1 ] || mark rollback-reload
    finish_rollback || true  # the exit status below is 1 either way; the mark is what says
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
[ -z "$PENDING" ] || revoke_check_token || true  # the virtualenv is whole now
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
echo "counts labels/accounts/tokens equal to before: $([ "$CN" = "$CSTART" ] && echo yes || echo NO)"
if [ "$CN" != "$CSTART" ]; then
  # the rollback restores the backup only after a schema change; counts that differ with the same
  # schema are not that, so nothing is replaced: the operator looks at the live file first
  [ "$S1" != "$S0" ] || die "the counts are not what they were before the release, and the schema is the same, so nothing is restored: the gate runs the new release on the live database; look at it (backup $(basename "$BACKUP") is untouched)"
  failed "the counts are not what they were before the release"
fi
if check; then
  echo "check: pass"; note "check pass"
else
  failed "check failed"
fi
[ -z "$PENDING" ] || die "a temporary check token of this or an earlier run is not confirmed revoked (labels: $PENDING): the deployment is not reported done; revoke it, then run again"
# The gate answers. The deployment is not finished while the sync agent, if it was loaded when it
# began, is not confirmed loaded again: its mark stays until it is (finish_deploy).
if [ "$SYNC_WAS_LOADED" = 1 ]; then
  SYNC_RUNS=$(runs)  # the first run is the first one after this count
  mark reload
else
  SERVICES_DOWN=0
  rm -f "$MARK"
fi
finish_deploy
