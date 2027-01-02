#!/usr/bin/env python3
"""Set up AI Factory on a home: `phase1` (plan T52 phase 1) and `setup` (phase 2, tools/setup_host.py).
"""
import sys

sys.dont_write_bytecode = True

import datetime
import hashlib
import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import kit  # noqa: E402
import export_release  # noqa: E402
import bootstrap_steps  # noqa: E402
import interpreter_trust  # noqa: E402

STEPS = ('export', 'install', 'python', 'seed', 'skills', 'agents', 'routing')
RUN = 'bootstrap-run.json'


def run_child(argv, home, extra_env=None):
    """Run a step helper in an isolated interpreter; return (returncode, data)."""
    env = {
        'PATH': '/usr/bin:/bin',
        'HOME': str(home),
        'GIT_OPTIONAL_LOCKS': '0',
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            [sys.executable, '-E', '-s', '-B', *map(str, argv)],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        return 124, {'status': 'BLOCKED', 'reason': 'child timed out'}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = {'status': 'BLOCKED', 'reason': bootstrap_steps.diagnostic_tail(proc.stderr or proc.stdout)}
    return proc.returncode, data


def sha256_file(path):
    """Hex sha256 of the file bytes, or None if the path does not exist."""
    path = Path(path)
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _record_only(root):
    """True when root holds only a real 0700 kit.STATE dir owned by this user,
    containing only the run record (kit.bootstrap_record_only is nested in
    kit.main today, so this is the same check kept local)."""
    try:
        entries = sorted(os.listdir(root))
        if entries != [kit.STATE]:
            return False
        state_dir = root / kit.STATE
        info = os.lstat(state_dir)
        if not stat.S_ISDIR(info.st_mode):  # real directory, not a symlink
            return False
        if stat.S_IMODE(info.st_mode) != 0o700:
            return False
        if info.st_uid != os.getuid():
            return False
        return sorted(os.listdir(state_dir)) == [RUN]
    except (OSError, ValueError):
        return False


def pending_seed_outputs(root):
    """Paths a pending instruction transaction of this kit created and still owns (identity verified)."""
    try:
        import instruction_update
        rs = instruction_update.recovery_state(kit, root)
        if rs['state'] != 'PENDING':
            return set()
        tx = instruction_update.read_receipt(
            kit, Path(root) / kit.STATE / instruction_update.RECEIPTS / (rs['id'] + '.json'))
        owned = {name for name, record in tx.get('creations', {}).items()
                 if kit.creation_state(Path(name), record) == 'published'}
        # A replaced target (the empty Codex entry) has no creation record: it is this child's
        # write only when its current signature is exactly the planned after signature.
        for entry in tx['plan']['_instructions']['files']:
            if entry['before'] is not None and entry['before'] != entry['after'] \
                    and kit.signature(Path(entry['path'])) == entry['after']:
                owned.add(entry['path'])
        return owned
    except Exception:
        return set()


def capture_transaction(root, ident):
    """Whether this instruction transaction is a first capture registration or a capture rebuild: it changes neither
    the kit nor the instructions, and phase 1 cannot recover it."""
    import instruction_update
    plan = instruction_update.read_receipt(
        kit, Path(root) / kit.STATE / instruction_update.RECEIPTS / (ident + '.json'))['plan']
    return plan['_instructions'].get('first_capture') is not None or plan['base'].get('capture', {}).get('operation') == 'rebuild'


def open_run(record):
    return not all(v in ('DONE', 'SKIPPED') for v in record.get('steps', {}).values())


def stopped_entry(record):
    """The recorded reason of the last stop, or None. A version that does not know this entry keeps it unchanged while it
    adds an attempt, so an entry made after another list of attempts (compared by digest) is out of date."""
    entry = record.get('stopped')
    if isinstance(entry, dict) and entry.get('after') == preview_id(record.get('attempts', [])):
        return entry
    return None


def one_line(value, limit=1000):
    """One bounded line. A path at the cut is dropped whole: the output filter could not recognise half of a private one."""
    text = ' '.join(str(value).split())
    if len(text) <= limit or text[limit] == ' ':
        return text[:limit]
    head = text[:limit].rpartition(' ')[0]
    return head if '/' in text[len(head):].split()[0] else text[:limit]


def note_stop(record, step, reason):
    """Mark the step as failed and keep why: one bounded line, in the private run record only."""
    record['steps'][step] = 'FAILED'
    record['stopped'] = {'step': step, 'reason': one_line(reason),
                         'time': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
                         'after': preview_id(record.get('attempts', []))}


def previous_stop(attempts, step):
    """An interrupted retry may already have moved the last stop into history."""
    if not isinstance(attempts, list) or not attempts or not isinstance(attempts[-1], dict):
        return ''
    entry = attempts[-1].get('stopped')
    if not isinstance(entry, dict) or entry.get('step') != step:
        return ''
    time, reason = entry.get('time'), entry.get('reason')
    if not all(isinstance(value, str) and value.strip() for value in (time, reason)):
        return ''
    return '. The previous attempt stopped %s: %s' % (one_line(time), one_line(reason))


def stopped_step(record):
    """(step, sentence) for the step an unfinished run stopped in, or None. Steps run in order, so it is the first one."""
    step = next((s for s in STEPS if record['steps'].get(s) in ('FAILED', 'APPLYING')), None)
    if step is None:
        return None
    if record['steps'][step] == 'APPLYING':
        return step, 'stopped without a result in step ' + step
    entry = stopped_entry(record)
    if entry is None or entry.get('step') != step:
        message = 'step %s failed, its reason was not recorded' % step
        if 'stopped' not in record:
            message += previous_stop(record.get('attempts'), step)
        return step, message
    return step, 'step %s stopped %s: %s' % (step, one_line(entry.get('time')), one_line(entry.get('reason')))


def home_strays(root, home):
    """'.kit-*' entries that neither a pending instruction transaction nor bootstrap's own record accounts for,
    and why bootstrap's record cannot be used, or None."""
    try:
        import instruction_update
        irs = instruction_update.recovery_state(kit, root) if Path(root).exists() else {'unproven': [], 'paths': []}
    except Exception:
        irs = {'unproven': [], 'paths': []}
    problem = None
    try:
        # Bootstrap's own recorded stages (skills folder, link, agents) that still verify.
        own, candidates = bootstrap_steps.home_stages(kit, root, home)
    except (ValueError, OSError) as e:
        own, candidates, problem = set(), set(), str(e)
    instruction_own = {str(Path(x)) if os.path.isabs(x) else str(Path(root) / x) for x in irs['paths']}
    stray = [u for u in irs['unproven'] if u not in own]
    return stray + sorted(c for c in candidates - own - instruction_own if c not in stray), problem


def kit_strays(root):
    """Paths in the kit folder that no recorded transaction accounts for."""
    try:
        unproven = kit.recovery_state(root, history=install_history(root))['unproven']
        if (Path(root) / kit.STATE / 'instruction-update-pending.json').exists():
            # Stages the pending instruction transaction recorded and still verifies are its own.
            import instruction_update
            own = set(instruction_update.recovery_state(kit, root)['paths'])
            unproven = [u for u in unproven if u not in own]
        return unproven
    except Exception:
        return []


def leftovers(root, home):
    """Every temporary path phase 1 would refuse to start with; the owner checks and removes them."""
    found = home_strays(root, home)[0] + (kit_strays(root) if Path(root).exists() else [])
    return list(dict.fromkeys(str(Path(root) / name) for name in found))


def install_history(root):
    """Kit receipt ids the last install attempt saw before dispatch ([] when there is none)."""
    try:
        rec = json.loads((Path(root) / kit.STATE / RUN).read_text())
        baseline = (rec.get('children', {}).get('install') or {}).get('baseline')
    except (OSError, ValueError, AttributeError):
        return []
    return list(baseline) if isinstance(baseline, list) else []


def kit_state(root):
    """'fresh', 'installed', 'recover' or 'other' for a candidate kit root."""
    root = Path(root)
    if not root.exists():
        return 'fresh'
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return 'other'
    if not entries:
        return 'fresh'
    if _record_only(root):
        return 'fresh'
    try:
        rs = kit.recovery_state(root, history=install_history(root))
        files = kit.current(root)['files']
    except Exception:
        return 'other'
    if rs['state'] == 'COMMITTED' and files:
        return 'installed'
    if files and (root / kit.STATE / 'instruction-update-pending.json').exists():
        # A pending outer instruction transaction owns its delegated kit transaction; its own
        # guarded rollback recovers both. Admit it only when the instruction child accounts
        # for its state, and only an installed kit (instruction updates require one).
        try:
            import instruction_update
            irs = instruction_update.recovery_state(kit, root)
        except Exception:
            return 'other'
        if irs['state'] == 'PENDING' and not irs['unproven'] and rs['state'] in ('PENDING', 'UNREFERENCED', 'COMMITTED'):
            return 'installed'
        return 'other'
    if rs['state'] in ('CLEAN', 'PENDING', 'UNREFERENCED', 'ROLLED_BACK') and not rs['unproven']:
        allowed = set(rs['paths']) | {kit.STATE + '/' + RUN,
                                      kit.STATE + '/bootstrap-seed-spec.json'}
        for n in ('host.json', 'model-routing.json', 'bootstrap-owned.json',
                  'capture-update-lock', 'instruction-lock'):
            allowed.add(kit.STATE + '/' + n)
        st = root / kit.STATE
        idir = st / 'instruction-updates'
        if idir.exists():
            import re
            import instruction_update
            if any(((st / 'instruction-update-pending.json').exists(),
                    (st / 'instruction-registration.json').exists(),
                    (st / 'instruction-current.json').exists())):
                return 'other'
            allowed.add(kit.STATE + '/instruction-updates')
            for child in sorted(idir.iterdir()):
                if not re.fullmatch(r'[a-f0-9]{32}\.json', child.name):
                    return 'other'
                try:
                    status = instruction_update.read_receipt(kit, child)['status']
                except Exception:
                    return 'other'
                if status != 'ROLLED_BACK':
                    return 'other'
                allowed.add(kit.STATE + '/instruction-updates/' + child.name)
        # PENDING with recorded files is an interrupted update of an installed
        # kit; the extra payload is expected, so skip the walk.
        skip_walk = rs['state'] == 'PENDING' and files
        if not skip_walk:
            # For ROLLED_BACK/UNREFERENCED (and empty PENDING), every path
            # under root must be in allowed and must not be a symlink.
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                for child in dirnames + filenames:
                    full = os.path.join(dirpath, child)
                    if os.path.islink(full):
                        return 'other'
                    if os.path.relpath(full, root) not in allowed:
                        return 'other'
        return 'recover'
    return 'other'


def installed_components(root):
    """Component names recorded as installed under root, or []."""
    try:
        data = json.loads((Path(root) / kit.STATE / 'installed.json').read_text())
        comps = data.get('components') if kit.current(root)['files'] else None
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return sorted(comps) if isinstance(comps, list) and all(isinstance(c, str) for c in comps) else []


def selection(root, wanted=('core', 'skills')):
    """Installed components plus the wanted ones, without those that are packages now or were removed."""
    return sorted((set(installed_components(root)) | set(wanted)) - set(kit.RETIRED) - set(kit.REMOVED))


def package_steps(root):
    """What the owner runs for installed components this release no longer holds; {} when there is none."""
    steps = [kit.package_step(name) for name in installed_components(root) if name in kit.RETIRED]
    return {'packages': steps} if steps else {}


def collect_inputs(a):
    return {
        'python': kit.interpreter_identity(str(a.python)),
        'prior_pin': kit.read_pin(a.kit) if (a.kit / kit.STATE / 'host.json').exists() else None,
        'release': sha256_file(a.source / 'release-manifest.json'),
        'home': str(a.home),
        'kit': str(a.kit),
        'agents': sha256_file(a.agents / 'SHA256SUMS') if a.agents else None,
    }


def preview_id(inputs):
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def inside_same(child, parent):
    """inside(), also by directory identity: a different spelling of an existing ancestor
    (for example another letter case on a case-insensitive volume) counts as the same."""
    child, parent = Path(child), Path(parent)
    if inside(child, parent):
        return True
    if not os.path.exists(parent):
        return False
    for x in [child] + list(child.parents):
        try:
            if os.path.exists(x) and os.path.samefile(x, parent):
                return True
        except OSError:
            continue
    return False


def inside(child, parent):
    child = Path(child).resolve()
    parent = Path(parent).resolve()
    return child == parent or parent in child.parents


def foreign_entries(home, seeded=()):
    """Global entry files the seed step may not replace. An empty single-link Codex AGENTS.md is accepted."""
    out = [entry for entry in (home / '.agents' / 'AGENTS.md', home / '.claude' / 'CLAUDE.md')
           if os.path.lexists(entry) and str(entry) not in seeded]
    codex_entry = home / '.codex' / 'AGENTS.md'
    if os.path.lexists(codex_entry) and str(codex_entry) not in seeded:
        try:
            st = os.lstat(codex_entry)
            accepted = stat.S_ISREG(st.st_mode) and st.st_size == 0 and st.st_nlink == 1
        except OSError:
            accepted = False
        if not accepted:
            out.append(codex_entry)
    return out


def why(exc):
    """A reason without file names or file contents the exception may quote."""
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    if type(exc) is ValueError or type(exc).__name__ in ('Blocked', 'Unavailable', 'InterpreterTrustError'):  # the kit's own messages
        return str(exc)
    return 'unreadable or unexpected data (%s)' % type(exc).__name__


def mount_name(kind):
    """Only drvfs proves a Windows drive; other hosts use 9p and virtiofs for their own shares."""
    return 'a Windows drive%s mount (%s)' % ('' if kind == 'drvfs' else ' or host share', kind)


def on_drive(places):
    """Linux: reasons for the (label, path) places on a Windows drive or host share mount or on an unknown file system."""
    found = {}
    for label, path in places:
        try:
            kind = interpreter_trust.drive_mount(path)
            reason = kind and 'on %s, must be on the Linux file system' % mount_name(kind)
        except OSError as e:
            reason = 'the file system cannot be determined: ' + why(e)
        if reason:
            found.setdefault(reason, []).append(label)
    return ['%s: %s' % (', '.join(dict.fromkeys(labels)), reason) for reason, labels in found.items()]


def kit_places(home, root):
    """The home and kit folders that hold managed or private files."""
    home, root = Path(home), Path(root)
    return [('home', home)] + [('home/' + n, home / n) for n in ('.agents', '.claude', '.codex')] + [
        ('kit', root), ('kit state', root / kit.STATE)]


def secret_places(root):
    """Recorded secret files and capture queues; empty when none is recorded."""
    import projects
    config = projects.private_json(Path(root) / kit.STATE / projects.A.CONFIG) or {}
    doc = projects.load(root) or projects.empty()
    places = [(name.replace('_', ' '), config[name]) for name in ('operator_secret_file', 'capture_dir', 'search_dir')
              if name in config]
    for route in doc['routes'].values():
        places += [('capture ' + name.replace('_', ' '), route[name]) for name in ('credential_file', 'queue_dir', 'status_file')]
    for e in doc['projects']:
        files = e.get('archive', {}).get('files', {})
        places += [(name.replace('_', ' '), files[name]) for name in ('capture_credential', 'search_secret', 'search_epoch')
                   if files.get(name)]
    return places


def preflight_drives(a):
    """Linux only: neither managed folders nor recorded secrets and queues may be on a Windows drive or host share."""
    if not sys.platform.startswith('linux'):
        return []
    reasons = on_drive(kit_places(a.home, a.kit))
    try:
        reasons += on_drive(secret_places(a.kit))
    except Exception as e:  # an unreadable record cannot prove where the secrets are
        reasons.append('recorded secret and queue locations cannot be read: ' + why(e))
    return reasons


class ModuleReason(str):
    """A preflight refusal that concerns one module: `setup` leaves that module out. Every other reason blocks all steps."""
    def __new__(cls, module, text):
        reason = super().__new__(cls, text)
        reason.module = module
        return reason


def preflight(a):
    """(reasons, kit state). phase1 refuses on any reason; setup only on those that are not a ModuleReason."""
    reasons = preflight_drives(a)

    for name, p in (('home', a.home), ('kit', a.kit), ('source', a.source), ('python', a.python)):
        if not Path(p).is_absolute():
            reasons.append(name + ' is not an absolute path')

    # realpath works even if the kit directory does not exist yet.
    home = Path(os.path.realpath(a.home))
    kit_root = Path(os.path.realpath(a.kit))
    source = Path(os.path.realpath(a.source))

    # home must be a real directory owned by the user and not writable by others.
    try:
        st = os.lstat(a.home)
        if (st.st_mode & 0o170000) != 0o40000:
            reasons.append('home is not a real directory')
        elif st.st_uid != os.getuid():
            reasons.append('home is not owned by the current user')
        elif st.st_mode & 0o022:
            reasons.append('home is group or world writable')
    except OSError:
        reasons.append('home does not exist')

    if inside(source, kit_root) or inside(kit_root, source):
        reasons.append('source and kit must not be inside each other')

    if inside(home, source) or inside(home, kit_root):
        reasons.append('source or kit contains home')

    for label, p in (('source', source), ('kit', kit_root)):
        for hidden in ('.agents', '.claude', '.codex'):
            if inside(p, home / hidden):
                reasons.append(label + ' is inside home/' + hidden)
            if inside(home / hidden, p):
                reasons.append('home/' + hidden + ' is inside ' + label)

    if a.agents:
        agents_real = Path(os.path.realpath(a.agents))
        if inside_same(agents_real, source) or inside_same(source, agents_real):
            reasons.append('agents input overlaps source')
        if inside_same(agents_real, kit_root) or inside_same(kit_root, agents_real):
            reasons.append('agents input overlaps the kit')
        for hidden in ('.agents', '.claude', '.codex'):
            if inside_same(agents_real, home / hidden) or inside_same(home / hidden, agents_real):
                reasons.append('agents input overlaps home/' + hidden)
        try:
            if inside_same(Path(export_base()), agents_real):
                reasons.append('temporary export directory would be created inside the agents input')
        except (OSError, ValueError):
            pass
        try:
            data = bootstrap_steps.read_agents(a.agents, kit.MAX)
            p = bootstrap_steps.plan_agents(kit, a.kit, a.home, a.agents, data)
            if p['status'] == 'BLOCKED':
                reasons.append(ModuleReason('agents', 'agents destination: ' + ', '.join(
                    sorted(n for n, v in p['files'].items() if v == 'BLOCK'))))
        except (ValueError, OSError) as e:
            reasons.append('agents input: ' + str(e))

    # The update that deletes the native handoff is refused while a hook still runs it: say so before the first step writes.
    try:
        kit.refuse_handoff_hooks(Path(a.kit), kit.current(Path(a.kit))['files'], a.home)
    except (ValueError, OSError, KeyError, TypeError) as e:
        reasons.append(kit.blocked_reason(e))

    # seed destinations must be absent unless the kit already registered instructions,
    # or a pending seed transaction of this kit verifiably published them (its rollback removes them).
    seeded = pending_seed_outputs(a.kit)
    stray, problem = home_strays(a.kit, home)
    if problem:
        reasons.append('bootstrap ownership record: ' + problem)
    if stray:
        reasons.append('unproven temporary paths left by an interrupted write (remove them after '
                       'checking they are temporary files): ' + ', '.join(stray))
    if not (Path(a.kit) / kit.STATE / 'instruction-registration.json').exists():
        reasons.extend(ModuleReason('instructions', 'entry file already present: ' + str(entry))
                       for entry in foreign_entries(home, seeded))

    owner = home / '.agents' / '.ai-factory-instructions' / 'owner.json'
    if owner.exists():
        try:
            data = json.loads(owner.read_text())
            if data.get('root') != str(a.kit):
                reasons.append('home bound to another kit')
        except (ValueError, OSError):
            reasons.append('home owner.json unreadable')

    try:
        kit.interpreter_identity(a.python)
    except (ValueError, OSError) as e:
        reasons.append('interpreter: ' + str(e))

    payload = None
    try:
        payload = export_release.inventory(a.source)
    except (ValueError, OSError) as e:
        reasons.append('source export scope: ' + str(e))
    if payload is not None:
        try:
            manifest = json.loads((Path(a.source) / 'release-manifest.json').read_text())
            bad = []
            for e in manifest.get('files', []):
                path = e.get('path')
                try:
                    digest = kit.digest(payload[path])
                except (KeyError, OSError, ValueError):
                    digest = None
                if digest != e.get('sha256'):
                    bad.append(str(path))
            for path in bad[:3]:
                reasons.append('source file differs from release manifest: ' + path)
        except (ValueError, OSError):
            pass

    state = kit_state(a.kit)
    if state == 'other':
        reasons.append('kit root is neither fresh nor installed')
        try:
            unproven = kit.recovery_state(a.kit)['unproven']
        except Exception:
            unproven = []
        if unproven:
            reasons.append('unproven paths left by an interrupted write: ' + ', '.join(unproven))
    elif state == 'recover':
        # An interrupted kit transaction is recovered only for the bootstrap run that started it.
        rs = kit.recovery_state(a.kit)
        try:
            prior = load_run(a.kit)
        except (OSError, ValueError):
            prior = None
        if rs['state'] in ('PENDING', 'UNREFERENCED') and not (prior is not None and open_run(prior)):
            reasons.append('kit holds an interrupted transaction that no open bootstrap run started')
    elif state == 'installed':
        # The install and seed steps cannot recover these either; refuse before the first write.
        unproven = kit_strays(a.kit)
        if unproven:
            reasons.append('unproven paths left by an interrupted write (remove them by hand after checking): '
                           + ', '.join(unproven))

    run = Path(a.kit) / kit.STATE / RUN
    if os.path.lexists(run):
        try:
            st = os.lstat(run)
            data = json.loads(run.read_text())
        except (ValueError, OSError):
            reasons.append('invalid run record')
        else:
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                    or st.st_uid != os.getuid() or (st.st_mode & 0o777) != 0o600):
                reasons.append('invalid run record')
            elif not (isinstance(data, dict) and isinstance(data.get('steps'), dict)
                      and set(data.get('steps')) == set(STEPS)
                      and all(v in ('PLANNED', 'APPLYING', 'DONE', 'FAILED', 'SKIPPED')
                              for v in data['steps'].values())
                      and isinstance(data.get('children', {}), dict)
                      and isinstance(data.get('inputs', {}), dict)
                      and isinstance(data.get('history', []), list)
                      and isinstance(data.get('attempts', []), list)
                      and isinstance(data.get('changed', False), bool)):
                reasons.append('invalid run record')
    if run.exists():
        try:
            rec = json.loads(run.read_text())
        except (ValueError, OSError):
            rec = None
        finished = rec is not None and not open_run(rec)
        if rec is not None and not finished:
            try:
                current = {k: v for k, v in collect_inputs(a).items() if k != 'prior_pin'}
            except (ValueError, OSError) as e:
                current = None
            recorded = {k: v for k, v in rec.get('inputs', {}).items() if k != 'prior_pin'}
            if current != recorded:
                reasons.append('unfinished run record with other inputs; finish or remove it first')
            else:
                # The python step may have pinned the approved interpreter since; any other
                # change of the pin is not this run's.
                try:
                    pin_now = collect_inputs(a)['prior_pin']
                except (ValueError, OSError):
                    pin_now = False
                approved = recorded.get('python') or {}
                was = rec.get('inputs', {}).get('prior_pin')
                python_ran = rec.get('steps', {}).get('python') in ('APPLYING', 'DONE', 'FAILED')
                if pin_now != was and not (python_ran and isinstance(pin_now, dict) and all(
                        pin_now.get(k) == approved.get(k) for k in ('path', 'resolved', 'sha256'))):
                    reasons.append('interpreter pin changed outside this run; finish or remove the run record first')

    reasons.extend(preflight_more(a, payload))
    return (reasons, state)

def preflight_more(a, payload):
    """Further read-only refusals; returns a list of reasons. payload is preflight's source inventory (None: refused there)."""
    import stat
    reasons = []
    user = os.getuid()
    # 1. Canonical paths (no relative paths, '..' or symlinked components).
    for name, value in (('home', a.home), ('kit', a.kit), ('source', a.source),
                        ('agents', a.agents)):
        if value is None:
            continue
        try:
            kit.absolute(Path(value))
        except ValueError as exc:
            reasons.append('%s: %s' % (name, exc))
        if name == 'kit':
            try:
                kit.safe_root(Path(a.kit))
            except ValueError as exc:
                reasons.append('kit: %s' % exc)
    # 2. Home ancestors: real directories owned by uid 0 or the user,
    #    not group/world-writable unless the sticky bit is set.
    for q in Path(os.path.realpath(a.home)).parents:
        try:
            st = os.lstat(q)
        except OSError:
            reasons.append('unsafe home ancestor: %s' % q)
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, user) \
                or ((st.st_mode & (stat.S_IWGRP | stat.S_IWOTH))
                    and not (st.st_mode & stat.S_ISVTX)):
            reasons.append('unsafe home ancestor: %s' % q)
    # 3. Managed home directories must be user-owned real dirs, not
    #    group/world-writable.
    for rel in ('.agents', '.claude', '.codex'):
        managed = a.home / rel
        if not os.path.lexists(managed):
            continue
        try:
            st = os.lstat(managed)
        except OSError:
            reasons.append('unsafe managed directory: %s' % managed)
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != user \
                or (st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            reasons.append('unsafe managed directory: %s' % managed)
    # 4. Codex override marker must not be present.
    if os.path.lexists(a.home / '.codex' / 'AGENTS.override.md'):
        text = 'Codex AGENTS.override.md present: %s' % (a.home / '.codex' / 'AGENTS.override.md')
        # Once instructions are registered, the kit update itself goes through them and refuses it too.
        reasons.append(text if instruction_routed(a) else ModuleReason('instructions', text))
    # 5. Checksum manifest must match the release exactly.
    import re
    import json
    import tempfile
    if payload is None:
        return reasons
    try:
        text = (a.source / 'checksums.sha256').read_text()
    except OSError:
        text = ''
    root = Path(a.kit)
    expected = (set(payload) | {'release-manifest.json'}) - {'checksums.sha256'}
    listed = {}
    malformed = False
    for line in text.splitlines():
        match = re.fullmatch(r'[a-f0-9]{64}  ([^\s]+)', line)
        if match is None or match.group(1) in listed:
            malformed = True
            break
        listed[match.group(1)] = match.group(0)[:64]
    if malformed:
        reasons.append('checksums.sha256 is malformed')
        return reasons
    odd = sorted(set(listed) - expected) + sorted(expected - set(listed))
    if odd:
        reasons.append('checksums.sha256 inventory differs from the release: %s'
                       % ', '.join(odd[:3]))
        return reasons
    try:
        manifest = (a.source / 'release-manifest.json').read_bytes()
    except OSError:
        manifest = None
    mismatch = []
    for name in sorted(expected):
        data = manifest if name == 'release-manifest.json' else payload[name]
        if data is None or kit.digest(data) != listed[name]:
            mismatch.append(name)
            if len(mismatch) >= 3:
                break
    for name in mismatch:
        reasons.append('checksums.sha256 does not match the source: %s' % name)
    # 6. The temporary directory must not sit inside home, kit or source.
    def inside(child, parent):
        return child == parent or str(child).startswith(str(parent) + os.sep)

    base = export_base()
    for value in (a.home, a.kit, a.source):
        if value is None:
            continue
        if inside(base, Path(os.path.realpath(value))):
            reasons.append('temporary directory is inside home, kit or source')
            break
    # 7. Instruction home state and kit registration (read-only).
    try:
        import instruction_update
        instruction_update.check_home(kit, Path(a.home), Path(a.kit))
    except (ValueError, OSError) as e:
        reasons.append('home instruction state: %s' % e)
    reg = root / kit.STATE / 'instruction-registration.json'
    if os.path.lexists(reg):
        try:
            data = json.loads(reg.read_text())
            home_of = data.get('spec', {}).get('home')
        except (OSError, ValueError, AttributeError):
            home_of = None
        if home_of != str(a.home):
            reasons.append('kit is registered for another home')
    # 8. Skills folder plan.
    try:
        import bootstrap_steps
    except ImportError:
        return reasons
    try:
        p = bootstrap_steps.plan_skills(kit, a.kit, a.home)
    except (ValueError, OSError) as e:
        p = {'status': 'BLOCKED', 'shared': 'unknown', 'link': str(e)}
    if p['status'] == 'BLOCKED':
        reasons.append(ModuleReason('skills', 'skills folder: shared=%s link=%s' % (p['shared'], p['link'])))
    return reasons


def export_base():
    """Export base from TMPDIR (or /tmp) without the writability probe tempfile.gettempdir() performs."""
    return Path(os.path.realpath(os.environ.get('TMPDIR') or '/tmp'))


def run_path(k):
    return Path(k) / kit.STATE / RUN

def save_run(k, record):
    state = Path(k) / kit.STATE
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    kit.atomic(run_path(k), kit.encode(record), mode=0o600)

def load_run(k):
    p = run_path(k)
    return json.loads(p.read_text()) if p.exists() else None

class StepError(Exception):
    pass


def child_error(out):
    """Cut the JSON before a partial word so the path filter sees whole paths."""
    text = json.dumps(out, ensure_ascii=False)
    if len(text) > 500 and text[500] != ' ':
        return StepError(text[:500].rpartition(' ')[0])
    return StepError(text[:500])

def two_phase(argv_plan, home, execute=False, extra_env=None, ctx=None, step=None, baseline=None, child=None):
    rc, out = run_child(argv_plan, home, extra_env)
    if ctx is not None and 'projects' in out:
        ctx['projects'] = out['projects']  # kit.py's read-only check of every listed project
    if out.get('status') == 'NOOP':
        return ('NOOP', out.get('plan_id'), out.get('transaction'))
    if rc != 0 or out.get('status') != 'PLANNED' or not out.get('plan_id'):
        raise child_error(out)
    if ctx is not None and step is not None:
        ctx['children'][step] = {'plan_id': out['plan_id'], 'transaction': None, 'baseline': baseline, 'child': child}
        if 'save' in ctx:
            ctx['save']()
    apply_argv = list(argv_plan)
    if execute:
        apply_argv.append('--execute')
    apply_argv += ['--plan-id', out['plan_id'], '--exclusive-window']
    rc, out = run_child(apply_argv, home, extra_env)
    if ctx is not None and 'projects' in out:
        ctx['projects'] = out['projects']
    if rc != 0 or out.get('status') not in ('APPLIED', 'NOOP'):
        if ctx is not None and step is not None and out.get('transaction'):
            ctx['children'][step]['transaction'] = out.get('transaction')
            ctx['save']()
        raise child_error(out)
    if ctx is not None and step is not None:
        ctx['children'][step]['transaction'] = out.get('transaction')
        if 'save' in ctx:
            ctx['save']()
    return ('DONE' if out.get('status') == 'APPLIED' else 'NOOP',
            out.get('plan_id'), out.get('transaction'))

def kit_attempts(ctx):
    """This run's install attempts dispatched to the kit child itself (newest first)."""
    attempts = [ctx['children'].get('install') or {}] + list(reversed(ctx['children'].get('install_attempts') or []))
    return [x for x in attempts if isinstance(x, dict) and x.get('plan_id') and x.get('child') != 'instruction']


def check_ours(rs, new, mine, what):
    """Refuse a pending child transaction this run did not start (UNREFERENCED is left as history)."""
    # Only a PENDING transaction is acted on (rolled back). An UNREFERENCED receipt has no
    # progress by construction and is left as history.
    if rs['state'] == 'PENDING' and rs['id'] is not None and (
            rs['id'] not in new or len(new) > 1 or rs.get('plans', {}).get(rs['id']) not in mine):
        raise StepError(what + ' transaction was not started by this run: ' + rs['id'])
    if rs['state'] == 'PENDING' and rs['id'] is None:
        raise StepError(what + ' pending transaction has no id')


def step_export(a, ctx):
    base = export_base()
    if inside(base, a.kit) or inside(base, a.home) or inside(base, a.source):
        raise StepError('temporary directory overlaps kit, home or source')
    if ctx.get('export'):
        pkg = ctx['export']()
    else:
        pkg = Path(tempfile.mkdtemp(prefix='ai-factory-bootstrap-', dir=base)) / 'package'
        export_release.export(a.source, pkg)
    rc, out = run_child([pkg / 'tools' / 'verify_release.py', '--root', pkg], a.home)
    if out.get('status') != 'PASS':
        raise StepError('verify_release: ' + str(out.get('status')))
    ctx['package'] = pkg
    return 'DONE'

def step_install(a, ctx):
    kp = ctx['package'] / 'tools' / 'kit.py'
    if instruction_routed(a):
        # Once registered, kit updates go through the instruction child: recover and dispatch there.
        rs, earlier = recover_instruction(a, ctx, 'install')
        if instruction_routed(a):
            return dispatch_instruction(a, ctx, 'install', rs, earlier)
        # The recovered transaction was the first registration: the kit is plain again.
    kit_runs = kit_attempts(ctx)
    earlier = next((x['baseline'] for x in kit_runs if x.get('baseline') is not None), [])
    rs = kit.recovery_state(a.kit, history=earlier)
    new = sorted(set(rs['receipts']) - set(earlier))
    if rs['state'] == 'AMBIGUOUS' or rs['unproven']:
        raise StepError('kit state is not recoverable: ' + ', '.join(rs['unproven']))
    mine = {x['plan_id'] for x in kit_runs}
    check_ours(rs, new, mine, 'kit')
    if rs['state'] == 'PENDING':
        argv = [kp, 'rollback', '--root', a.kit, '--transaction', rs['id']]
        rc, out = run_child(argv, a.home)
        if out.get('status') == 'PLANNED':
            rc, out = run_child(argv + ['--execute', '--plan-id', out['plan_id'], '--exclusive-window'], a.home)
        if out.get('status') == 'NOOP' and kit.pending(a.kit) == rs['id']:
            rc, out = run_child(argv + ['--execute', '--plan-id', out.get('plan_id') or 'noop', '--exclusive-window'], a.home)
        if out.get('status') not in ('ROLLED_BACK', 'NOOP'):
            raise child_error(out)
        if kit.pending(a.kit) is not None:
            raise StepError('kit rollback left its pending marker')
        note_recovered(ctx, 'install', rs['id'], out.get('status'))
    if rs['state'] == 'ROLLED_BACK' and rs['id'] and rs['id'] in new and rs['plans'].get(rs['id']) in mine:
        # A rollback this run started finished, but its result was not recorded.
        note_recovered(ctx, 'install', rs['id'], 'ROLLED_BACK')
    attempt = keep_attempt(ctx, 'install')
    lost = (rs['state'] == 'COMMITTED' and rs['id'] not in earlier and attempt.get('transaction') is None
            and attempt.get('baseline') is not None and attempt.get('plan_id')
            and rs['plans'].get(rs['id']) == attempt.get('plan_id'))
    action = 'update' if kit.current(a.kit)['files'] else 'install'
    argv = [kp, action, '--package', ctx['package'], '--root', a.kit]
    for name in ctx['components']:
        argv += ['--component', name]
    baseline = sorted(kit.recovery_state(a.kit)['receipts'])
    status, plan_id, transaction = two_phase(argv, execute=True, home=a.home, ctx=ctx, step='install', baseline=baseline)
    if lost and status == 'NOOP':
        # The child committed this run's install but died before returning its id:
        # the update plan is NOOP, so record the committed transaction and finish.
        attempt['transaction'] = rs['id']
        attempt['recovered'] = True
        ctx['save']()
        return 'DONE'
    return status

def step_python(a, ctx):
    kp = a.kit / 'tools' / 'kit.py'
    plan_argv = [kp, 'python', 'set', '--root', a.kit, a.python]
    rc, out = run_child(plan_argv, a.home)
    if out.get('status') not in ('NOOP', 'PLANNED'):
        raise child_error(out)
    approved = ctx['inputs']['python']
    after = out.get('after') or {}
    if any(after.get(k) != approved.get(k) for k in ('path', 'resolved', 'sha256')):
        raise StepError('interpreter changed since preview')
    if out.get('status') == 'NOOP':
        return 'NOOP'
    ctx['children']['python'] = {'plan_id': out['plan_id'], 'transaction': None}
    ctx['save']()
    apply_argv = plan_argv + ['--plan-id', out['plan_id'], '--exclusive-window']
    rc, out = run_child(apply_argv, a.home)
    if rc != 0 or out.get('status') != 'APPLIED':
        raise child_error(out)
    ctx['children']['python']['pin'] = out.get('after')
    ctx['save']()
    return 'DONE'

def instruction_routed(a):
    """True once kit updates go through the instruction child (registered, or its transaction pending)."""
    st = a.kit / kit.STATE
    return any((st / n).exists() for n in ('instruction-registration.json', 'instruction-update-pending.json'))


def instruction_attempts(ctx):
    """This run's attempts dispatched to the instruction child: every seed attempt, and
    install attempts made after registration."""
    out = []
    for step in ('install', 'seed'):
        for x in [ctx['children'].get(step) or {}] + list(ctx['children'].get(step + '_attempts') or []):
            if isinstance(x, dict) and x.get('plan_id') and (step == 'seed' or x.get('child') == 'instruction'):
                out.append(x)
    return out


def roll_back(kp, a, ident, marker):
    """Roll back an outer transaction through its own tool; its pending marker must be gone afterwards."""
    marker = a.kit / kit.STATE / marker
    argv = [kp, 'rollback', '--root', a.kit, '--transaction', ident]
    env = {'CODEX_HOME': str(a.home / '.codex')}
    rc, out = run_child(argv, a.home, env)
    if out.get('status') == 'PLANNED' or (out.get('status') == 'NOOP' and marker.exists()):
        # A NOOP plan with the marker still present is a finished rollback: the child clears its own marker.
        rc, out = run_child(argv + ['--execute', '--plan-id', out.get('plan_id') or 'noop', '--exclusive-window'], a.home, env)
    if out.get('status') not in ('ROLLED_BACK', 'NOOP') or marker.exists():
        raise child_error(out)
    return out['status']


def recover_instruction(a, ctx, step):
    """Classify and recover the instruction child for this run. Returns (state, earlier receipt ids)."""
    import instruction_update
    kp = ctx['package'] / 'tools' / 'kit.py'
    attempts = instruction_attempts(ctx)
    earlier = sorted({i for x in attempts for i in (x.get('baseline') or [])})
    mine = {x['plan_id'] for x in attempts}
    rs = instruction_update.recovery_state(kit, a.kit, history=earlier)
    new = sorted(set(rs['receipts']) - set(earlier))
    # The instruction child scans its target folders; bootstrap's own verified stages there are not strays.
    own, _ = bootstrap_steps.home_stages(kit, a.kit, a.home)
    rs['unproven'] = [u for u in rs['unproven'] if u not in own]
    if rs['state'] == 'AMBIGUOUS' or rs['unproven']:
        raise StepError('instruction state is not recoverable: ' + ', '.join(rs['unproven']))
    check_ours(rs, new, mine, 'instruction')
    if rs['state'] == 'PENDING':
        note_recovered(ctx, step, rs['id'], roll_back(kp, a, rs['id'], 'instruction-update-pending.json'))
    if rs['state'] == 'ROLLED_BACK' and rs['id'] and rs['id'] in new and rs['plans'].get(rs['id']) in mine:
        note_recovered(ctx, step, rs['id'], 'ROLLED_BACK')
    return rs, earlier


def note_recovered(ctx, step, transaction, status):
    """Record a recovered child transaction once, under the step that first recovered it."""
    rec = ctx['children'].setdefault('recovered', [])
    if not any(r.get('transaction') == transaction for r in rec):
        rec.append({'step': step, 'transaction': transaction, 'status': status})
        ctx['save']()


def keep_attempt(ctx, step):
    """Keep the current attempt in <step>_attempts (last 10) before the next dispatch replaces it."""
    attempt = ctx['children'].get(step) or {}
    if attempt.get('plan_id'):
        ctx['children'].setdefault(step + '_attempts', []).append(dict(attempt))
        ctx['children'][step + '_attempts'] = ctx['children'][step + '_attempts'][-10:]
    return attempt


def dispatch_instruction(a, ctx, step, rs, earlier, spec=None):
    """Plan and apply a kit update through the instruction child, with lost-result recovery."""
    import instruction_update
    attempt = keep_attempt(ctx, step)
    lost = (rs['state'] == 'COMMITTED' and rs['id'] not in earlier and attempt.get('transaction') is None
            and attempt.get('baseline') is not None and attempt.get('plan_id')
            and rs['plans'].get(rs['id']) == attempt.get('plan_id'))
    baseline = sorted(instruction_update.recovery_state(kit, a.kit)['receipts'])
    argv = [ctx['package'] / 'tools' / 'kit.py', 'update', '--package', ctx['package'], '--root', a.kit]
    if spec is not None:
        argv += ['--instruction-spec', spec]
    for name in ctx['components']:
        argv += ['--component', name]
    status, plan_id, transaction = two_phase(
        argv, execute=True, home=a.home, ctx=ctx, step=step, baseline=baseline,
        extra_env={'CODEX_HOME': str(a.home / '.codex')}, child='instruction')
    if lost and status == 'NOOP':
        attempt['transaction'] = rs['id']
        attempt['recovered'] = True
        ctx['save']()
        return 'DONE'
    return status


def seed_spec(a):
    return {
        'schema': 1,
        'home': str(a.home),
        'managed_root': str(a.kit),
        'targets': [{'recipe': r, 'project': None, 'fragment': ''}
                    for r in ('seed-agents-entry', 'seed-claude-entry', 'seed-codex-entry')],
    }


def step_seed(a, ctx):
    spec = a.kit / kit.STATE / 'bootstrap-seed-spec.json'
    spec_bytes = kit.encode(seed_spec(a))
    try:
        current = spec.read_bytes()
    except OSError:
        current = None
    if current != spec_bytes:
        kit.atomic(spec, spec_bytes, mode=0o600)
    rs, earlier = recover_instruction(a, ctx, 'seed')
    return dispatch_instruction(a, ctx, 'seed', rs, earlier, spec)

def step_skills(a, ctx):
    try:
        python = kit.approved_interpreter(a.kit)
    except ValueError as e:
        raise StepError(str(e))

    def links():
        shared = a.home / '.agents' / 'skills'
        if not shared.is_dir():
            return []
        return sorted((str(p.relative_to(shared)), os.readlink(p))
                      for p in shared.rglob('*')
                      if p.is_symlink() and len(p.relative_to(shared).parts) <= 2)

    try:
        before_plan = bootstrap_steps.plan_skills(kit, a.kit, a.home)
        before = links()
        bootstrap_steps.apply_skills(kit, a.kit, a.home, python)
    except (ValueError, OSError) as e:
        raise StepError(str(e))
    return 'NOOP' if (before_plan['shared'] == 'dir' and before_plan['link'] == 'ok'
                      and links() == before) else 'DONE'

def step_agents(a, ctx):
    if not a.agents:
        return 'SKIPPED'
    if sha256_file(Path(a.agents) / 'SHA256SUMS') != ctx['inputs']['agents']:
        raise StepError('agents input changed since preview')
    try:
        p = bootstrap_steps.plan_agents(kit, a.kit, a.home, a.agents)
        if p['status'] == 'PLANNED' and all(v == 'NOOP' for v in p['files'].values()):
            return 'NOOP'
        bootstrap_steps.apply_agents(kit, a.kit, a.home, a.agents)
    except (ValueError, OSError) as e:
        raise StepError(str(e))
    return 'DONE'

def step_routing(a, ctx):
    try:
        r = bootstrap_steps.apply_routing(kit, a.kit)
    except (ValueError, OSError) as e:
        raise StepError(str(e))
    return 'NOOP' if r['status'] in ('NOOP', 'KEPT') else 'DONE'

STEP_FUNCS = dict(zip(STEPS, (step_export, step_install, step_python,
                              step_seed, step_skills, step_agents, step_routing)))

import argparse


def emit(obj, code):
    print(json.dumps(obj, indent=2, sort_keys=True))
    return code


def phase1(a):
    for name in ('home', 'kit', 'source', 'agents'):
        value = getattr(a, name)
        if value is not None:
            setattr(a, name, Path(value))
    reasons, state = preflight(a)
    if reasons:
        return emit({'status': 'BLOCKED', 'reasons': reasons}, 1)
    inputs = collect_inputs(a)
    pid = preview_id(inputs)
    moved = package_steps(a.kit)  # read now: the update drops these components
    if not a.apply:
        return emit({'status': 'PREVIEW',
                     'preview_id': pid,
                     'kit_state': state,
                     'inputs': inputs,
                     'steps': {s: ('SKIPPED' if s == 'agents' and not a.agents
                                   else 'PLANNED') for s in STEPS}, **moved}, 0)
    if not a.preview_id or not a.exclusive_window:
        return emit({'status': 'BLOCKED',
                     'reasons': ['--apply requires --preview-id and --exclusive-window']}, 1)
    if a.preview_id != pid:
        return emit({'status': 'BLOCKED',
                     'reasons': ['inputs changed since the preview; run a new preview']}, 1)
    out, _ = run_steps(a, inputs, selection(a.kit))
    return emit(out, 1) if out['status'] == 'BLOCKED' else emit({**out, **moved}, 0)


def run_steps(a, inputs, components, selected=STEPS, export=None):
    """Run the selected steps in order and record them; the others are saved as SKIPPED.

    export returns the folder of a verified release to use instead of a new temporary one.
    Returns (report, project rows of the last kit command or None).
    """
    pid = preview_id(inputs)
    ctx = {'inputs': inputs,
           'children': {},
           'components': components,
           'export': export,
           'action': 'update' if kit_state(a.kit) == 'installed' else 'install'}
    old = load_run(a.kit)
    finished = old is not None and not open_run(old)
    if old is None or finished:
        history = (old or {}).get('history', [])
        if old is not None and old.get('changed') is not False:
            # A run known to have changed nothing adds nothing to history and must not push earlier
            # evidence out. A record without the flag (earlier version) is kept.
            history = (history + [{k: v for k, v in old.items() if k != 'history'}])[-10:]
        record = {'schema': 1, 'steps': {s: 'PLANNED' for s in STEPS}, 'children': {}, 'history': history,
                  'changed': False}
    else:
        record = old
        stopped = stopped_entry(record)
        record.pop('stopped', None)
        record.setdefault('attempts', []).append({
            **{k: record.get(k) for k in ('preview_id', 'inputs', 'action', 'components', 'package')},
            'steps': dict(record.get('steps', {})),
            **({'stopped': {k: v for k, v in stopped.items() if k != 'after'}} if stopped else {}),
        })
        record['attempts'] = record['attempts'][-10:]
        record.setdefault('children', {})
        # An interrupted attempt may have written before its result was saved: count it as a change.
        record['changed'] = True
    record['steps'].update({s: 'SKIPPED' for s in STEPS if s not in selected})
    ctx['children'] = record['children']
    record.update({'preview_id': pid, 'inputs': inputs, 'components': ctx['components'], 'action': ctx['action']})
    def save():
        if 'package' in ctx:
            record['package'] = str(ctx['package'])
        save_run(a.kit, record)
    ctx['save'] = save

    def failed(step, reason):
        note_stop(record, step, reason)
        try:
            save()
        except OSError:
            pass  # the step's own error is the one to report; the record then says "without a result"
    save()
    results = {}
    for step in STEPS:
        if step not in selected:
            results[step] = 'SKIPPED'
            continue
        record['steps'][step] = 'APPLYING'
        ctx['save']()
        try:
            result = STEP_FUNCS[step](a, ctx)
        except (StepError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            failed(step, str(exc))
            return {'status': 'BLOCKED', 'step': step, 'reason': str(exc), 'steps': results}, ctx.get('projects')
        except Exception as exc:  # not a refusal: the caller reports it, the record keeps the reason
            failed(step, why(exc))
            raise
        record['steps'][step] = 'SKIPPED' if result == 'SKIPPED' else 'DONE'
        if result == 'DONE' and step != 'export':
            record['changed'] = True  # saved with the step, in the same write
        if 'package' in ctx:
            record['package'] = str(ctx['package'])
        save_run(a.kit, record)
        results[step] = result
    changed = any(results[s] == 'DONE' for s in STEPS if s != 'export')
    return {'status': 'APPLIED' if changed else 'NOOP', 'steps': results}, ctx.get('projects')


def setup(a):
    import setup_host
    run = setup_host.Setup(a)
    try:
        result, code = run.run()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return emit({'status': 'BLOCKED', 'reasons': [run.text(why(exc))]}, 1)
    if a.json:
        return emit(result, code)
    print(setup_host.render(result))
    return code


def port(text):
    if not text.isascii() or not text.isdigit() or not 1024 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError('must be a number from 1024 to 65535')
    return int(text)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='bootstrap_host.py')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('phase1')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--source', required=True)
    p.add_argument('--python', required=True)
    p.add_argument('--agents')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--preview-id')
    p.add_argument('--exclusive-window', action='store_true')
    p = sub.add_parser('import', help='save a running Compose archive for restore and leave it stopped')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--compose-project', required=True)
    p.add_argument('--context')
    p.add_argument('--to', required=True)
    p.add_argument('--json', action='store_true')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--preview-id')
    p.add_argument('--exclusive-window', action='store_true')
    p = sub.add_parser('backup', help='save the local archive created by setup')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--to', required=True)
    p.add_argument('--json', action='store_true')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--preview-id')
    p.add_argument('--exclusive-window', action='store_true')
    p = sub.add_parser('update-archive', help='update the managed archive server or resume its return')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--backup')
    p.add_argument('--json', action='store_true')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--preview-id')
    p.add_argument('--exclusive-window', action='store_true')
    p = sub.add_parser('restore', help='restore an archive backup from setup')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--from', dest='source', required=True)
    p.add_argument('--context')
    p.add_argument('--json', action='store_true')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--preview-id')
    p.add_argument('--exclusive-window', action='store_true')
    p = sub.add_parser('check', help='check the installed kit and its projects')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--context')
    p.add_argument('--json', action='store_true')
    p.add_argument('--project', help='one listed project name or path for --probe')
    p.add_argument('--probe', action='store_true', help='send permanent synthetic records. An older queued turn may be sent. '
                   'Claude adds a status line. The probe leaves queue receipts.')
    p = sub.add_parser('setup', help='what is present and missing; with --apply installs what has an installer')
    p.add_argument('--home', required=True)
    p.add_argument('--kit', required=True)
    p.add_argument('--project', action='append', default=[], help='a Git checkout to connect; repeatable')
    p.add_argument('--capture', action='append', default=[], metavar='PROJECT',
                   help='turn capture on for this listed project (name or folder): Claude Code, and Codex when this home uses it; repeatable')
    p.add_argument('--python', help='absolute Python 3.13+ to pin; default: the pinned one, else the newest that passes')
    p.add_argument('--context', help='Docker context for a new archive or dashboard; needed when several engines answer')
    p.add_argument('--no-dashboard', action='store_true', help='leave the dashboard out of this run')
    p.add_argument('--archive-port', type=port, metavar='N', help='loopback port of a new archive, 1024-65535; default: 8780')
    p.add_argument('--new-archive', action='store_true',
                   help='create an archive although another Docker context holds an archive or could not be searched')
    p.add_argument('--json', action='store_true')
    p.add_argument('--apply', action='store_true', help='run the actions of the preview')
    p.add_argument('--preview-id')
    p.add_argument('--exclusive-window', action='store_true')
    a = parser.parse_args(argv)
    try:
        if a.command in ('backup', 'restore', 'import', 'update-archive'):
            import archive_backup
            return archive_backup.run(a)
        if a.command == 'check':
            import host_check
            return host_check.run(a)
        return setup(a) if a.command == 'setup' else phase1(a)
    except (ValueError, OSError, KeyError) as exc:
        return emit({'status': 'BLOCKED', 'reasons': [str(exc)]}, 1)


if __name__ == '__main__':
    sys.exit(main())
