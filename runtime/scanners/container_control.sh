#!/bin/sh
# Private library for reviewed coordinator integration. Never eval generated data.
# No Docker command is executed by sourcing this file.

host_path_check() {
    cr=$(printf '\r')
    case "$1" in *"$cr"*) return 3;; esac
    case "$1" in
        /*) ;; *) return 3;;
    esac
    case "$1" in
        /|*/|*//*|*/./*|*/../*|*/.|*/..|*','*|*'$'*|*'
'*|*'
'*|*'	'*) return 3;;
    esac
    python3 -I -B -c '
import os, stat, sys
prefix = ""
for component in sys.argv[1][1:].split("/"):
    prefix += "/" + component
    if stat.S_ISLNK(os.lstat(prefix).st_mode):
        sys.exit(3)
' "$1" || return 3
}

control_regular_file() {
    python3 -I -B -c '
import os, stat, sys
sys.exit(not stat.S_ISREG(os.lstat(sys.argv[1]).st_mode))
' "$1"
}

# Only a genuinely absent, not-yet-created download has a zero-size sample.
CONTROL_CACHE_SAMPLE='
import os, stat, sys
path = sys.argv[1]
try:
    mode = os.lstat(path).st_mode
except FileNotFoundError:
    print("0")
else:
    if not stat.S_ISDIR(mode):
        sys.exit(2)
    os.execlp("du", "du", "-sk", path)
'

control_timer() {
    sleeper=
    trap '[ -z "$sleeper" ] || { kill "$sleeper" 2>/dev/null || :; wait "$sleeper" 2>/dev/null || :; }; exit 0' TERM INT HUP
    printf 'ready\n' > "$2.tmp" || exit 2
    sleep "$1" & sleeper=$!
    mv -f "$2.tmp" "$2" || { control_stop_timer "$sleeper"; exit 2; }
    # A sleeper error also expires the deadline. The cancellation trap exits separately.
    wait "$sleeper" || :
    kill -TERM "$CONTROL_OWNER"
}

control_start_timer() {
    CONTROL_TIMER_SEQUENCE=$((CONTROL_TIMER_SEQUENCE + 1))
    ready=$CONTROL_WORK/timer-$CONTROL_TIMER_SEQUENCE.ready
    control_timer "$1" "$ready" >/dev/null 2>&1 &
    CONTROL_NEW_TIMER=$!
    count=0
    while kill -0 "$CONTROL_NEW_TIMER" 2>/dev/null; do
        if cmp -s "$ready" - <<EOF
ready
EOF
        then
            kill -0 "$CONTROL_NEW_TIMER" 2>/dev/null && return 0
            break
        fi
        count=$((count+1)); [ "$count" -lt 100 ] || break
        sleep 0.05 || break
    done
    control_stop_timer "$CONTROL_NEW_TIMER"
    CONTROL_NEW_TIMER=
    return 2
}

# Call only after explicit work directory ownership/bootstrap checks.
control_init() {
    CONTROL_WORK=$1
    CONTROL_OWNER=$$
    CONTROL_CHILD=
    CONTROL_TIMER_SEQUENCE=0
    CONTROL_TIMER=
    CONTROL_CLEAN_TIMER=
    CONTROL_SEQUENCE=0
    CONTROL_EXPIRED=0
    CONTROL_SHUTTING_DOWN=0
    CONTROL_FAILURE=0
    CONTROL_DISK_TIMER=
    # Intents exist before create; caller appends validated exact generated names only.
    : > "$CONTROL_WORK/container-intents" || return 2
    printf '%s\n' UNKNOWN > "$CONTROL_WORK/cleanup-state" || return 2
    trap 'CONTROL_EXPIRED=1; control_shutdown; printf "%s\n" 2 > "$CONTROL_WORK/entrypoint.exit"; exit 2' INT TERM HUP
    control_start_timer 600 || return 2
    CONTROL_TIMER=$CONTROL_NEW_TIMER
}

control_call() {
    CONTROL_SEQUENCE=$((CONTROL_SEQUENCE + 1))
    CONTROL_OUT=$CONTROL_WORK/command-$CONTROL_SEQUENCE.stdout
    CONTROL_ERR=$CONTROL_WORK/command-$CONTROL_SEQUENCE.stderr
    # POSIX unit is512 bytes; platforms using1024 still stay <=1MiB. Capability test required.
    (ulimit -f 1024 || exit 3; exec "$@") >"$CONTROL_OUT" 2>"$CONTROL_ERR" &
    CONTROL_CHILD=$!
    if wait "$CONTROL_CHILD"; then CONTROL_RC=0; else CONTROL_RC=$?; fi
    CONTROL_CHILD=
    printf '%s\n' "$CONTROL_RC" > "$CONTROL_WORK/command-$CONTROL_SEQUENCE.exit" || return 2
    [ "$CONTROL_EXPIRED" -eq 0 ] || [ "${CONTROL_SHUTTING_DOWN:-0}" -eq 1 ] || return 2
    return "$CONTROL_RC"
}

control_stop_timer() {
    [ -z "$1" ] || { kill "$1" 2>/dev/null || :; wait "$1" 2>/dev/null || :; }
}

control_shutdown() {
    [ "$CONTROL_SHUTTING_DOWN" -eq 0 ] || return 2
    CONTROL_SHUTTING_DOWN=1
    # Start shared cleanup deadline before any child wait or daemon operation.
    trap 'printf "%s\n" UNKNOWN > "$CONTROL_WORK/cleanup-state"; for owned_pid in "$CONTROL_CHILD" "$CONTROL_TIMER" "$CONTROL_DISK_TIMER"; do [ -z "$owned_pid" ] || kill -KILL "$owned_pid" 2>/dev/null || :; done; exit 2' TERM INT HUP
    if ! control_start_timer 15; then
        control_stop_timer "$CONTROL_TIMER"
        control_stop_timer "$CONTROL_DISK_TIMER"
        return 2
    fi
    CONTROL_CLEAN_TIMER=$CONTROL_NEW_TIMER
    control_stop_timer "$CONTROL_TIMER"
    control_stop_timer "$CONTROL_DISK_TIMER"
    if [ -n "$CONTROL_CHILD" ]; then
        kill "$CONTROL_CHILD" 2>/dev/null || :
        wait "$CONTROL_CHILD" 2>/dev/null || :
        CONTROL_CHILD=
    fi
    if cleanup_exact_intents; then
        printf '%s\n' CONFIRMED > "$CONTROL_WORK/cleanup-state" || CONTROL_FAILURE=2
    else
        CONTROL_FAILURE=2
        printf '%s\n' UNKNOWN > "$CONTROL_WORK/cleanup-state" || :
    fi
    control_stop_timer "$CONTROL_CLEAN_TIMER"
    trap - INT TERM HUP
    [ "$CONTROL_EXPIRED" -eq 0 ] && [ "$CONTROL_FAILURE" -eq 0 ]
}

classification_exit() {
    # Only called after independent verify-result helper exited0.
    receipt=$1/classification-verified.txt
    control_regular_file "$receipt" || return 2
    verified=$(cat "$receipt") || return 2
    case "$verified" in "$2|0") CLASSIFIED_RC=0;; "$2|1") CLASSIFIED_RC=1;; "$2|2") CLASSIFIED_RC=2;; *) return 2;; esac
    [ "$CLASSIFIED_RC" = "$3" ] || return 2
}
