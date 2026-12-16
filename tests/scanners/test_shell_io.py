"""Exercise shell I/O failures offline with the real functions and a recording Docker stub."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock, patch

from test_security_scan import Fixture, RUNTIME, TOKEN, h, r, registry_bytes


def section(start, end):
    source = (RUNTIME / 'scan.sh').read_text()
    index = source.index(start)
    return source[index:source.index(end, index)]


SETUP = '''
set -u
. "$1"
WORK=$2; TOKEN=$3; FAULT=$4
PROJECT=factory-scan-$(printf %.32s "$TOKEN")
export WORK TOKEN PROJECT FAULT
'''
INTENTS = section('CONTAINER_INTENTS=', 'control_init "$WORK" || exit 2')
FINISH = section('finish() {', 'image_check() {')
DISK_MONITOR = section('# Soft disk polling.', 'finish() {')
RECORD_ENGINES = '''
append_intent "$PROJECT-semgrep" || exit 99
append_intent "$PROJECT-trivy" || exit 99
'''
DOCKER = r'''#!/bin/sh
printf '%s\n' "$*" >> "$WORK/docker-calls"
case "$1" in
    ps)
        if [ "$FAULT" = slow-cleanup ]; then exec sleep 16; fi
        case "$5" in
            *-semgrep\$)
                if [ "$FAULT" = initial-newline ]; then
                    printf '\n'
                elif [ ! -e "$WORK/removed" ] && [ "$FAULT" != absent ]; then
                    printf '%s\n' aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
                elif [ "$FAULT" = final-nonempty ]; then
                    printf '\n'
                fi;;
        esac;;
    inspect)
        if [ "$2" = --format ]; then
            name="$PROJECT-semgrep"
            if [ "$FAULT" = wrong-cleanup-name ]; then name="$PROJECT-unlisted"; fi
            printf '%s|/%s|%s\n' "$4" "$name" "$TOKEN"
        else
            printf '[]\n'
        fi;;
    stop) ;;
    rm) : > "$WORK/removed";;
    *) exit 99;;
esac
'''
MOVE = r'''#!/bin/sh
case "$FAULT:$3" in
    timer-rename:*/timer-2.ready)
        : > "$WORK/fault-fired"
        exit 1;;
    invalid-timer:*/timer-2.ready)
        printf 'ready\nextra\n' > "$2" || exit 1;;
esac
exec /bin/mv "$@"
'''
CLEANUP_FAULTS = r'''
cat() {
    case "$FAULT:$1" in
        receipt-read:*/cleanup-state)
            command cat "$1"
            return 1;;
    esac
    if [ "$1" = "${CONTROL_OUT-}" ]; then
        case "$FAULT:$(tail -n 1 "$WORK/docker-calls")" in
            initial-id:ps*semgrep*|initial-id-with-bytes:ps*semgrep*)
                [ -s "$1" ] || return 99
                : > "$WORK/fault-fired"
                if [ "$FAULT" = initial-id-with-bytes ]; then command cat "$1"; fi
                return 1;;
            owner-read:inspect*Config.Labels*)
                : > "$WORK/fault-fired"
                command cat "$1"
                return 1;;
        esac
    fi
    command cat "$@"
}
cmp() {
    if [ "$FAULT" = read-error ] && [ "$2" = "$WORK/container-intents" ]; then
        : > "$WORK/fault-fired"
        return 2
    fi
    if [ "$2" = "${CONTROL_OUT-}" ]; then
        case "$FAULT:$(tail -n 1 "$WORK/docker-calls")" in
            initial-compare:ps*semgrep*)
                if [ ! -e "$WORK/removed" ]; then
                    : > "$WORK/fault-fired"
                    return 2
                fi;;
            final-id:ps*semgrep*)
                if [ -e "$WORK/removed" ]; then
                    : > "$WORK/fault-fired"
                    return 2
                fi;;
        esac
    fi
    command cmp "$@" || return "$?"
    if [ "$FAULT" = dead-timer ] && [ "$2" = "$WORK/timer-2.ready" ]; then
        verified_timer=$CONTROL_NEW_TIMER
    fi
}
kill() {
    if [ "$1" = -0 ] && [ "$2" = "${verified_timer-}" ]; then
        : > "$WORK/fault-fired"
        return 1
    fi
    command kill "$@"
}
printf() {
    if [ "${CONTROL_TIMER_SEQUENCE-}" = 2 ] && [ "$1" = 'ready\n' ]; then
        case "$FAULT" in
            partial-timer) command printf r; return 1;;
            complete-timer) command printf "$@"; return 1;;
        esac
    fi
    command printf "$@"
}
case "$FAULT" in
    unreadable) chmod 000 "$WORK/container-intents";;
    partial) printf '%s\n%s' "$PROJECT-semgrep" "$PROJECT-triv" > "$WORK/container-intents";;
    short) printf '%s\n' "$PROJECT-semgrep" > "$WORK/container-intents";;
    empty) : > "$WORK/container-intents";;
    nonregular) rm "$WORK/container-intents"; ln -s /dev/null "$WORK/container-intents";;
esac
finish 0
'''


class ShellIOTests(Fixture):
    def run_shell(self, work, fault, body):
        bin_dir = self.root / 'shell-bin'
        bin_dir.mkdir(exist_ok=True)
        for name, script in [('docker', DOCKER), ('mv', MOVE)]:
            executable = bin_dir / name
            executable.write_text(script)
            executable.chmod(0o700)
        return subprocess.run(
            ['sh', '-c', SETUP + INTENTS + FINISH + body, 'sh',
             str(RUNTIME / 'container_control.sh'), str(work), TOKEN, fault],
            env=dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH']),
            capture_output=True, text=True, timeout=25)

    def check_cleanup(self, fault, expected=2):
        self.snapshot(activate=True)
        clean_child = self.scan_engine()
        shell_work = []
        results = []

        def run(mode, config, work, runtime, home):
            completion = clean_child(mode, config, work, runtime, home)
            (work / 'result.json').unlink()
            shell_work.append(work)
            run = self.run_shell(work, fault, 'control_init "$WORK" || exit 98\n'
                                 + RECORD_ENGINES + CLEANUP_FAULTS)
            self.assertEqual(run.returncode, expected, run.stderr)
            if fault != 'slow-cleanup':
                results.append(json.loads((work / 'result.json').read_text()))
            if fault in ('initial-id', 'initial-id-with-bytes', 'initial-compare', 'final-id', 'owner-read',
                         'read-error', 'timer-rename', 'dead-timer'):
                self.assertTrue((work / 'fault-fired').is_file(), run.stderr)
            if fault == 'unreadable':
                # Retry also checks the persisted UNKNOWN marker after read access returns.
                (work / 'container-intents').chmod(0o600)
            return completion if run.returncode == 0 else run.returncode

        self.assertEqual(self.scan(Mock(side_effect=run)), expected)
        if fault != 'slow-cleanup':
            self.assertEqual(results[0]['cleanup'], 'CONFIRMED' if expected == 0 else 'UNKNOWN')
        work, = shell_work
        self.assertEqual(work.exists(), expected != 0)
        retry = self.scan_engine()
        if fault == 'receipt-read':
            self.assertEqual((work / 'cleanup-state').read_bytes(), b'CONFIRMED\n')
            self.assertEqual(self.scan(retry), 3)
            retry.assert_not_called()
            self.assertIn('label=ai-factory.run=' + TOKEN, (work / 'docker-calls').read_text())
            work.parent.rename(self.private_home / ('reconciled-' + work.parent.name))
            self.assertEqual(self.scan(retry), 0)
            retry.assert_called_once()
        else:
            self.assertEqual(self.scan(retry), 0 if expected == 0 else 3)
            self.assertEqual(retry.call_count, int(expected == 0))
        if expected and fault != 'receipt-read':
            self.assertEqual((work / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
        return work

    def test_both_absent_confirmed(self):
        self.check_cleanup('absent', 0)

    def test_failed_read_of_nonempty_id(self):
        self.check_cleanup('initial-id')

    def test_failed_id_read_even_with_matching_output(self):
        self.check_cleanup('initial-id-with-bytes')

    def test_failed_initial_absence_comparison(self):
        self.check_cleanup('initial-compare')

    def test_failed_post_removal_id_read(self):
        self.check_cleanup('final-id')

    def test_post_removal_output_must_be_empty(self):
        self.check_cleanup('final-nonempty')

    def test_initial_output_with_only_newline_is_uncertain(self):
        self.check_cleanup('initial-newline')

    def test_failed_owner_read_even_with_matching_output(self):
        self.check_cleanup('owner-read')

    def test_unreadable_intents_file(self):
        if os.geteuid() == 0:
            self.skipTest('the current user bypasses file read permissions')
        self.check_cleanup('unreadable')

    def test_intent_comparison_io_failure(self):
        self.check_cleanup('read-error')

    def test_partial_final_record(self):
        self.check_cleanup('partial')

    def test_truncated_at_complete_record_boundary(self):
        self.check_cleanup('short')

    def test_truncated_to_empty(self):
        self.check_cleanup('empty')

    def test_failed_cleanup_state_read_with_confirmed_bytes(self):
        self.check_cleanup('receipt-read')

    def test_nonregular_empty_intent_file(self):
        work = self.root / 'nonregular'
        work.mkdir()
        run = self.run_shell(work, 'nonregular', 'control_init "$WORK" || exit 98\n' + CLEANUP_FAULTS)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual((work / 'cleanup-state').read_text(), 'UNKNOWN\n')

    def test_empty_intent_comparison_failure(self):
        work = self.root / 'empty-comparison'
        work.mkdir()
        run = self.run_shell(work, 'read-error', 'control_init "$WORK" || exit 98\n' + CLEANUP_FAULTS)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertTrue((work / 'fault-fired').is_file())

    def check_create(self, site, fault):
        work = self.root / (site + '-' + fault)
        work.mkdir()
        setup = '''
CONFIG=$WORK; STORE=$WORK; PROJECTION=$WORK; RULES=$WORK; PIN_FILE=$WORK
COMPOSE=$WORK/fixture-compose; FACTORY=$WORK; MODE=scan; HSEQ=0
control_inspect() { case "$2" in compose) echo '{}';; engine-pin) echo fixture-image;; esac; }
USER_SPEC=501:20; HELPER=fixture-image; COMPOSE_SHA=fixture; DB_SOURCE=fixture-db
: > "$COMPOSE"
printf 'fixture-image\n' > "$WORK/trivy-pin.txt"
control_init "$WORK" || exit 98
# Record dispatch before the stub can do any real work.
checked() {
    printf '%s\n' "$*" >> "$WORK/create-calls"
    finish 7
}
'''
        if site == 'helper':
            dispatch = section('hrun() {', '# All parameters embedded')
            if fault == 'compose-mount':
                dispatch += '\nhrun plan "$COMPOSE" /compose-bin ro\n'
            else:
                dispatch += section('    hrun plan ', '    hrun stage ')
        else:
            setup += '''
hrun() { append_intent "$PROJECT-helper-1" || exit 98; }
'''
            if site == 'engines':
                dispatch = section('    for engine in semgrep trivy; do\n        append_intent',
                                   '\n    for engine in semgrep trivy; do\n        compose_checked ps')
            else:
                dispatch = section('    pin=$(control_inspect "$FACTORY" engine-pin trivy)', '\n    read_required "$CONTROL_OUT"; updater_id=')
            setup += 'hrun earlier\n'
        setup += r'''
case "$FAULT" in
    readonly) chmod 400 "$WORK/container-intents";;
    second)
        printf() {
            if [ "${2-}" = "$PROJECT-trivy" ]; then
                : > "$WORK/fault-fired"
                return 1
            fi
            command printf "$@"
        };;
esac
'''
        run = self.run_shell(work, fault, setup + dispatch)
        prefix = 'factory-scan-' + TOKEN[:32]
        expected = [] if site == 'helper' else [prefix + '-helper-1']
        if fault == 'second':
            self.assertTrue((work / 'fault-fired').is_file())
            expected.append(prefix + '-semgrep')
        if fault == 'compose-mount':
            expected.append(prefix + '-helper-1')
            self.assertEqual(run.returncode, 3, run.stderr)
            self.assertFalse((work / 'create-calls').exists())
        elif fault == 'writable':
            expected += {'helper': [prefix + '-helper-1'], 'engines': [prefix + '-semgrep', prefix + '-trivy'],
                         'updater': ['factory-db-' + TOKEN[:32]]}[site]
            self.assertEqual(run.returncode, 7, run.stderr)
            calls = (work / 'create-calls').read_text().splitlines()
            self.assertEqual(len(calls), 1)
            if site == 'helper':
                self.assertNotIn('/compose-bin', calls[0])
                self.assertNotIn('--compose-sha', calls[0])
        else:
            self.assertIn(run.returncode, (2, 3), run.stderr)
            self.assertFalse((work / 'create-calls').exists())
        self.assertEqual((work / 'container-intents').read_text().splitlines(), expected, run.stderr)

    def test_create_controls_and_readonly_intents(self):
        for site in ('helper', 'engines', 'updater'):
            with self.subTest(site=site):
                self.check_create(site, 'writable')
                if os.geteuid() != 0:
                    self.check_create(site, 'readonly')

    def test_second_engine_intent_failure_blocks_compose(self):
        self.check_create('engines', 'second')

    def test_helper_refuses_compose_binary_mount(self):
        self.check_create('helper', 'compose-mount')

    def test_failed_intents_survive_wrapper_and_block_retry(self):
        self.snapshot(activate=True)
        prefix = 'factory-scan-' + TOKEN[:32]
        cases = [('helper', prefix + '-helper-1', []),
                 ('engines', prefix + '-semgrep', [prefix + '-helper-1']),
                 ('engines', prefix + '-trivy', [prefix + '-helper-1', prefix + '-semgrep']),
                 ('updater', 'factory-db-' + TOKEN[:32], [prefix + '-helper-1'])]
        for site, name, recorded in cases:
            for partial in ('', 'partial'):
                with self.subTest(site=site, name=name, partial=partial):
                    self.check_intent_retry(site, name, recorded, partial)

    def check_intent_retry(self, site, name, recorded, partial):
        updater = site == 'updater'
        candidate = self.snapshot(fill=b'y', digest='sha256:' + 'c' * 64)
        child = self.update_engine(candidate) if updater else self.scan_engine()
        retained = []
        lease = self.store / '.update-lease'
        lease_bytes = None

        def run(mode, config, work, runtime, home, *source):
            nonlocal lease_bytes
            child(mode, config, work, runtime, home, *source)
            (work / 'result.json').unlink()
            retained.append(work)
            if updater:
                h.acquire_lease(config, TOKEN, {'container_name': name})
                lease_bytes = (lease / 'owner.json').read_bytes()
            setup = f'''
CONFIG=$WORK; FACTORY=$WORK; COMPOSE=fixture-compose; MODE=scan; HSEQ=0
control_inspect() {{ case "$2" in compose) echo '{{}}';; engine-pin) echo fixture-image;; esac; }}
printf 'fixture-image\n' > "$WORK/trivy-pin.txt"
control_init "$WORK" || exit 98
checked() {{ : > "$WORK/unrecorded-create"; finish 7; }}
printf() {{
    if [ "${{2-}}" = '{name}' ]; then
        command printf '%s' '{partial}'
        return 1
    fi
    command printf "$@"
}}
'''
            for earlier in recorded:
                if not earlier.endswith('-semgrep'):
                    setup += f'append_intent "{earlier}" || exit 98\n'
            if site == 'helper':
                dispatch = section('hrun() {', '# All parameters embedded') + '\nhrun plan\n'
            elif site == 'engines':
                dispatch = section('    for engine in semgrep trivy; do\n        append_intent',
                                   '\n    for engine in semgrep trivy; do\n        compose_checked ps')
            else:
                setup += 'DB_SOURCE=fixture-db\n'
                dispatch = section('    pin=$(control_inspect "$FACTORY" engine-pin trivy)',
                                   '\n    read_required "$CONTROL_OUT"; updater_id=')
            shell = self.run_shell(work, 'absent', setup + dispatch)
            self.assertEqual(shell.returncode, 2, shell.stderr)
            self.assertFalse((work / 'unrecorded-create').exists())
            self.assertEqual((work / 'container-intents').read_text(),
                             ''.join(item + '\n' for item in recorded) + partial)
            calls = (work / 'docker-calls').read_text() if recorded else ''
            for earlier in recorded:
                self.assertIn('name=^/' + earlier + '$', calls)
            return shell.returncode

        def invoke(runner):
            if not updater:
                return self.scan(runner)
            with patch.object(r, 'update_db', side_effect=lambda private, manifest: update_db(
                    private, manifest, registry=Mock(return_value=registry_bytes(candidate['layer_digest'])),
                    runner=runner, runtime=self.runtime, now=self.now)), patch.object(
                    r.s, 'load_manifest', return_value=self.manifest):
                return r.main(['update-db'])

        update_db = r.update_db
        self.assertEqual(invoke(Mock(side_effect=run)), 3 if updater else 2)
        work, = retained
        self.assertEqual((work / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
        retry = Mock(return_value=0)
        self.assertEqual(invoke(retry), 3)
        retry.assert_not_called()
        if updater:
            self.assertEqual(h.check_lease(self.store, TOKEN), lease)
            self.assertEqual((lease / 'owner.json').read_bytes(), lease_bytes)
            (lease / 'owner.json').unlink()
            lease.rmdir()
        # Each independent case starts with an empty reconciliation history.
        shutil.rmtree(work.parent)

    def test_partial_timer_output_failure_cannot_start_cleanup(self):
        work = self.check_cleanup('partial-timer')
        self.assertEqual((work / 'timer-2.ready.tmp').read_bytes(), b'r')
        self.assertFalse((work / 'timer-2.ready').exists())
        self.assertFalse((work / 'docker-calls').exists())

    def test_complete_timer_output_failure_cannot_start_cleanup(self):
        work = self.check_cleanup('complete-timer')
        self.assertEqual((work / 'timer-2.ready.tmp').read_bytes(), b'ready\n')
        self.assertFalse((work / 'timer-2.ready').exists())
        self.assertFalse((work / 'docker-calls').exists())

    def test_timer_publish_failure_cannot_start_cleanup(self):
        work = self.check_cleanup('timer-rename')
        self.assertFalse((work / 'timer-2.ready').exists())
        self.assertFalse((work / 'docker-calls').exists())
        isolated = self.root / 'rename-failure'
        isolated.mkdir()
        run = self.run_shell(isolated, 'timer-rename', '''
CONTROL_OWNER=fixture
kill() {
    if [ "$1" = -TERM ]; then
        : > "$WORK/unexpected-signal"
    else
        command kill "$@"
    fi
}
(control_timer 0 "$WORK/timer-2.ready")
''')
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertFalse((isolated / 'unexpected-signal').exists())

    def test_timer_requires_exact_published_marker(self):
        work = self.check_cleanup('invalid-timer')
        self.assertEqual((work / 'timer-2.ready').read_bytes(), b'ready\nextra\n')
        self.assertFalse((work / 'docker-calls').exists())

    def test_timer_requires_liveness_after_marker_comparison(self):
        work = self.check_cleanup('dead-timer')
        self.assertEqual((work / 'timer-2.ready').read_bytes(), b'ready\n')
        self.assertFalse((work / 'docker-calls').exists())

    def test_timer_sleeper_failure_expires_deadline(self):
        work = self.root / 'sleep-failure'
        work.mkdir()
        run = self.run_shell(work, 'none', '''
CONTROL_OWNER=fixture
sleep() { return 1; }
kill() {
    [ "$1" = -TERM ] && [ "$2" = "$CONTROL_OWNER" ] || return 99
    : > "$WORK/expired"
}
(control_timer 15 "$WORK/timer-2.ready")
''')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue((work / 'expired').is_file())

    def test_cleanup_deadline_with_ready_timer(self):
        work = self.check_cleanup('slow-cleanup')
        self.assertEqual((work / 'timer-2.ready').read_bytes(), b'ready\n')
        self.assertEqual(len((work / 'docker-calls').read_text().splitlines()), 1)
        self.assertFalse((work / 'result.json').exists())

    def test_disk_poll_sleeper_failure_signals_owner(self):
        work = self.root / 'disk-sleep-failure'
        work.mkdir()
        run = self.run_shell(work, 'none', '''
CONTROL_OWNER=fixture
sleep() { [ "$1" = 2 ] && return 7; return 99; }
df() { : > "$WORK/sampled"; return 99; }
kill() {
    [ "$1" = -TERM ] && [ "$2" = "$CONTROL_OWNER" ] || return 99
    : > "$WORK/alerted"
}
''' + DISK_MONITOR + 'wait "$CONTROL_DISK_TIMER"\n')
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertTrue((work / 'alerted').is_file())
        self.assertFalse((work / 'sampled').exists())

    def test_disk_poll_cancellation_does_not_signal_owner(self):
        work = self.root / 'disk-cancel'
        work.mkdir()
        run = self.run_shell(work, 'none', '''
CONTROL_OWNER=fixture
sleep() {
    [ "$1" = 2 ] || return 99
    : > "$WORK/sleep-started"
    exec /bin/sleep 20
}
kill() {
    if [ "$2" = "$CONTROL_OWNER" ]; then
        : > "$WORK/alerted"
        return 0
    fi
    command kill "$@"
}
''' + DISK_MONITOR + '''
count=0
while [ ! -f "$WORK/sleep-started" ]; do
    count=$((count + 1))
    [ "$count" -lt 100 ] || exit 99
    /bin/sleep 0.02
done
kill -TERM "$CONTROL_DISK_TIMER" || exit 99
wait "$CONTROL_DISK_TIMER"
''')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertFalse((work / 'alerted').exists())

    def test_classification_requires_regular_receipt(self):
        work = self.root / 'receipt'
        work.mkdir()
        receipt = work / 'classification-verified.txt'
        target = work / 'target'
        target.write_text(f'{TOKEN}|0\n')
        receipt.symlink_to(target)
        body = 'classification_exit "$WORK" "$TOKEN" 0\n'
        self.assertEqual(self.run_shell(work, 'none', body).returncode, 2)
        receipt.unlink()
        target.rename(receipt)
        self.assertEqual(self.run_shell(work, 'none', body).returncode, 0)

    def test_cache_sample_distinguishes_absence_from_lookup_error(self):
        work = self.root / 'sample'
        work.mkdir()
        sample = 'python3 -I -B -c "$CONTROL_CACHE_SAMPLE"'
        absent = self.run_shell(work, 'none', sample + ' "$WORK/download"\n')
        self.assertEqual((absent.returncode, absent.stdout), (0, '0\n'))
        # A non-directory intermediate component raises ENOTDIR, not ENOENT.
        (work / 'regular').write_text('fixture')
        blocked = self.run_shell(work, 'none', sample + ' "$WORK/regular/download"\n')
        self.assertNotEqual(blocked.returncode, 0)
        self.assertEqual(blocked.stdout, '')
        dirty = work / 'download'
        dirty.mkdir()
        (dirty / 'data').write_bytes(b'x' * 4096)
        sized = self.run_shell(work, 'none', sample + ' "$WORK/download"\n')
        self.assertEqual(sized.returncode, 0, sized.stderr)
        self.assertGreater(int(sized.stdout.split()[0]), 0)
        dirty.rename(work / 'target')
        dirty.symlink_to(work / 'target', target_is_directory=True)
        self.assertNotEqual(self.run_shell(work, 'none', sample + ' "$WORK/download"\n').returncode, 0)

    def test_compose_create_uses_validated_bytes_and_refuses_renamed_or_extra_service(self):
        from test_docker_migration_regressions import h as helper

        for fault in ('control', 'renamed', 'extra'):
            with self.subTest(fault=fault):
                work = self.root / ('compose-' + fault)
                work.mkdir()
                config = work / 'config.json'
                spec = dict(db_store=str(self.store), db_snapshot='a' * 64)
                helper.dump(config, spec)
                manifest = helper.s.load_manifest()
                approved = helper.compose_document(manifest, str(work), spec, TOKEN)
                candidate = helper.compose_document(manifest, str(work), spec, TOKEN)
                if fault == 'renamed':
                    candidate['services']['semgrep']['container_name'] += '-foreign'
                if fault == 'extra':
                    candidate['services']['extra'] = candidate['services']['semgrep']
                helper.dump(work / 'compose.json', candidate)
                # Changing the file after validation cannot change what is sent to stdin.
                compose = work / 'compose-exe'
                compose.write_text('#!/bin/sh\ncat > "$WORK/created.json"\n')
                compose.chmod(0o700)
                body = '''
FACTORY=$(dirname "$1"); CONFIG=$WORK/config.json; COMPOSE=$WORK/compose-exe
finish() { control_stop_timer "$CONTROL_TIMER"; exit "$1"; }
control_init "$WORK"
''' + section('    COMPOSE_BYTES=', '\n    compose_checked create') + '''
printf 'tampered after validation' > "$WORK/compose.json"
compose_checked create --pull never --no-build
control_stop_timer "$CONTROL_TIMER"
'''
                run = self.run_shell(work, 'none', body)
                if fault == 'control':
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual(helper.s.read_json(work / 'created.json'), approved)
                else:
                    self.assertEqual(run.returncode, 3, run.stderr)
                    self.assertFalse((work / 'created.json').exists())

    def test_unconfirmed_shutdown_cannot_emit_confirmed_cleanup_from_forged_read(self):
        work = self.root / 'forged-cleanup'
        work.mkdir()
        run = self.run_shell(work, 'none', '''
control_init "$WORK"
cleanup_exact_intents() { return 1; }
cat() { if [ "$1" = "$WORK/cleanup-state" ]; then printf 'CONFIRMED\n'; else command cat "$@"; fi; }
finish 3
''')
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(run.stdout, '')
        self.assertEqual(json.loads((work / 'result.json').read_text())['cleanup'], 'UNKNOWN')
        self.assertEqual((work / 'cleanup-state').read_bytes(), b'UNKNOWN\n')

    def test_cleanup_checks_exact_name_even_with_the_run_owner_label(self):
        work = self.root / 'wrong-cleanup-name'
        work.mkdir()
        run = self.run_shell(work, 'wrong-cleanup-name', 'control_init "$WORK"\n' + RECORD_ENGINES + 'finish 3')
        self.assertEqual(run.returncode, 3, run.stderr)
        self.assertEqual((work / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
        self.assertFalse((work / 'removed').exists())
        self.assertNotIn('rm ', (work / 'docker-calls').read_text())

    def test_cleanup_keeps_unknown_when_an_unlisted_run_object_remains(self):
        work = self.root / 'remaining-label'
        work.mkdir()
        docker = work / 'docker'
        docker.write_text('''#!/bin/sh
printf '%s\n' "$*" >> "$WORK/requests"
case "$*" in *label=ai-factory.run=*) printf '%064d\n' 1;; esac
''')
        docker.chmod(0o700)
        run = self.run_shell(work, 'none', """
PATH=$WORK:$PATH
control_init "$WORK"
finish 0
""")
        self.assertEqual(run.returncode, 3, run.stderr)
        self.assertEqual((work / 'cleanup-state').read_text(), 'UNKNOWN\n')
        calls = (work / 'requests').read_text()
        self.assertIn('label=ai-factory.run=' + TOKEN, calls)
        self.assertNotIn('rm ', calls)

    def test_audited_shell_io_gates(self):
        cases = {
            'docker-config': (False, '', section('printf \'{}', '\nDOCKER_HOST'), 3),
            'image-read': (True, '''
checked() {
    printf '%s\n' '[{"Id":"fixture-image-id","Os":"linux","Architecture":"amd64","Size":1,"RepoDigests":["fixture-image"]}]' > "$CONTROL_OUT"
    control_inspect "$FACTORY" image "$CONTROL_OUT" "$HELPER" "$HELPER_ID" || exit 99
    mv "$CONTROL_OUT" "$CONTROL_OUT.saved"
}
HELPER=fixture-image; HELPER_ID=fixture-image-id
FACTORY=$(dirname "$1")
''', section('image_check() {', '# hrun PHASE'), 3),
            'required-read': (True, '''
printf 'fixture\n' > "$CONTROL_OUT"
cat() { command cat "$1"; return 1; }
''', 'read_required "$CONTROL_OUT"', 3),
            'helper-fixed-mounts': (False, 'expected_mounts="$WORK|/work|true"; HSEQ=1', section(
                '    printf \'%s\\n\' "$expected_mounts"', '\n    printf'), 3),
            'helper-extra-mounts': (False, 'expected_mounts="$WORK|/input/synthetic|false"; HSEQ=1', section(
                '    printf \'%s\\n\' "$expected_mounts"', '\n    printf'), 3),
            'helper-expected-env': (False, 'expected_env=fixture', section(
                '    printf \'%s\\n\' "$expected_env"', '\n    checked'), 3),
            'normalize-list': (True, '''
printf 'fixture\n' > "$CONTROL_OUT"
cp "$CONTROL_OUT" "$expected"
sed() { command sed "$@"; return 1; }
''', 'inspect_list "$expected"', 3),
            'sort-actual': (True, '''
printf 'fixture\n' > "$CONTROL_OUT"
cp "$CONTROL_OUT" "$expected"
sort() { command sort "$@"; [ "$1" != "$WORK/observed.list" ]; }
''', 'inspect_list "$expected"', 3),
            'sort-expected': (True, '''
printf 'fixture\n' > "$CONTROL_OUT"
cp "$CONTROL_OUT" "$expected"
sort() { command sort "$@"; [ "$1" != "$expected" ]; }
''', 'inspect_list "$expected"', 3),
            'engine-cid': (False, 'engine=semgrep; cid=abc', section(
                '        printf \'%s\\n\' "$cid" > "$WORK/$engine.cid"', '\n        checked'), 3),
            'updater-cid': (False, '''
command printf 'abc\n' > "$CONTROL_OUT"
updater_id=abc
''', section('    cid=$updater_id;printf', '\n    checked'), 3),
            'initial-cleanup-marker': (True, 'mkdir "$WORK/cleanup-state"',
                                       'control_init "$WORK" || exit 2', 2),
            'timer-ready-marker': (True, 'sleep() { : > "$WORK/slept"; }; mkdir "$WORK/ready.tmp"',
                                   '(control_timer 1 "$WORK/ready") || exit "$?"', 2),
            'disk-sample-read': (True, '''
CONTROL_OWNER=fixture
kill() { : > "$WORK/monitor-aborted"; }
awk() { printf '10485760\n'; return 1; }
''' + section('    monitor_value() {', '    while :; do'), "monitor_value '{print $1}'", 2),
        }
        for fault, (real_printf, setup, action, expected_code) in cases.items():
            with self.subTest(fault=fault):
                work = self.root / fault
                work.mkdir()
                body = '''
finish() { exit "$1"; }
CONTROL_OUT=$WORK/command.stdout; expected=$WORK/expected; DOCKER_CONFIG=$WORK
'''
                if not real_printf:
                    body += 'printf() { command printf "$@"; return 1; }\n'
                run = self.run_shell(work, fault, body + setup + '\n' + action
                                     + '\nprintf "" || :\nexit 0\n')
                self.assertEqual(run.returncode, expected_code, run.stderr)
                self.assertFalse((work / 'slept').exists())
                if fault == 'disk-sample-read':
                    self.assertTrue((work / 'monitor-aborted').is_file())
