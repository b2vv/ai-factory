import copy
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
        source = h.s.DB_REPOSITORIES[0] + '@sha256:' + 'd' * 64
        driver = """
import datetime as dt
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
import container_helper as h

phase, work, store, token, source = sys.argv[2:]
work, store = Path(work), Path(store)
mounts = {'/work': work, '/store': store}
try:
    if phase == 'update-verify':
        # Docker inspect/creation attestation is tested separately.
        h.dump(work / 'updater-verified.json', {'cid': (work / 'updater.cid').read_text().strip()})
    else:
        h.Path = lambda value: mounts.get(value, Path(value))
        shutil.disk_usage = lambda _: SimpleNamespace(free=12 * 1024**3)
        code = h.cli([phase, '--host-work', str(work), '--host-store', str(store),
                      '--token', token, '--db-source', source])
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
        harness = '''
set -u
WORK=$1; CONFIG=$2; TOKEN=$3; DB_SOURCE=$4; REMOVE_RC=$5
PYTHON=$6; DRIVER=$7; RUNTIME=$8; RULES=$9
USER_SPEC=501:20
CONTROL_OUT=$WORK/control.stdout
CID=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
finish() { exit "$1"; }
control_call() {
    printf '%s\n' "$2 $3" >> "$WORK/phases"
    case "$2 $3" in
        'create --pull') printf '%s\n' "$CID" > "$CONTROL_OUT";;
        "inspect $CID") cp "$WORK/terminal-fixture.json" "$CONTROL_OUT";;
        'image inspect') printf '[]\n' > "$CONTROL_OUT";;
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
    "$PYTHON" -B "$DRIVER" "$RUNTIME" "$phase" "$WORK" "$CONFIG" "$TOKEN" "$DB_SOURCE" || rc=$?
    state="exited|$rc|false|false|"
    HRC=0
''' + helper_status + '''
}
''' + intent_writer + required_read + '\n' + dispatch
        for removal_ok in (True, False):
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
                    state = {'Status': 'exited', 'Running': False, 'OOMKilled': False, 'Dead': False,
                             'Error': '', 'ExitCode': terminal_code}
                    h.dump(work / 'terminal-fixture.json', [
                        {'Id': cid, 'State': state, 'Config': {'Labels': {'ai-factory.run': token}}}])
                    run = subprocess.run(
                        ['sh', '-c', harness, 'sh', str(work), str(store), token, source,
                         str(removal_code), sys.executable, str(driver_path), str(RUNTIME), str(pin)],
                        capture_output=True, text=True, timeout=30)
                    phases = (work / 'phases').read_text().splitlines()
                    return run, work, phases

                phases = ['lease', 'create --pull', 'inspect ' + 'a' * 64, 'image inspect',
                          'update-verify', 'start ' + 'a' * 64, 'wait ' + 'a' * 64,
                          'inspect ' + 'a' * 64, 'rm ' + 'a' * 64]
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
    def execute(self,terminal_override='unchanged',report_override='unchanged',tamper=UNSET,crash=False,finding=False,trivy_override=UNSET):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'reports').mkdir();(root/'source').mkdir();(root/'source/package.json').write_text('{"devDependencies":{"a":"1"}}')
            state={'Status':'exited','Running':False,'OOMKilled':False,'Dead':False,'Error':'','ExitCode':0}
            sem={'results':[{'check_id':'fixture'}] if finding else [],'errors':[],'paths':{'scanned':['a.py']}}
            tri={'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[{'Name':'a','Version':'1'}],'Vulnerabilities':[]}]}
            data={'plan.json':{'config':{'files':{'a.py':'a'*64,'yarn.lock':'b'*64},'db_snapshot':'c'*64,'db_source':'test.invalid/db@sha256:'+'d'*64},'mapping':{'inputs':[]}},'snapshot-before.json':{},'verified.json':{'semgrep':'sem','trivy':'tri'},'semgrep-terminal.json':[{'Id':'sem','State':dict(state)}],'trivy-terminal.json':[{'Id':'tri','State':dict(state)}]}
            if terminal_override!='unchanged':data['semgrep-terminal.json']=terminal_override
            for n,v in data.items():(root/n).write_text(json.dumps(v))
            (root/'reports/semgrep.json').write_text(json.dumps(sem if report_override=='unchanged' else report_override));(root/'reports/trivy.json').write_text(json.dumps(tri if trivy_override is UNSET else trivy_override))
            real_path=Path
            def mapped(value,*args):return root if str(value)=='/work' else real_path(value,*args)
            with patch.object(h,'Path',side_effect=mapped),patch.object(h,'budget'),patch.object(h.s,'load_manifest',return_value={}),patch.object(h,'check_projection'),patch.object(h.s,'rule_sources',return_value={}),patch.object(h.s,'tree_files',return_value=set()),patch.object(h.s,'validate_snapshot',return_value=(None,{})):
                if crash:code=1
                else:code=h.cli(['finalize','--host-work','/host/run','--token',TOKEN])
                artifact=root/'result-pending-cleanup.json'
                result=json.loads(artifact.read_text()) if artifact.exists() else None
                if tamper is not UNSET:artifact.write_text(json.dumps(tamper))
                try:verify_code=h.cli(['verify-result','--host-work','/host/run','--token',TOKEN])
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
WORK=$2; TOKEN=$3; ENGINE_RC=$4; VERIFY_RC=$5
finish() { printf cleanup > "$WORK/cleanup-called"; exit "$1"; }
hrun() {
    phase=$1
    if [ "$phase" = verify-result ]; then rc=$VERIFY_RC; else rc=$ENGINE_RC; fi
    state="exited|$rc|false|false|"
    HRC=0
'''+dispatch+'''
}
'''+actual_flow
            run=subprocess.run(['sh','-c',harness,'sh',str(RUNTIME/'container_control.sh'),str(root),TOKEN,str(code),str(verify_code)],capture_output=True,timeout=5)
            self.assertTrue((root/'cleanup-called').exists(),'coordinator skipped cleanup')
            return code,run.returncode,result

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
        self.assertEqual(code,1);self.assertIsNone(result);self.assertEqual(coordinator,2)

    def test_valid_clean_and_findings_have_verified_artifact(self):
        self.assertEqual(self.execute()[:2],(0,0));self.assertEqual(self.execute(finding=True)[:2],(1,1))

    def test_bad_classification_artifact_never_authorizes_findings(self):
        for value in [None,[],1,'x',{}, {'owner_token':TOKEN,'engines':None}, {'owner_token':TOKEN,'engines':{'semgrep':None,'trivy':[]}}]:
            with self.subTest(value=value):
                self.assertEqual(self.execute(finding=True,tamper=value)[1],2)

    def test_trivy_nested_shapes_finalizer_and_coordinator(self):
        for value in [None, [], 1, 'x', {'SchemaVersion':2,'Results':None}, {'SchemaVersion':2,'Results':[None]}, {'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[None]}]}, {'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[{'Name':'a','Version':'1'}],'Vulnerabilities':[None]}]}]:
            with self.subTest(value=value):
                code,coordinator,result=self.execute(trivy_override=value)
                self.assertEqual((code,coordinator),(2,2));self.assertEqual(result['engines']['trivy']['status'],'ERROR')
