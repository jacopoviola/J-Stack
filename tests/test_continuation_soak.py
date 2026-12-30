"""Run with unittest discovery. Set JSTACK_REAL_SOAK=1 for the 15-hour lab."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from test_reconcile import Lab, j, package


class ContinuationSoak(unittest.TestCase):
    def exercise(self, wall):
        start = int(time.time()) if wall else 1_000_000
        origin = time.monotonic()
        trace = []

        def project(names):
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            lab = Lab(Path(directory.name), start,
                      {k: package(corrections=2) for k in names})
            lab.c['holds'] = list(names)
            return lab

        a = project('abcd')
        b = project('xyzw')
        # The observer owns fault injection. Kill a real child between writes.
        def interrupt(lab, stage):
            pid = os.fork()
            if pid == 0:
                try:
                    lab.send(fault=lambda point: os._exit(17) if point == stage else None)
                finally:
                    os._exit(19)
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 17)
            self.assertEqual(lab.read()['tasks']['b']['phase'], 'claimed')

        def elapsed():
            return int(time.monotonic() - origin) if wall else offset

        # No daemon, scheduler installation, remote account or external event.
        # Each iteration opens fresh state and the observer audits both stores.
        for minute in range(0, 901, 5):
            offset = 60 * minute
            if wall:
                time.sleep(max(0, origin + offset - time.monotonic()))
            self.assertLessEqual(elapsed() - offset, 60)
            for lab in (a, b):
                lab.now = start + elapsed()
            if minute == 0:
                a.c['holds'].remove('a')
                first = a.send(event='event:1')
                self.assertEqual(first, a.send(event='event:1'))
                self.assertEqual(first['spent']['starts'], 1)
                a.finish()
                self.assertLessEqual(elapsed(), 60)
            if minute == 5:
                # A completion event is lost. The observer delivers only the timer.
                b.c['holds'].remove('x')
            if minute == 180:
                a.c['holds'].remove('b')
                interrupt(a, 'reserved')
            if minute == 200:
                # Crash after the target accepts an effect, then lose readback.
                # Use a fresh project so the previous receipt cannot mask a retry.
                orphan = project('b')
                orphan.now = a.now
                orphan.c['holds'] = []
                interrupt(orphan, 'applied')
                count = len(orphan.read(j.TARGET))
                with j.locked(orphan.path) as store:
                    store.write(j.TARGET, None)
                with self.assertRaises(ValueError):
                    orphan.send(probe=True)
                self.assertEqual(count, 1)
                self.assertEqual(orphan.read()['spent']['starts'], 1)
                self.assertEqual(orphan.read()['tasks']['b']['phase'], 'claimed')
            if minute == 360:
                b.c.update(capacity=False, host=False, retryAt=b.now + 600)
                b.c['holds'].remove('y')
            if minute == 390:
                b.c.update(capacity=True)
            if minute == 410:
                b.c.update(host=True)
            if minute == 540:
                a.c['holds'].remove('c')
            if minute == 560:
                stale = a.read()['tasks']['c']
                a.c['transfer'] = stale['run']
                a.send('transfer', 'c')
                with self.assertRaises(ValueError):
                    a.send('submitted', 'c', run=stale['run'], token=stale['token'])
                a.finish('c')
            if minute == 600:
                a.c['holds'].remove('d')
                a.c['pins']['policy'] = 'changed'
            if minute == 615:
                a.c['pins'] = a.g['pins'].copy()
            if minute == 720:
                b.c['holds'].remove('z')
            if minute == 750:
                b.c['holds'].remove('w')
            if minute == 810:
                a.c['mode'] = 'STOP'
            if minute == 815:
                a.c['mode'] = 'RUN'
                self.assertTrue(a.send(event='stale-resume')['stopped'])

            if 750 <= minute < 765:
                trace.append(dict(minute=minute, fault='both wake paths lost'))
                if minute == 755:
                    self.assertGreater(b.read()['due'], 0)
                    self.assertLess(b.read()['due'], b.now)
                    self.assertEqual(b.read()['tasks']['w']['phase'], 'planned')
                continue
            for name, lab in [('A', a), ('B', b)]:
                state = lab.send(probe=True, event='timer:' + str(minute))
                if not state['stopped']:
                    self.assertEqual(state['wake'], lab.now)
                if minute == 765:
                    self.assertLessEqual(elapsed() - 765 * 60, 360)
                j.validate(state)
                target = lab.read(j.TARGET)
                self.assertEqual(len(target), len({v['key'] for v in target.values()}))
                self.assertLessEqual(state['spent']['starts'], 40)
                self.assertLessEqual(state['spent']['probes'], 200)
                trace.append(dict(project=name, minute=minute, ack=state['wake'],
                                  epoch=state['epoch'], seq=state['sequence'],
                                  effects=len(target), spent=state['spent']))

            if minute == 765:
                self.assertEqual(b.read()['tasks']['w']['phase'], 'running')
                b.finish('w')
            if minute in (5, 720):
                key = 'x' if minute == 5 else 'z'
                self.assertEqual(b.read()['tasks'][key]['phase'], 'running')
                self.assertLessEqual(elapsed() - offset, 360)
                b.finish(key)
            if minute == 180:
                self.assertEqual(a.read()['spent']['recoveries'], 1)
                self.assertEqual(a.finish('b')['tasks']['b']['phase'], 'satisfied')
            if 360 <= minute < 410:
                self.assertEqual(b.read()['tasks']['y']['phase'], 'planned')
            if minute == 410:
                b.finish('y')
            if minute == 550:
                self.assertEqual(a.read()['tasks']['c']['disposition'], 'reconcile_only')
            if 600 <= minute < 615:
                self.assertEqual(a.read()['tasks']['d']['disposition'], 'held')
            if minute == 615:
                a.finish('d', 'challenge')
                self.assertEqual(a.finish('d', 'challenge')['tasks']['d']['phase'], 'closed')

        self.assertTrue(a.read()['stopped'])
        self.assertEqual(b.read()['tasks']['z']['disposition'], 'held')
        self.assertEqual((len(a.read(j.TARGET)), len(b.read(j.TARGET))), (5, 4))
        self.assertEqual(len(trace), 359)
        if wall:
            self.assertGreaterEqual(elapsed(), 54000)
            print(json.dumps(dict(trace=trace, projects=[a.read(), b.read(), orphan.read()])))

    def test_virtual_15_hours(self):
        self.exercise(False)

    @unittest.skipUnless(os.getenv('JSTACK_REAL_SOAK') == '1', 'explicit 15-hour lab only')
    def test_wall_clock_15_hours(self):
        self.exercise(True)
