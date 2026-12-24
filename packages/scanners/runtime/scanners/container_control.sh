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

# Use the same typed JSON validation as the socket-free helper.
control_inspect() {
    python3 -I -B -c '
import sys
import json
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from scanner import (bounded_bytes, image_inspect, inspect_terminal, load_manifest, need, read_inspect, read_json,
                     strict_json, verify_container, verify_start_receipt)

mode, *args = sys.argv[2:]
if mode == "image":
    path, pin, image_id = args
    image_inspect(read_inspect(path), pin, "linux/amd64", image_id=image_id)
elif mode == "helper":
    path, binds, env, cid, name, token, pin, image_id, user, command = args
    volumes = []
    for line in binds.splitlines():
        source, target, rw = line.rsplit("|", 2)
        need(rw in ("true", "false"), "invalid expected mount access")
        volumes.append(dict(source=source, target=target, read_only=rw == "false"))
    service = dict(image=pin, user=user, entrypoint=["python3"], command=strict_json(command),
                   environment=dict(line.split("=", 1) for line in env.splitlines()),
                   volumes=volumes)
    obj = verify_container(read_inspect(path), service, image_id, path_identity=str,
                           route="helper", cid=cid, name=name, owner=token, log=True)
    print(obj["Id"])
elif mode in ("registry-pin", "registry-image", "registry-created", "registry-terminal", "registry-digest"):
    from scanner import CRANE_PLATFORM, MANIFEST_BYTES, registry_reader, registry_service
    if mode == "registry-digest":
        from hashlib import sha256
        path, = args
        raw = bounded_bytes(path, MANIFEST_BYTES)
        print(sha256(raw).hexdigest())
    elif mode == "registry-terminal":
        path, cid, name, owner = args
        print(inspect_terminal(read_inspect(path), cid, name=name, owner=owner))
    else:
        manifest = load_manifest()
        pin = registry_reader(manifest)
        if mode == "registry-pin":
            print(pin)
        elif mode == "registry-image":
            path, = args
            obj = read_inspect(path)
            image_id = image_inspect(obj, pin, CRANE_PLATFORM)
            need(obj["RepoDigests"] == [pin], "registry reader RepoDigests drift")
            print(image_id)
        else:
            path, reference, cid, name, owner, image_id, user = args
            verify_container(read_inspect(path), registry_service(manifest, reference, user),
                             image_id, route="registry", cid=cid, name=name, owner=owner, log=True)
elif mode == "compose":
    from container_helper import compose_document
    path, work, config, token = args
    observed = json.dumps(read_json(path), sort_keys=True)
    expected = json.dumps(compose_document(load_manifest(), work, read_json(config), token), sort_keys=True)
    need(observed == expected, "Compose document disagrees with run intents or reviewed config")
    print(observed)
elif mode == "engine-pin":
    name, = args
    print(load_manifest()["engines"][name]["image"])
elif mode == "target-image":
    path, pin = args
    print(image_inspect(read_inspect(path), pin, "linux/amd64"))
elif mode == "digest":
    from hashlib import sha256
    path, = args
    print(sha256(bounded_bytes(path)).hexdigest())
elif mode == "terminal":
    path, cid, owner = args
    print(inspect_terminal(read_inspect(path), cid, owner=owner))
elif mode in ("verify", "update-verify"):
    work, = args
    print(" ".join(verify_start_receipt(Path(work), updater=mode == "update-verify")))
else:
    sys.exit(3)
' "$@"
}

control_helper_isolation() {
    factory=$1; shift
    control_inspect "$factory" helper "$@"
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
    CONTROL_CAPTURE=
    CONTROL_PROOF_FILE=
    # Intents exist before create; caller appends validated exact generated names only.
    : > "$CONTROL_WORK/container-intents" || return 2
    printf '%s\n' UNKNOWN > "$CONTROL_WORK/cleanup-state" || return 2
    trap 'CONTROL_EXPIRED=1; control_shutdown; printf "%s\n" 2 > "$CONTROL_WORK/entrypoint.exit"; exit 2' INT TERM HUP
    control_start_timer "${CONTROL_SECONDS:-600}" || return 2
    CONTROL_TIMER=$CONTROL_NEW_TIMER
}

control_call() {
    CONTROL_SEQUENCE=$((CONTROL_SEQUENCE + 1))
    CONTROL_OUT=${CONTROL_CAPTURE:-"$CONTROL_WORK/command-$CONTROL_SEQUENCE.stdout"}
    CONTROL_ERR=$CONTROL_WORK/command-$CONTROL_SEQUENCE.stderr
    # POSIX unit is512 bytes; platforms using1024 still stay <=1MiB. Capability test required.
    {
        (ulimit -f 1024 || exit 3; exec "$@") <&3 >"$CONTROL_OUT" 2>"$CONTROL_ERR" 3<&- &
    } 3<&0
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
    CONTROL_CAPTURE=
    # Start shared cleanup deadline before any child wait or daemon operation.
    trap 'printf "%s\n" UNKNOWN > "$CONTROL_WORK/cleanup-state"; [ -z "$CONTROL_PROOF_FILE" ] || rm -f "$CONTROL_PROOF_FILE"; for owned_pid in "$CONTROL_CHILD" "$CONTROL_TIMER" "$CONTROL_DISK_TIMER"; do [ -z "$owned_pid" ] || kill -KILL "$owned_pid" 2>/dev/null || :; done; exit 2' TERM INT HUP
    if ! control_start_timer 15; then
        control_stop_timer "$CONTROL_TIMER"
        control_stop_timer "$CONTROL_DISK_TIMER"
        [ -z "$CONTROL_PROOF_FILE" ] || rm -f "$CONTROL_PROOF_FILE"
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
    [ -z "$CONTROL_PROOF_FILE" ] || { rm -f "$CONTROL_PROOF_FILE" || CONTROL_FAILURE=2; }
    if cleanup_exact_intents && [ "${KEEP_UNKNOWN:-0}" -eq 0 ]; then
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
