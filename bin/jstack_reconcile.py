#!/usr/bin/env python3
"""One bounded local pass. The only effect adapter is an inert simulation."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from jstack_store import locked

HOME = Path(__file__).resolve().parents[1]
RECORD = 'execution.json'
CONTROL = 'continuation-control.json'
TARGET = 'continuation-target.json'
GRANT = 'continuation.json'
WINDOW = 300
TIMEOUT = 600
SCHEMA = json.loads((HOME / 'core/execution.schema.json').read_text())


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check(value, spec, path='record'):
    """Validate the subset used by the bundled schema without dependencies."""
    if '$ref' in spec:
        return check(value, SCHEMA['$defs'][spec['$ref'].split('/')[-1]], path)
    types = {'object': dict, 'array': list, 'integer': int, 'string': str, 'boolean': bool}
    require(type(value) is types[spec['type']], path + ' type')
    if 'enum' in spec:
        require(value in spec['enum'], path + ' enum')
    if isinstance(value, dict):
        fields = spec.get('properties', {})
        require(set(spec.get('required', [])) <= value.keys(), path + ' missing fields')
        for k, v in value.items():
            rule = fields.get(k, spec.get('additionalProperties'))
            require(bool(k and rule), path + ' unknown field')
            check(v, rule, path + '.' + k)
    elif isinstance(value, list):
        for item in value:
            check(item, spec['items'], path + '[]')
    elif type(value) is int:
        require(value >= spec.get('minimum', 0), path + ' minimum')
    elif isinstance(value, str):
        require(len(value) >= spec.get('minLength', 0), path + ' length')


def validate_grant(g):
    check(g, SCHEMA['$defs']['grant'], 'grant')
    require(g['start'] < g['expires'], 'invalid window')
    require(g['reviewer'] not in (g['author'], g['alternate']), 'independent review required')
    pending = {key: set(p['needs']) for key, p in g['packages'].items()}
    require(bool(pending), 'no packages')
    while pending:
        ready = {k for k, deps in pending.items() if not deps}
        require(ready, 'cycle or unknown prerequisite')
        pending = {k: v - ready for k, v in pending.items() if k not in ready}


def checksum(s):
    return digest({k: v for k, v in s.items() if k != 'checksum'})


def validate(s):
    check(s, SCHEMA)
    validate_grant(s['grant'])
    require(s['checksum'] == checksum(s), 'record checksum mismatch')
    require(s['tasks'].keys() == s['grant']['packages'].keys(), 'package mismatch')
    require(len(s['history']) == s['sequence'], 'missing history')
    require(sum(t['phase'] in ('claimed', 'running') for t in s['tasks'].values()) <= 1,
            'multiple writers')
    for key, count in s['spent'].items():
        require(count <= s['grant']['limits'][key], 'overspent ' + key)
    for k, t in s['tasks'].items():
        require(t['attempt'] <= s['grant']['packages'][k]['corrections'], 'correction cap')
        if t['phase'] != 'planned':
            require(t['key'] == effect_key(s, k) and bool(t['run']), 'claim mismatch')


def initial(g):
    validate_grant(g)
    tasks = {k: dict(phase='planned', attempt=0, key='', run='', token=0,
                     owner=g['author'], deadline=0, findings=[], since=0,
                     evidence=[], disposition='waiting', reasons=['initial'])
             for k in g['packages']}
    s = dict(version=1, sequence=0, epoch=1, grant=g, tasks=tasks,
             history=[], spent=dict.fromkeys(g['limits'], 0),
             stopped=False, last=0, wake=0, progress=0, due=0, complete=False)
    s['checksum'] = checksum(s)
    return s


def effect_key(s, k):
    g = s['grant']
    return digest([g['project'], g['goal'], k, 'simulate', s['tasks'][k]['attempt']])


def control_reasons(s, c, now):
    g = s['grant']
    if c['mode'] == 'STOP' or s['stopped']:
        return ['STOP']
    if c['mode'] != 'RUN' or c['goal'] != g['goal']:
        return ['paused or goal mismatch']
    if c['pins'] != g['pins'] or not c['gates']:
        return ['stale inputs or gates']
    if now < g['start'] or now >= g['expires']:
        return ['outside window']
    if now < s['last'] or now >= c['freshUntil']:
        return ['clock or control stale']
    return []


def classify(s, c, now):
    global_reasons = control_reasons(s, c, now)
    busy = any(t['phase'] in ('running', 'claimed') for t in s['tasks'].values())
    g = s['grant']
    ready = []
    for k, t in s['tasks'].items():
        package = g['packages'][k]
        phase = t['phase']
        reasons = global_reasons.copy()
        if k in c['holds']:
            reasons.append('scoped hold')
        if reasons:
            disposition = 'stopped' if 'STOP' in reasons else 'held'
        elif phase == 'satisfied':
            disposition = 'satisfied'
        elif phase == 'closed':
            disposition = 'closed'
            reasons.append('diagnosis or decision required')
        elif phase in ('claimed', 'running'):
            suspect = phase == 'claimed' or now >= t['deadline']
            disposition = 'reconcile_only' if suspect else 'observe'
            reasons.append('verify ownership and receipt' if suspect else 'await submission')
        elif phase in ('submitted', 'checked'):
            disposition = 'waiting'
            reasons.append('checks' if phase == 'submitted' else 'independent review')
        else:
            if any(s['tasks'][dep]['phase'] != 'satisfied' for dep in package['needs']):
                reasons.append('dependency')
            if not c['capacity'] or now < c['retryAt']:
                reasons.append('provider or quota')
            if not c['host']:
                reasons.append('host')
            if not c['covered']:
                reasons.append('cost unknown')
            for limit in ('starts', 'observations', 'reviews'):
                if s['spent'][limit] >= g['limits'][limit]:
                    reasons.append(limit + ' exhausted')
            if s['spent']['passes'] >= g['limits']['passes']:
                reasons.append('passes exhausted')
            if busy:
                reasons.append('writer occupied')
            disposition = 'waiting' if reasons else 'eligible'
            if not reasons:
                if t['disposition'] != 'eligible':
                    t['since'] = now
                ready.append((package['priority'], t['since'], k))
        t.update(disposition=disposition, reasons=reasons)
    s['complete'] = all(t['disposition'] == 'satisfied' for t in s['tasks'].values())
    deadlines = [now + WINDOW, g['expires'], c['freshUntil']]
    deadlines.extend(t['deadline'] for t in s['tasks'].values()
                     if t['phase'] in ('claimed', 'running') and t['deadline'] > now)
    if c['retryAt'] > now:
        deadlines.append(c['retryAt'])
    s['due'] = (0 if global_reasons or s['complete'] or s['spent']['passes'] >= g['limits']['passes']
                else min(deadlines))
    return min(ready)[2] if ready else None

def charge(s, key):
    require(s['spent'][key] < s['grant']['limits'][key], key + ' exhausted')
    s['spent'][key] += 1


def reserve(s, k, now, transfer=False):
    t, g = s['tasks'][k], s['grant']
    charge(s, 'starts')
    if not transfer:
        # Non-refundable reservations prevent another package consuming review.
        charge(s, 'observations')
        charge(s, 'reviews')
    s['epoch'] += 1
    key = effect_key(s, k)
    claim = digest([key, g['generation'], g['pins'], digest(g)])
    t.update(phase='claimed', key=key, token=s['epoch'],
             run=digest([claim, s['epoch']]), deadline=min(now + TIMEOUT, g['expires']))


def intent(s, k):
    g, t = s['grant'], s['tasks'][k]
    return dict(package=k, key=t['key'], run=t['run'], token=t['token'],
                owner=t['owner'], payload=digest([g['packages'][k], g['pins']]))


def observe(s, c, now, r):
    check(r, SCHEMA['$defs']['receipt'], 'receipt')
    k = r['package']
    g = s['grant']
    t = s['tasks'][k]
    stage = t['phase']
    require(k not in c['holds'] and t['run'] and r['run'] == t['run']
            and r['token'] == t['token'] and r['pins'] == g['pins']
            and r['criterion'] == g['packages'][k]['criterion'], 'stale receipt')
    result = r['result']
    if result == 'transfer':
        # No external worker exists. Revocation and receipt admission share
        # the same exclusive directory lock and monotonically increasing token.
        require(stage == 'running' and now >= t['deadline'] and c['transfer'] == t['run']
                and r['actor'] == g['alternate'] and r['actor'] != t['owner']
                and available(c, now), 'transfer not authorized')
        charge(s, 'recoveries')
        t['owner'] = r['actor']
        t['evidence'].append(r)
        reserve(s, k, now, transfer=True)
        return
    if stage == 'running':
        require(result == 'submitted' and now < t['deadline'] and r['actor'] == t['owner'],
                'invalid handback')
        t['phase'] = 'submitted'
    elif stage == 'submitted':
        require(result in ('pass', 'fail') and r['actor'] == g['verifier'], 'invalid checks')
        t['phase'] = 'checked'
    elif stage == 'checked':
        require(result in ('approve', 'challenge') and r['actor'] == g['reviewer']
                and r['actor'] != t['owner'] and c['reviewer'], 'invalid review')
        t['phase'] = 'satisfied'
    else:
        raise ValueError('unexpected receipt')
    t['evidence'].append(r)
    if result in ('fail', 'challenge'):
        repair = (r['finding'] and r['finding'] not in t['findings']
                  and r['inScope'] and t['attempt'] < g['packages'][k]['corrections']
                  and all(s['spent'][b] < g['limits'][b]
                          for b in ('starts', 'observations', 'reviews')))
        t['findings'].append(r['finding'])
        t['phase'] = 'closed'
        if repair:
            t.update(phase='planned', attempt=t['attempt'] + 1, run='', key='')


def available(c, now):
    return c['capacity'] and c['host'] and c['covered'] and now >= c['retryAt']


def record(s, now, event, action):
    s['last'] = max(now, s['last'])
    s['sequence'] += 1
    s['history'].append(dict(at=now, event=event, action=action, epoch=s['epoch']))
    s['checksum'] = checksum(s)
    validate(s)
    return s


def decide(previous, c, now, event, receipt=None, probe=False):
    """Pure decision. At most one new intent per external invocation."""
    validate(previous)
    check(c, SCHEMA['$defs']['control'], 'control')
    s = copy.deepcopy(previous)
    if c['mode'] == 'STOP':
        if s['stopped']:
            return previous
        s['stopped'] = True
        s['epoch'] += 1
        classify(s, c, now)
        return record(s, now, 'STOP', 'fence')
    if s['stopped'] or any(h['event'] == event for h in s['history']):
        return previous
    require(event and not event.startswith('_'), 'invalid external event')
    require(now >= s['last'], 'clock moved backwards')
    charge(s, 'passes')
    if probe:
        charge(s, 'probes')
        s['wake'] = now
    action = 'observe'
    if receipt and (control_reasons(s, c, now) or receipt.get('package') in c['holds']):
        # Do not consume the delivery ID. Its sender must retain the receipt.
        event, action = '_deferred', 'redeliver ' + digest(event)
    elif receipt:
        observe(s, c, now, receipt)
        s['progress'] = now
        action = receipt['result']
    chosen = classify(s, c, now)
    if chosen:
        reserve(s, chosen, now)
        action += ' reserve ' + chosen
        classify(s, c, now)
    return record(s, now, event, action)


def save(store, before, after):
    if before is not after:
        store.cas(RECORD, before['sequence'], before['epoch'], after)


def run(store, read_control, clock, event, receipt=None, probe=False, fault=None):
    """Caller owns locked(). The fake target only records local JSON receipts."""
    before = store.read(RECORD)
    validate(before)
    c = read_control()
    state = decide(before, c, clock(), event, receipt, probe)
    if state is before:
        if state['stopped'] or not any(t['phase'] == 'claimed' for t in state['tasks'].values()):
            return state
        # A duplicate may be the only delivery after a crash. Reconcile
        # the pending claim without creating a second assignment.
    save(store, before, state)
    if fault:
        fault('reserved')
    for k, task in state['tasks'].items():
        if task['phase'] != 'claimed' or task['disposition'] != 'reconcile_only':
            continue
        live = read_control()
        now = clock()
        if live['mode'] == 'STOP':
            stopped = decide(state, live, now, event)
            save(store, state, stopped)
            return stopped
        if control_reasons(state, live, now) or k in live['holds']:
            return state
        target = store.read(TARGET)
        require(type(target) is dict, 'target unavailable')
        message = intent(state, k)
        prior = target.get(task['key'])
        if prior != message:
            if prior is not None:
                require(prior['payload'] == message['payload']
                        and prior['token'] < task['token']
                        and any(r['result'] == 'transfer' and r['run'] == prior['run']
                                for r in task['evidence']), 'conflicting effect')
            retrying = before['tasks'][k]['phase'] == 'claimed'
            exhausted = any(state['spent'][b] >= state['grant']['limits'][b]
                            for b in ('starts', 'recoveries'))
            if now >= task['deadline'] or (retrying and exhausted):
                closed = copy.deepcopy(state)
                closed['tasks'][k]['phase'] = 'closed'
                classify(closed, live, now)
                record(closed, now, '_closed', 'attempt expired or recovery exhausted')
                save(store, state, closed)
                return closed
            if not available(live, now):
                return state
            if retrying:
                # The local target definitively reports absence. Budget the retry.
                retry = copy.deepcopy(state)
                charge(retry, 'recoveries')
                charge(retry, 'starts')
                record(retry, now, '_retry', task['run'])
                save(store, state, retry)
                state = retry
            live, now = read_control(), clock()
            if live['mode'] == 'STOP':
                stopped = decide(state, live, now, event)
                save(store, state, stopped)
                return stopped
            if (control_reasons(state, live, now) or k in live['holds']
                    or now >= task['deadline'] or not available(live, now)):
                return state
            target[task['key']] = message
            store.write(TARGET, target)
        if fault:
            fault('applied')
        require(store.read(TARGET)[task['key']] == message, 'missing acknowledgment')
        ack = copy.deepcopy(state)
        ack['tasks'][k]['phase'] = 'running'
        ack['progress'] = now
        classify(ack, live, now)
        record(ack, now, '_ack', task['run'])
        save(store, state, ack)
        return ack
    return state

def snapshot(root, store):
    def output(*cmd):
        return subprocess.check_output(cmd, cwd=root, text=True, timeout=30).strip()

    gates = store.read('STATE.json')
    paths = ['AGENTS.md', 'CLAUDE.md', '.jstack/07_memory/DECISIONS.md']
    paths += [p.relative_to(root).as_posix() for p in (root / '.jstack').rglob('*.md')]
    policy = {p: hashlib.sha256((root / p).read_bytes()).hexdigest()
              for p in paths if (root / p).is_file()}
    framework = {p: hashlib.sha256((HOME / p).read_bytes()).hexdigest()
                 for p in ['SKILL.md', 'AGENTS.md', 'docs/COLLABORATION.md', 'docs/GATES.md',
                           'core/gates.json', 'core/execution.schema.json',
                           'bin/jstack_reconcile.py', 'bin/jstack_store.py']}
    pins = dict(head=output('git', 'rev-parse', '--verify', 'HEAD'),
                fingerprint=output(sys.executable, '-B', str(HOME / 'bin/jstack_evidence.py'),
                                   'fingerprint'),
                state=digest(gates), policy=digest(policy), framework=digest(framework))
    prereqs = ('vision', 'experience', 'system', 'premortem', 'plan')
    passed = (gates.get('human_approval_required') is False
              and all(gates['gates'].get(k) == 'PASS' for k in prereqs)
              and not gates.get('open_decisions')
              and gates.get('phase') in ('PLAN_LOCKED', 'BUILDING', 'VERIFYING')
              and all(v == 'PASS' or (k == 'release' and v == 'PENDING')
                      for k, v in gates['gates'].items()))
    return pins, passed


ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError)


def current(root, store, g):
    try:
        c = store.read(CONTROL)
        check(c, SCHEMA['$defs']['control'])
        require(digest(store.read(GRANT)) == digest(g) and set(c['holds']) <= g['packages'].keys(),
                'authority changed')
        pins, passed = snapshot(root, store)
        c['gates'] = c['gates'] and passed and pins == c['pins']
        return c
    except ERRORS:
        # A committed pass latches STOP even if the input cannot be parsed.
        return dict(goal=g['goal'], pins=g['pins'], mode='STOP', holds=[], gates=False,
                    capacity=False, host=False, covered=False, retryAt=0, freshUntil=0,
                    reviewer=False, transfer='')


def summary(state, c, now):
    validate(state)
    s = copy.deepcopy(state)
    choice = classify(s, c, now)
    remaining = {k: v - s['spent'][k] for k, v in s['grant']['limits'].items()}

    return dict(adapter='local-fake', supervision='manual resume only',
                gate='simulation only', lastAction=s['history'][-1]['action'] if s['history'] else None,
                eligibleCount=sum(t['disposition'] == 'eligible' for t in s['tasks'].values()),
                oldestWait=max((now - t['since'] for t in s['tasks'].values()
                                if t['disposition'] == 'eligible'), default=0),
                goal=s['grant']['goal'], sequence=s['sequence'],
                epoch=s['epoch'], simulatedComplete=s['complete'], next=choice,
                lastProbe=s['wake'], lastProgress=s['progress'], checkDue=state['due'],
                suggestedCheck=s['due'],
                overdue=max(0, now - state['due']) if state['due'] else 0,
                remaining=remaining, tasks={k: {field: t[field] for field in
                    ('phase', 'disposition', 'reasons', 'owner', 'run', 'token', 'deadline')}
                    for k, t in s['tasks'].items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--pins', action='store_true')
    modes.add_argument('--adopt-local-fake', action='store_true')
    modes.add_argument('--commit', metavar='EVENT_ID')
    parser.add_argument('--probe', action='store_true')
    parser.add_argument('--receipt', metavar='JSON')
    args = parser.parse_args()
    require(args.commit or not (args.probe or args.receipt), 'receipt/probe requires --commit')
    root = Path.cwd().resolve()
    directory = root / '.jstack'
    with locked(directory) as store:
        def clock():
            return int(time.time())

        if args.pins:
            print(json.dumps(snapshot(root, store)[0], sort_keys=True))
            return
        if args.adopt_local_fake:
            require(not any((directory / f).exists() for f in (RECORD, TARGET)),
                    'refusing to overwrite an existing run')
            state = initial(store.read(GRANT))
            c = current(root, store, state['grant'])
            require(not control_reasons(state, c, clock()), 'invalid control, gates or pins')
            store.write(TARGET, {})
            store.write(RECORD, state)
        state = store.read(RECORD)
        validate(state)

        def live():
            return current(root, store, state['grant'])

        if args.commit:
            receipt = json.loads(args.receipt) if args.receipt else None
            if args.receipt:
                check(receipt, SCHEMA['$defs']['receipt'])
            state = run(store, live, clock, args.commit, receipt, args.probe)
        print(json.dumps(summary(state, live(), clock()), sort_keys=True, indent=2))


if __name__ == '__main__':
    try:
        main()
    except ERRORS as error:
        raise SystemExit('Continuation unavailable: ' + str(error))
