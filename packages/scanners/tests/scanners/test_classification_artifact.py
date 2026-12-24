from contextlib import redirect_stdout
import copy
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RUNTIME=Path(os.environ.get('AF_TEST_BASE',str(Path(__file__).resolve().parents[2])))/'runtime/scanners'
spec=importlib.util.spec_from_file_location('classification_helper',RUNTIME/'container_helper.py');h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)
TOKEN='a'*64
UNSET=object()

class UpdateDispatchTests(unittest.TestCase):
    def test_confirmed_removal_allows_retry_and_failed_removal_keeps_lease(self):
        self.exercise_updates()

    def test_release_refuses_status_flip_snapshot_redirect_and_missing_evidence(self):
        for fault, terminal_code in (('status', 17), ('snapshot', 0), ('contradiction', 17),
                                     ('terminal-witness', 17), ('cleanup', 17),
                                     ('minimal', 17), ('cid', 0), ('receipt', 0), ('terminal', 0)):
            with self.subTest(fault=fault):
                self.exercise_updates(fault, terminal_code)

    def exercise_updates(self, fault='', fault_exit=17):
        script = (RUNTIME / 'scan.sh').read_text()
        start = script.index('    hrun lease "$CONFIG" /store rw')
        end = script.index('\nfi', start)
        dispatch = script[start:end]
        intent_start = script.index('CONTAINER_INTENTS=')
        intent_end = script.index('cleanup_exact_intents()', intent_start)
        intent_writer = script[intent_start:intent_end]
        required_read = next(line for line in script.splitlines() if line.startswith('read_required()'))
        start = script.index('    case "$state" in')
        end = script.index('\n    esac', start) + len('\n    esac')
        helper_status = script[start:end]
        manifest = h.s.load_manifest()
        source = h.s.DB_DOWNLOAD_REPOSITORY + '@sha256:' + 'd' * 64
        driver = r"""
import datetime as dt
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
import container_helper as h

phase, work, store, token, source, proof, fault = sys.argv[2:]
work, store = Path(work), Path(store)
mounts = {'/work': work, '/store': store}
try:
    if phase == 'update-verify':
        # Docker inspect/creation attestation is tested separately.
        h.dump(work / 'updater-verified.json', {'cid': (work / 'updater.cid').read_text().strip()})
    else:
        h.Path = lambda value: mounts.get(value, Path(value))
        shutil.disk_usage = lambda _: SimpleNamespace(free=12 * 1024**3)
        if phase == 'publish' and fault == 'terminal-witness':
            terminal_path = work / 'updater-terminal.json'
            terminal = h.s.read_json(terminal_path)
            terminal[0]['State']['ExitCode'] = 0
            terminal_path.write_bytes(h.receipt_bytes(terminal))
        if phase == 'release' and fault:
            result_path = work / 'update-result.json'
            result = h.s.read_json(result_path)
            if fault == 'status':
                result.update(status='SNAPSHOT_CREATED', snapshot='d' * 64)
                result_path.write_bytes(h.receipt_bytes(result))
            elif fault == 'contradiction':
                result.update(status='SNAPSHOT_CREATED', snapshot='d' * 64)
                result_path.write_bytes(h.receipt_bytes(result))
                (store / '.update-lease' / 'publication.json').write_bytes(h.receipt_bytes(result))
            elif fault == 'snapshot':
                result.update(snapshot='d' * 64)
                result_path.write_bytes(h.receipt_bytes(result))
            elif fault == 'cleanup':
                (work / 'updater-removed').write_text('UNKNOWN\n')
            elif fault == 'minimal':
                result_path.write_bytes(h.receipt_bytes({'owner_token': token, 'terminal': True}))
            elif fault == 'cid':
                (work / 'updater.cid').write_text('d' * 64 + '\n')
            elif fault == 'receipt':
                (work / 'updater-verified.json').unlink()
            elif fault == 'terminal':
                terminal = h.s.read_json(work / 'updater-terminal.json')
                terminal[0]['Config']['Labels']['ai-factory.run'] = 'd' * 64
                (work / 'updater-terminal.json').write_bytes(h.receipt_bytes(terminal))
        code = h.cli([phase, '--host-work', str(work), '--host-store', str(store),
                      '--token', token, '--db-source', source, '--proof', proof])
        if phase == 'lease':
            db = store / ('download-' + token) / 'cache/db'
            db.mkdir()
            (db / 'trivy.db').write_bytes(b'fixture')
            h.dump(db / 'metadata.json', {'Version': 2, 'UpdatedAt': dt.datetime.now(dt.timezone.utc).isoformat()})
        sys.exit(code)
except (h.s.Blocked, OSError, ValueError, KeyError, TypeError) as error:
    print(error, file=sys.stderr)
    sys.exit(3)
"""
        harness = r'''
set -u
WORK=$1; CONFIG=$2; TOKEN=$3; DB_SOURCE=$4; REMOVE_RC=$5
PYTHON=$6; DRIVER=$7; RUNTIME=$8; RULES=$9
FACTORY=$RUNTIME
. "$FACTORY/container_control.sh"
USER_SPEC=501:20
PHASE_PROOF=; COMPLETION_PROOF=
CONTROL_OUT=$WORK/control.stdout
CID=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
finish() {
    if [ "$KEEP_UNKNOWN" -eq 1 ]; then printf 'UNKNOWN\n' > "$WORK/cleanup-state"; fi
    if [ "$1" -eq 0 ]; then printf '%s\n' "$COMPLETION_PROOF"; fi
    exit "$1"
}
blocked_evidence() { KEEP_UNKNOWN=1; finish 3; }
valid_digest() { [ "${#1}" -eq 64 ]; }
run_objects_absent() { return 0; }
control_call() {
    printf '%s\n' "$2 $3" >> "$WORK/phases"
    case "$2 $3" in
        'create --pull') printf '%s\n' "$CID" > "$CONTROL_OUT";;
        "inspect $CID") cp "$WORK/terminal-fixture.json" "$CONTROL_OUT";;
        'image inspect') printf '[{"Id":"sha256:%064d","Os":"linux","Architecture":"amd64","Size":1,"RepoDigests":["%s"]}]\n' 1 "$4" > "$CONTROL_OUT";;
        "start $CID"|"wait $CID") :;;
        "rm $CID") return "$REMOVE_RC";;
        *) return 99;;
    esac
}
checked() { control_call "$@" || finish 3; }
hrun() {
    phase=$1
    printf '%s\n' "$phase" >> "$WORK/phases"
    if [ "$phase" = publish ]; then
        shift 4
        printf '%s\n' "$@" > "$WORK/pin-mount"
    fi
    rc=0
    HELPER_PROOF=$("$PYTHON" -B "$DRIVER" "$RUNTIME" "$phase" "$WORK" "$CONFIG" "$TOKEN" "$DB_SOURCE" "$PHASE_PROOF" "$FAULT") || rc=$?
    state="exited|$rc|false|false|"
    HRC=0
''' + helper_status + '''
}
''' + intent_writer + required_read + '\n' + dispatch
        for removal_ok in ((True,) if fault else (True, False)):
            with self.subTest(removal_ok=removal_ok), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                store = root / 'store'
                store.mkdir()
                h.dump(store / 'owner.json', {'owner': 'AI Factory', 'schema_version': 1})
                driver_path = root / 'helper_fixture.py'
                driver_path.write_text(driver)
                lease = store / '.update-lease'

                def invoke(token, terminal_code, removal_code, pin=''):
                    work = root / token[:2]
                    work.mkdir()
                    cid = 'a' * 64
                    state = {'Status': 'exited', 'Paused': False, 'Restarting': False, 'Running': False, 'OOMKilled': False, 'Dead': False,
                             'Error': '', 'ExitCode': terminal_code}
                    h.dump(work / 'terminal-fixture.json', [
                        {'Id': cid, 'State': state, 'Config': {'Labels': {'ai-factory.run': token}}}])
                    run = subprocess.run(
                        ['sh', '-c', harness, 'sh', str(work), str(store), token, source,
                         str(removal_code), sys.executable, str(driver_path), str(RUNTIME), str(pin)],
                        capture_output=True, text=True, timeout=30, env=dict(os.environ, FAULT=fault))
                    phases = (work / 'phases').read_text().splitlines()
                    return run, work, phases

                phases = ['lease', 'create --pull', 'inspect ' + 'a' * 64, 'image inspect',
                          'update-verify', 'start ' + 'a' * 64, 'wait ' + 'a' * 64,
                          'inspect ' + 'a' * 64, 'rm ' + 'a' * 64]
                if fault:
                    pin = root / 'db-pin.json'
                    pin.write_bytes(b'prior pin')
                    run, work, observed = invoke(TOKEN, fault_exit, 0)
                    self.assertEqual(run.returncode, 3, run.stderr)
                    self.assertEqual(run.stdout, '')
                    self.assertEqual(pin.read_bytes(), b'prior pin')
                    self.assertEqual(h.check_lease(store, TOKEN, published=fault != 'terminal-witness'), lease)
                    self.assertEqual((work / 'cleanup-state').read_text(), 'UNKNOWN\n')
                    expected_tail = ['publish'] if fault == 'terminal-witness' else ['publish', 'release']
                    self.assertEqual(observed, phases + expected_tail)
                    continue
                run, work, observed = invoke(TOKEN, 17, 0 if removal_ok else 1)
                self.assertEqual(run.returncode, 3, run.stderr)
                marker = work / 'updater-removed'
                if removal_ok:
                    self.assertEqual(marker.read_bytes() if marker.exists() else None, b'CONFIRMED\n')
                    self.assertEqual(observed, phases + ['publish', 'release'])
                    self.assertEqual((work / 'pin-mount').read_text(), '\n')
                    self.assertEqual(h.s.read_json(work / 'update-result.json')['status'], 'DOWNLOAD_FAILED')
                    self.assertFalse(lease.exists())
                else:
                    self.assertFalse(marker.exists())
                    self.assertEqual(observed, phases)
                    self.assertFalse((work / 'update-result.json').exists())
                    self.assertEqual(h.check_lease(store, TOKEN), lease)

                pin = root / 'db-pin.json'
                run, work, observed = invoke('b' * 64, 0, 0, pin)
                self.assertEqual(run.returncode, 0 if removal_ok else 3, run.stderr)
                self.assertEqual(observed, phases + ['publish', 'release'] if removal_ok else ['lease'])
                if removal_ok:
                    self.assertEqual((work / 'pin-mount').read_text().splitlines(), [str(pin), '/pin', 'ro'])
                    self.assertEqual((work / 'updater-removed').read_bytes(), b'CONFIRMED\n')
                    result = h.s.read_json(work / 'update-result.json')
                    self.assertEqual(result['status'], 'SNAPSHOT_CREATED')
                    h.s.validate_snapshot(store, result['snapshot'], manifest, source=source)
                    self.assertFalse(lease.exists())
                    h.u.remove_private_tree(store / result['snapshot'])
                else:
                    self.assertEqual(h.check_lease(store, TOKEN), lease)


class ClassificationIntegrationTests(unittest.TestCase):
    def execute(self,terminal_override='unchanged',report_override='unchanged',tamper=UNSET,crash=False,finding=False,trivy_override=UNSET,after_finalize=None):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'reports').mkdir();(root/'source').mkdir();(root/'source/package.json').write_text('{"devDependencies":{"a":"1"}}')
            state={'Status':'exited','Paused':False,'Restarting':False,'Running':False,'OOMKilled':False,'Dead':False,'Error':'','ExitCode':0}
            sem={'results':[{'check_id':'fixture'}] if finding else [],'errors':[],'paths':{'scanned':['a.py']}}
            tri={'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[{'Name':'a','Version':'1'}],'Vulnerabilities':[]}]}
            data={'plan.json':{'config':{'files':{'a.py':'a'*64,'yarn.lock':'b'*64},'db_snapshot':'c'*64,'db_source':'test.invalid/db@sha256:'+'d'*64},'mapping':{'inputs':[]}},'snapshot-before.json':{}}
            config = data['plan.json']['config']
            config.update(schema_version=1, sanitized_inputs_reviewed=True, root='/host/projection')
            config['map_digest'] = h.s.map_digest(config['files'])
            data['plan.json'] = {'config': config, 'mapping': h.plan(config, os.getuid(), os.getgid()),
                                 'host_work': '/host/run', 'user': h.identity(os.getuid(), os.getgid())}
            data['config.json'] = config
            ids = {'semgrep': 'b' * 64, 'trivy': 'c' * 64}
            data['verified.json'] = ids.copy()
            for engine, cid in ids.items():
                (root / (engine + '.cid')).write_text(cid + '\n')
                data[engine + '-terminal.json'] = [
                    {'Id': cid, 'State': dict(state), 'Config': {'Labels': {'ai-factory.run': TOKEN}}}]
            if terminal_override!='unchanged':data['semgrep-terminal.json']=terminal_override
            for n,v in data.items():(root/n).write_text(json.dumps(v))
            (root/'reports/semgrep.json').write_text(json.dumps(sem if report_override=='unchanged' else report_override));(root/'reports/trivy.json').write_text(json.dumps(tri if trivy_override is UNSET else trivy_override))
            engine_proof = '/'.join(f"{cid}:{h.s.sha(root / (name + '-terminal.json'))}"
                                    for name, cid in ids.items())
            real_path=Path
            def mapped(value,*args):return {'/work': root, '/config': root/'config.json'}.get(str(value), real_path(value,*args))
            with patch.object(h,'Path',side_effect=mapped),patch.object(h,'budget'),patch.object(h.s,'load_manifest',return_value={}),patch.object(h,'check_projection'),patch.object(h.s,'rule_sources',return_value={}),patch.object(h.s,'tree_files',return_value=set()),patch.object(h.s,'validate_snapshot',return_value=(None,{})):
                with redirect_stdout(io.StringIO()) as output:
                    if crash:code=1
                    else:code=h.cli(['finalize','--host-work','/host/run','--token',TOKEN,'--proof',engine_proof])
                proof = output.getvalue().strip()
                artifact=root/'result-pending-cleanup.json'
                result=json.loads(artifact.read_text()) if artifact.exists() else None
                if tamper is not UNSET:artifact.write_text(json.dumps(tamper))
                if after_finalize is not None:
                    after_finalize(root, artifact, result)
                try:verify_code=h.cli(['verify-result','--host-work','/host/run','--token',TOKEN,'--proof',proof])
                except (h.s.Blocked,OSError,ValueError,KeyError,TypeError,AttributeError,SystemExit):verify_code=3
            script=(RUNTIME/'scan.sh').read_text()
            dispatch_start=script.index('    case "$state" in')
            dispatch_end=script.index('\n    esac',dispatch_start)+len('\n    esac')
            dispatch=script[dispatch_start:dispatch_end]
            start=script.index('    hrun finalize ')
            end=script.index('\nelse\n',start)
            actual_flow=script[start:end]
            harness='''
. "$1"
WORK=$2; TOKEN=$3; ENGINE_RC=$4; VERIFY_RC=$5; HELPER_PROOF=$6
KEEP_UNKNOWN=0
finish() { printf '%s' "$KEEP_UNKNOWN" > "$WORK/cleanup-called"; exit "$1"; }
blocked_evidence() { KEEP_UNKNOWN=1; finish 3; }
valid_digest() { [ "${#1}" -eq 64 ]; }
hrun() {
    phase=$1
    if [ "$phase" = verify-result ]; then rc=$VERIFY_RC; else rc=$ENGINE_RC; fi
    state="exited|$rc|false|false|"
    HRC=0
'''+dispatch+'''
}
'''+actual_flow
            run=subprocess.run(['sh','-c',harness,'sh',str(RUNTIME/'container_control.sh'),str(root),TOKEN,str(code),str(verify_code),proof],capture_output=True,timeout=5)
            self.assertTrue((root/'cleanup-called').exists(),'coordinator skipped cleanup')
            if verify_code == 3:
                self.assertEqual((root/'cleanup-called').read_text(), '1')
            return code,run.returncode,result

    def test_verify_result_refuses_changed_guarded_input_map(self):
        def change_config(root, artifact, result):
            path = root / 'config.json'
            config = h.s.read_json(path)
            config['map_digest'] = 'a' * 64
            path.write_bytes(h.receipt_bytes(config))
        self.assertEqual(self.execute(after_finalize=change_config)[:2], (0, 3))

    def test_verify_result_refuses_changed_classified_report(self):
        def add_finding(root, artifact, result):
            path = root / 'reports/semgrep.json'
            report = h.s.read_json(path)
            report['results'].append({'check_id': 'late-finding'})
            path.write_text(json.dumps(report))
        self.assertEqual(self.execute()[:2], (0, 0))
        self.assertEqual(self.execute(after_finalize=add_finding)[:2], (0, 3))

    def test_verify_result_rechecks_saved_engine_ids(self):
        for ids in ({'semgrep': 'sem', 'trivy': 'tri'}, {'semgrep': 'd' * 64, 'trivy': 'e' * 64}):
            def replace_receipt_and_result(root, artifact, result):
                (root / 'verified.json').write_text(json.dumps(ids))
                for name, cid in ids.items():
                    result['engines'][name]['container_id'] = cid
                    path = root / (name + '-terminal.json')
                    terminal = h.s.read_json(path)
                    terminal[0]['Id'] = cid
                    path.write_text(json.dumps(terminal))
                artifact.write_text(json.dumps(result))
            with self.subTest(ids=ids):
                self.assertEqual(self.execute(after_finalize=replace_receipt_and_result)[:2], (0, 3))

    def test_verify_result_rechecks_successful_terminal_owner(self):
        def replace_owner(root, artifact, result):
            path = root / 'semgrep-terminal.json'
            terminal = h.s.read_json(path)
            terminal[0]['Config']['Labels']['ai-factory.run'] = 'd' * 64
            path.write_text(json.dumps(terminal))
        self.assertEqual(self.execute(after_finalize=replace_owner)[:2], (0, 3))

    def test_terminal_shapes_finalizer_and_coordinator(self):
        bad=[None,[],{},'x',1,True,[None],[[]],['x'],[1],[{}],[{'Id':'sem','State':None}],[{'Id':'sem','State':[]}],[{'Id':'sem','State':7}],[{'Id':'sem','State':{'Status':[]}}]]
        for value in bad:
            with self.subTest(value=value):
                code,coordinator,result=self.execute(terminal_override=value)
                self.assertEqual((code,coordinator),(2,2));self.assertEqual(result['engines']['semgrep']['status'],'ERROR')

    def test_report_shapes_finalizer_and_coordinator(self):
        clean={'results':[],'errors':[],'paths':{'scanned':['a.py']}}
        bad=[None,[],{},'x',1,True]
        for field,values in [('paths',[None,[],1,'x',{'scanned':None},{'scanned':[None]},{'scanned':[{}]},{'scanned':True}]),('results',[None,{},'x',[None],[[]],[{}],[{'check_id':[]}]]),('errors',[None,{},'x'])]:
            for value in values:bad.append(dict(clean,**{field:value}))
        for value in bad:
            with self.subTest(value=value):
                code,coordinator,result=self.execute(report_override=value)
                self.assertEqual((code,coordinator),(2,2));self.assertEqual(result['engines']['semgrep']['status'],'ERROR')

    def test_unexpected_helper_exit1_without_artifact_is_error(self):
        code,coordinator,result=self.execute(crash=True)
        self.assertEqual(code,1);self.assertIsNone(result);self.assertEqual(coordinator,3)

    def test_valid_clean_and_findings_have_verified_artifact(self):
        self.assertEqual(self.execute()[:2],(0,0));self.assertEqual(self.execute(finding=True)[:2],(1,1))

    def test_bad_classification_artifact_never_authorizes_findings(self):
        for value in [None,[],1,'x',{}, {'owner_token':TOKEN,'engines':None}, {'owner_token':TOKEN,'engines':{'semgrep':None,'trivy':[]}}]:
            with self.subTest(value=value):
                self.assertEqual(self.execute(finding=True,tamper=value)[1],3)

    def test_trivy_nested_shapes_finalizer_and_coordinator(self):
        for value in [None, [], 1, 'x', {'SchemaVersion':2,'Results':None}, {'SchemaVersion':2,'Results':[None]}, {'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[None]}]}, {'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[{'Name':'a','Version':'1'}],'Vulnerabilities':[None]}]}]:
            with self.subTest(value=value):
                code,coordinator,result=self.execute(trivy_override=value)
                self.assertEqual((code,coordinator),(2,2));self.assertEqual(result['engines']['trivy']['status'],'ERROR')
