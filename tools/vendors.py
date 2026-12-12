"""Manage private model declarations. This command never launches an agent."""

import argparse
import json
from pathlib import Path
import re
from contextlib import contextmanager, nullcontext


ROLES = {
    'orchestrator': ('deep', 'medium'),
    'author': ('deep', 'high'),
    'reviewer': ('deep', 'high'),
    'coder': ('balanced', 'medium'),
    'helper': ('fast', 'low'),
    'mechanical': ('fast', 'medium'),
}
TIERS = ('fast', 'balanced', 'deep', 'frontier')
NEUTRAL = ('low', 'medium', 'high', 'xhigh', 'max')
HOSTS = ('claude-code', 'codex-cli', 'antigravity', 'other')
EXAMPLES = ('claude', 'codex', 'antigravity')
FALLBACKS = ('ask', 'next')
FILENAME = 'model-routing.json'
PROFILE_DIR = Path(__file__).resolve().parents[1] / 'ai-factory' / 'vendors'


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r'[a-z0-9][a-z0-9_-]*', value)


def label(value):
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and value.isprintable())


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f'non-finite JSON constant: {value}')


def encode_routing(data):
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def read_state(kit, path):
    raw = kit.regular(path, mode=0o600)
    if raw is None:
        return raw, {'schema_version': 1, 'vendors': {}, 'roles': {}}
    try:
        data = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)
        if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
                or data['schema_version'] != 1
                or not isinstance(data.get('vendors'), dict)
                or not isinstance(data.get('roles'), dict)):
            raise ValueError('expected schema version 1 with vendors and roles objects')
    except (ValueError, RecursionError) as exc:
        raise ValueError('corrupt model-routing.json or unsupported schema') from exc
    return raw, data


def validate_profile(profile):
    if not isinstance(profile, dict) or profile.get('host') not in HOSTS:
        raise ValueError('invalid vendor profile or host')
    tiers = profile.get('tiers')
    if (not isinstance(tiers, dict) or not tiers
            or any(tier not in TIERS or not label(model) for tier, model in tiers.items())):
        raise ValueError('vendor tiers must map known tiers to model names')
    efforts = profile.get('efforts')
    if (not isinstance(efforts, list) or not efforts or not all(map(label, efforts))
            or len(set(efforts)) != len(efforts)):
        raise ValueError('invalid vendor effort vocabulary')
    mapping = profile.get('effort_map')
    if (not isinstance(mapping, dict)
            or any(key not in NEUTRAL or value not in efforts for key, value in mapping.items())):
        raise ValueError('invalid neutral effort mapping')
    recommended = profile.get('recommended_efforts', {})
    if not isinstance(recommended, dict) or any(value not in efforts for value in recommended.values()):
        raise ValueError('invalid recommended effort map; values must be in the vendor effort vocabulary')
    template = profile.get('launch_template')
    if 'launch_template' in profile and (
            not isinstance(template, list) or not all(map(label, template))
            or not template or '<model>' not in template
            or not any('<effort>' in arg for arg in template)):
        raise ValueError('launch template must be an argument array with model and effort placeholders')


def host_settings(host):
    if host == 'antigravity':
        return {'efforts': ['Low', 'Medium', 'High', 'Extra'],
                'effort_map': dict(zip(NEUTRAL, ('Low', 'Medium', 'High', 'Extra', 'Extra')))}
    return {'efforts': list(NEUTRAL) + (['ultra'] if host == 'codex-cli' else []),
            'effort_map': dict(zip(NEUTRAL, NEUTRAL))}


def change_profile(args, vendors):
    if not identifier(args.name):
        raise ValueError('invalid vendor name')
    exists = args.name in vendors
    if args.command == 'add' and exists:
        raise ValueError('vendor already exists; use update')
    if args.command == 'update' and not exists:
        raise ValueError('unknown vendor; use add')

    tiers = {}
    for assignment in args.tier:
        tier, _, model = assignment.partition('=')
        if tier not in TIERS or not label(model) or tier in tiers:
            raise ValueError('--tier expects one TIER=MODEL per tier')
        tiers[tier] = model

    if args.command == 'add' and args.from_example:
        profile = json.loads((PROFILE_DIR / f'{args.from_example}.json').read_bytes(),
                             parse_constant=reject_constant)
        if profile.get('host') != args.host:
            raise ValueError('example host does not match --host')
    elif args.command == 'add':
        profile = {'host': args.host, 'tiers': {}, **host_settings(args.host)}
    else:
        profile = vendors[args.name]
        if not isinstance(profile, dict) or not isinstance(profile.get('tiers'), dict):
            raise ValueError('vendor update requires an existing tier map')
        if args.host and args.host != profile.get('host'):
            missing = profile['tiers'].keys() - tiers.keys()
            if missing:
                raise ValueError('host change requires a new --tier TIER=MODEL for each existing tier: '
                                 + ', '.join(sorted(missing)))
            profile = {'host': args.host, 'tiers': {}, **host_settings(args.host)}
    vendors[args.name] = {**profile, 'tiers': {**profile['tiers'], **tiers}}


def resolve_candidate(role, candidate, vendors):
    if not isinstance(candidate, dict):
        raise ValueError('invalid candidate')
    vendor = candidate.get('vendor')
    if not identifier(vendor):
        raise ValueError('invalid vendor name')
    if vendor not in vendors:
        raise ValueError(f'unknown vendor: {vendor}')
    profile = vendors[vendor]
    validate_profile(profile)
    tier = candidate.get('tier')
    if tier not in TIERS or tier not in profile['tiers']:
        raise ValueError(f'tier unavailable for vendor {vendor}')
    effort = candidate.get('effort', ROLES[role][1])
    if not label(effort):
        raise ValueError(f'invalid effort for vendor {vendor}')
    effective = profile['effort_map'].get(effort, effort)
    if effective not in profile['efforts']:
        raise ValueError(f'effort {effort} outside vocabulary for vendor {vendor}')
    result = {'status': 'CONFIGURED', 'vendor': vendor, 'host': profile['host'], 'tier': tier,
              'model': profile['tiers'][tier], 'effort': effective}
    if 'launch_template' in profile:
        result['launch_template'] = profile['launch_template']
    return result


def read_assignment(assignment):
    if not isinstance(assignment, dict) or assignment.get('fallback') not in FALLBACKS:
        raise ValueError('invalid role assignment or fallback')
    candidates = assignment.get('candidates')
    if not isinstance(candidates, list) or not candidates:
        raise ValueError('missing role candidates')
    return candidates


def validate_state(data):
    vendors = data['vendors']
    for name, profile in vendors.items():
        if not identifier(name):
            raise ValueError('invalid vendor name')
        validate_profile(profile)
    for role, assignment in data['roles'].items():
        if role not in ROLES:
            raise ValueError(f'unknown role: {role}')
        for candidate in read_assignment(assignment):
            resolve_candidate(role, candidate, vendors)


def assign(spec, fallback, data):
    role, _, value = spec.partition('=')
    if role not in ROLES:
        raise ValueError('--role expects ROLE=VENDOR:TIER[:EFFORT][,…]')
    candidates = []
    for entry in value.split(','):
        parts = entry.split(':')
        if len(parts) not in (2, 3):
            raise ValueError('candidate must be VENDOR:TIER[:EFFORT]')
        vendor, tier = parts[:2]
        candidate = {'vendor': vendor, 'tier': tier}
        if len(parts) == 3:
            candidate['effort'] = parts[2]
        candidates.append(candidate)
    data['roles'][role] = {'candidates': candidates, 'fallback': fallback}


def show_role(role, data, unavailable):
    tier, effort = ROLES[role]
    result = {'default_tier': tier, 'default_effort': effort}
    if unavailable or role not in data['roles']:
        return {**result, 'status': 'UNBOUND', 'reason': unavailable or 'role is not assigned'}
    assignment = data['roles'][role]
    try:
        candidates = read_assignment(assignment)
    except ValueError as exc:
        return {**result, 'status': 'UNBOUND', 'reason': str(exc)}
    rows = []
    for candidate in candidates:
        try:
            rows.append(resolve_candidate(role, candidate, data['vendors']))
        except ValueError as exc:
            rows.append({'status': 'UNBOUND', 'reason': str(exc)})
    primary = rows[0]
    result.update(status=primary['status'], fallback=assignment['fallback'], candidates=rows)
    if 'reason' in primary:
        result['reason'] = primary['reason']
    return result


def parse(argv):
    parser = argparse.ArgumentParser(prog='kit.py vendor', description=__doc__)
    verbs = parser.add_subparsers(dest='command', required=True)
    for command in ('add', 'update', 'assign', 'show'):
        verb = verbs.add_parser(command)
        verb.add_argument('--root', type=Path, required=True)
        if command != 'show':
            verb.add_argument('--apply', action='store_true')
        if command in ('add', 'update'):
            verb.add_argument('--name', required=True)
            verb.add_argument('--host', choices=HOSTS, required=command == 'add')
            verb.add_argument('--tier', action='append', default=[], metavar='TIER=MODEL')
        if command == 'add':
            verb.add_argument('--from-example', choices=EXAMPLES)
        if command == 'assign':
            verb.add_argument('--role', required=True, metavar='ROLE=VENDOR:TIER[:EFFORT][,…]')
            verb.add_argument('--fallback', choices=FALLBACKS, default='ask')
        if command == 'show':
            verb.add_argument('--role', choices=ROLES)
    return parser.parse_args(argv)


@contextmanager
def write_lock(kit, root):
    # The outer transactions retain their locks after releasing the core lock.
    # Match the instruction -> capture -> core order of a combined update.
    with kit.lock(root, name='instruction-lock'), kit.lock(root, name='capture-update-lock'), kit.lock(root):
        yield


def main(argv, kit):
    args = parse(argv)
    try:
        root = kit.safe_root(args.root)
        path = root / kit.STATE / FILENAME
        if args.command == 'show':
            try:
                raw, data = read_state(kit, path)
                unavailable = f'missing {FILENAME}' if raw is None else None
            except (ValueError, OSError) as exc:
                data, unavailable = {}, str(exc)
            roles = (args.role,) if args.role else ROLES
            print(json.dumps({'roles': {role: show_role(role, data, unavailable) for role in roles}}, indent=2))
            return 0

        with write_lock(kit, root) if args.apply else nullcontext():
            previous, data = read_state(kit, path)
            if args.command == 'assign':
                assign(args.role, args.fallback, data)
            else:
                change_profile(args, data['vendors'])
            validate_state(data)
            encoded = encode_routing(data)
            if len(encoded) > kit.MAX:
                raise ValueError('routing file would exceed the state size limit')
            if args.apply:
                if previous is not None:
                    kit.atomic(path.with_suffix('.json.bak'), previous, mode=0o600)
                kit.atomic(path, encoded, mode=0o600)
        print(json.dumps({'status': 'APPLIED' if args.apply else 'PLANNED', **data}, indent=2))
        return 0
    except BlockingIOError:
        print(json.dumps({'status': 'BLOCKED', 'reason': 'kit state is busy, retry'}))
    except (ValueError, OSError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
    return 1
