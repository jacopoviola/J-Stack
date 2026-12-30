import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin'
sys.path.insert(0, str(BIN))
import jstack_reconcile as j


class Lab:
    """Disposable single-host control and effect target. Time is UTC epoch seconds."""

    def __init__(self, path, start=1_000_000, packages=None, **limits):
        self.path = path
        self.now = start
        pins = dict.fromkeys(('head', 'state', 'policy', 'fingerprint', 'framework'), 'a' * 64)
        self.g = dict(project='lab', goal='simulate', generation=1, decision='test-only',
                      adapter='local-fake', maxCost=0, start=start, expires=start + 54000,
                      author='worker', alternate='other', reviewer='independent',
                      verifier='check', pins=pins,
                      packages=packages or {'a': package()},
                      limits=dict(passes=300, probes=200, starts=40, observations=40,
                                  reviews=40, recoveries=10))
        self.g['limits'].update(limits)
        self.c = dict(mode='RUN', goal='simulate', holds=[], gates=True,
                      pins=pins.copy(), freshUntil=start + 54001, capacity=True,
                      retryAt=0, covered=True, host=True, reviewer=True, transfer='')
        with j.locked(path) as store:
            store.write(j.RECORD, j.initial(self.g))
            store.write(j.TARGET, {})

    def read(self, file=j.RECORD):
        with j.locked(self.path) as store:
            return store.read(file)

    def send(self, result=None, k='a', event=None, probe=False, fault=None, **override):
        s = self.read()
        receipt = None
        if result:
            t = s['tasks'][k]
            actors = {'submitted': t['owner'], 'transfer': 'other', 'pass': 'check', 'fail': 'check'}
            receipt = dict(package=k, run=t['run'], token=t['token'], pins=self.g['pins'],
                           actor=actors.get(result, 'independent'), result=result,
                           proof='lab-proof', finding='fault', inScope=True,
                           criterion=self.g['packages'][k]['criterion'])
            receipt.update(override)
        with j.locked(self.path) as store:
            return j.run(store, lambda: self.c, lambda: self.now,
                         event or str(s['sequence']), receipt, probe, fault)

    def finish(self, k='a', verdict='approve'):
        self.send('submitted', k)
        self.send('pass', k)
        return self.send(verdict, k)


def package(*needs, corrections=0, priority=1):
    return dict(criterion='simulation', corrections=corrections,
                needs=list(needs), priority=priority)


def crash(at):
    def fault(point):
        if point == at:
            raise RuntimeError(point)
    return fault


class Reconcile(unittest.TestCase):
    def lab(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Lab(Path(tmp.name), **kw)

    def test_pure_decision_and_review(self):
        lab = self.lab()
        old = lab.read()
        self.assertEqual(j.decide(old, lab.c, lab.now, 'one'),
                         j.decide(old, lab.c, lab.now, 'one'))
        self.assertEqual(old, lab.read())
        lab.send()
        lab.send('submitted')
        with self.assertRaises(ValueError):
            lab.send('approve')
        lab.send('pass')
        for bad in [dict(actor='worker'), dict(criterion='other'), dict(token=77)]:
            with self.assertRaises(ValueError):
                lab.send('approve', **bad)
        lab.c.update(reviewer=False)
        with self.assertRaises(ValueError):
            lab.send('approve')
        lab.c.update(reviewer=True)
        self.assertTrue(lab.send('approve')['complete'])
        self.assertEqual(len(lab.read(j.TARGET)), 1)

    def test_control_and_independent_paths(self):
        lab = self.lab(packages={'a': package(), 'b': package('a'), 'c': package(priority=5)})
        lab.c['holds'] = ['a']
        s = lab.send()
        self.assertEqual(s['tasks']['a']['disposition'], 'held')
        self.assertIn('dependency', s['tasks']['b']['reasons'])
        self.assertEqual(s['tasks']['c']['phase'], 'running')
        lab.c['holds'] = []
        lab.finish('c')
        self.assertEqual(lab.finish()['tasks']['b']['phase'], 'running')
        self.assertTrue(lab.finish('b')['complete'])

    def test_lost_ack_and_duplicate(self):
        lab = self.lab()
        with self.assertRaises(RuntimeError):
            lab.send(event='same', fault=crash('applied'))
        self.assertEqual(lab.read()['tasks']['a']['phase'], 'claimed')
        target = lab.read(j.TARGET)
        s = lab.send(event='same')
        self.assertEqual(lab.send(event='same'), s)
        self.assertEqual(s['spent']['starts'], 1)
        self.assertEqual(target, lab.read(j.TARGET))
        self.assertEqual(s['tasks']['a']['phase'], 'running')

    def test_pause_redelivery(self):
        lab = self.lab()
        lab.send()
        lab.c.update(mode='PAUSE')
        lab.send('submitted', event='receipt')
        lab.c.update(mode='RUN')
        s = lab.send('submitted', event='receipt')
        self.assertEqual(s['tasks']['a']['phase'], 'submitted')

    def test_claim_deadline(self):
        lab = self.lab(packages={'a': package(), 'b': package()})
        with self.assertRaises(RuntimeError):
            lab.send(fault=crash('reserved'))
        lab.now += 610
        self.assertEqual(lab.send()['tasks']['a']['phase'], 'closed')
        self.assertEqual(lab.send()['tasks']['b']['phase'], 'running')

    def test_missing_target_never_guesses(self):
        lab = self.lab()
        with self.assertRaises(RuntimeError):
            lab.send(fault=crash('applied'))
        (lab.path / j.TARGET).unlink()
        with self.assertRaises(FileNotFoundError):
            lab.send()
        self.assertEqual(lab.read()['spent']['starts'], 1)

    def test_proven_absence_and_retry_cap(self):
        for cap in [0, 1]:
            lab = self.lab(recoveries=cap)
            with self.assertRaises(RuntimeError):
                lab.send(fault=crash('reserved'))
            if cap:
                self.assertEqual(lab.send()['spent']['starts'], 2)
                self.assertEqual(len(lab.read(j.TARGET)), 1)
            else:
                self.assertEqual(lab.send()['tasks']['a']['phase'], 'closed')
                self.assertFalse(lab.read(j.TARGET))

    def test_fenced_transfer(self):
        lab = self.lab()
        start = lab.send()['tasks']['a']
        lab.now += 601
        self.assertEqual(lab.send()['tasks']['a']['disposition'], 'reconcile_only')
        with self.assertRaises(ValueError):
            lab.send('transfer')
        lab.c['transfer'] = start['run']
        new = lab.send('transfer')
        self.assertGreater(new['epoch'], start['token'])
        self.assertEqual(new['spent']['recoveries'], 1)
        self.assertEqual(new['spent']['starts'], 2)
        with self.assertRaises(ValueError):
            lab.send('submitted', token=start['token'], run=start['run'])
        self.assertTrue(lab.finish()['complete'])
        self.assertEqual(len(lab.read(j.TARGET)), 1)

    def test_stop_at_boundary_and_stale_reopen(self):
        lab = self.lab()
        s = lab.send(fault=lambda _: lab.c.update(mode='STOP'))
        self.assertTrue(s['stopped'])
        lab.c.update(mode='RUN')
        self.assertEqual(lab.send(probe=True), s)
        self.assertFalse(lab.read(j.TARGET))

    def test_hold_quota_pins_and_expiry(self):
        for changed in [dict(mode='PAUSE'), dict(goal='other'), dict(gates=False),
                        dict(covered=False), dict(capacity=False), dict(host=False),
                        dict(retryAt=1000100), dict(freshUntil=1)]:
            lab = self.lab()
            lab.c.update(changed)
            self.assertEqual(lab.send()['spent']['starts'], 0)
        lab = self.lab()
        lab.c['pins']['policy'] = 'moved'
        self.assertFalse(lab.send()['spent']['starts'])
        lab.c['pins'] = lab.g['pins']
        lab.send()
        lab.now = lab.g['expires']
        self.assertFalse(lab.send('submitted')['complete'])
        self.assertEqual(lab.read()['tasks']['a']['phase'], 'running')

    def test_repeated_finding_or_no_correction(self):
        for rounds in (0, 2):
            lab = self.lab(packages={'a': package(corrections=rounds)})
            lab.send()
            s = lab.finish(verdict='challenge')
            if rounds:
                self.assertEqual(s['spent']['starts'], 2)
                s = lab.finish(verdict='challenge')
            self.assertEqual(s['tasks']['a']['phase'], 'closed')
            self.assertFalse(s['complete'])

    def test_budget_and_schema(self):
        lab = self.lab(probes=0, reviews=0)
        self.assertFalse(lab.send()['spent']['starts'])
        with self.assertRaises(ValueError):
            lab.send(probe=True)
        s = lab.read()
        s['spent']['reviews'] = 1
        with self.assertRaises(ValueError):
            j.validate(s)
        for invalid in [dict(maxCost=1), dict(adapter='remote'),
                        dict(packages={'a': package('a')})]:
            with self.assertRaises(ValueError):
                j.initial({**lab.g, **invalid})

    def test_cli_noop_adoption_drift_and_missing_control(self):
        lab = self.lab()
        root = lab.path
        d = root / '.jstack'
        d.mkdir()
        (root / 'input').write_text('v1')
        for args in [('init', '-q'), ('add', 'input'),
                     ('-c', 'user.name=Lab', '-c', 'user.email=lab@example.invalid',
                      'commit', '-qm', 'fixture')]:
            subprocess.run(['git', *args], cwd=root, check=True)
        state = dict(gates=dict.fromkeys(('vision', 'experience', 'system',
                                          'premortem', 'plan'), 'PASS'),
                     human_approval_required=False, phase='PLAN_LOCKED')
        (d / 'STATE.json').write_text(json.dumps(state))

        def cli(*args, ok=True):
            proc = subprocess.run([sys.executable, '-B', str(BIN / 'jstack_reconcile.py'),
                                   *args], cwd=root, text=True, capture_output=True)
            self.assertEqual(proc.returncode == 0, ok, proc.stderr)
            if ok:
                return json.loads(proc.stdout)

        cli(ok=False)
        self.assertFalse((d / j.RECORD).exists())
        lab.c['pins'] = lab.g['pins'] = cli('--pins')
        lab.g.update(start=1, expires=4102444800)
        lab.c.update(freshUntil=4102444800)
        (d / j.CONTROL).write_text(json.dumps(lab.c))
        (d / j.GRANT).write_text(json.dumps(lab.g))
        cli('--adopt-local-fake')
        cli('--adopt-local-fake', ok=False)
        previous = (d / j.RECORD).read_bytes()
        status = subprocess.check_output([sys.executable, '-B', str(BIN / 'jstack_status.py')],
                                         cwd=root, text=True)
        self.assertIn('simulation only', status)
        self.assertIn('manual resume only', status)
        self.assertEqual(cli()['next'], 'a')
        self.assertEqual((d / j.RECORD).read_bytes(), previous)
        (root / 'input').write_text('v2')
        self.assertIsNone(cli('--commit', 'first')['next'])
        (root / 'input').write_text('v1')
        self.assertEqual(cli('--commit', 'second')['tasks']['a']['phase'], 'running')
        (d / j.CONTROL).unlink()
        s = cli('--commit', 'third')
        self.assertEqual(s['tasks']['a']['disposition'], 'stopped')
        (d / j.CONTROL).write_text(json.dumps(lab.c))
        self.assertEqual(cli()['tasks']['a']['disposition'], 'stopped')
        self.assertEqual(json.loads((d / 'STATE.json').read_text()), state)

    def test_expired_control_stops_before_apply(self):
        lab = self.lab()
        lab.send(fault=lambda _: lab.c.update(freshUntil=lab.now))
        self.assertFalse(lab.read(j.TARGET))
        self.assertEqual(lab.read()['tasks']['a']['phase'], 'claimed')

    def test_no_paid_or_implicit_correction(self):
        lab = self.lab(packages={'a': package(corrections=1)})
        lab.send()
        lab.send('submitted')
        s = lab.send('fail', inScope=False)
        self.assertEqual(s['tasks']['a']['phase'], 'closed')
        self.assertEqual(s['spent']['starts'], 1)
        self.assertFalse(s['complete'])

    def test_scope_and_late_clock(self):
        lab = self.lab(passes=2)
        lab.c['holds'] = ['a']
        lab.send()
        lab.now -= 1
        with self.assertRaises(ValueError):
            lab.send()
        lab.now += 2
        lab.send()
        with self.assertRaises(ValueError):
            lab.send()
        lab.c.update(mode='STOP')
        self.assertTrue(lab.send()['stopped'])
