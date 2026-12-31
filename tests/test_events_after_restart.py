"""Clients number the events they have seen. After a restart of the server the
numbers began again at 0, and a client that asked for what follows 43141 never
heard of anything again: Home Assistant missed every door for 12 hours
(2026-12-30)."""
import json
import unittest

import mock

from nx584 import api
from nx584 import client
from nx584 import controller
from nx584 import event_queue
from nx584 import model


class FakeController(controller.NXController):
    def __init__(self, start):
        self.event_queue = event_queue.EventQueue(5, start=start)
        self.zones = {}
        self.extensions = []

    def zone(self, number, state):
        zone = self.zones.setdefault(number, model.Zone(number))
        zone.state = state
        self.event_queue.push(self._zone_event(zone))


class TestEventsAfterRestart(unittest.TestCase):
    def setUp(self):
        self.http = api.app.test_client()

    def ask(self, ctrl, index):
        with mock.patch.object(api, 'CONTROLLER', ctrl):
            r = self.http.get('/events?index=%i&timeout=0' % index)
        return json.loads(r.data.decode())

    def test_client_from_before_the_restart(self):
        ctrl = FakeController(1000000)
        ctrl.zones[7] = model.Zone(7)          # not reported yet
        ctrl.zone(1, False)
        ctrl.zone(15, True)
        r = self.ask(ctrl, 43141)
        self.assertEqual([(1, False), (15, True)],
                         [(e['zone'], e['zone_state']) for e in r['events']])
        self.assertEqual(ctrl.event_queue.current, r['index'])
        ctrl.zone(15, False)                   # and now it hears the news
        r = self.ask(ctrl, r['index'])
        self.assertEqual([(15, False)],
                         [(e['zone'], e['zone_state']) for e in r['events']])
        r = self.ask(ctrl, r['index'])         # nothing new: keeps its place
        self.assertEqual((None, ctrl.event_queue.current),
                         (r['events'], r['index']))

    def test_client_ahead_of_us(self):
        ctrl = FakeController(1000)
        ctrl.zone(1, True)
        self.assertEqual(1001, self.ask(ctrl, 43141)['index'])

    def test_before_the_first_event(self):
        ctrl = FakeController(1000)
        r = self.ask(ctrl, 43141)
        self.assertEqual(([], 1000), (r['events'], r['index']))
        ctrl.zone(1, True)
        self.assertEqual(1, len(self.ask(ctrl, r['index'])['events']))

    def test_client_that_missed_too_much(self):
        ctrl = FakeController(1000)
        for i in range(9):
            ctrl.zone(i % 3 + 1, bool(i % 2))
        self.assertFalse(ctrl.event_queue.follows(1002))
        self.assertEqual(3, len(self.ask(ctrl, 1002)['events']))
        self.assertTrue(ctrl.event_queue.follows(1004))
        self.assertEqual(5, len(self.ask(ctrl, 1004)['events']))

    def test_numbers_go_on_from_the_clock(self):
        with mock.patch.object(controller.time, 'time', return_value=5e8):
            q = event_queue.EventQueue(100, start=int(controller.time.time()))
        self.assertFalse(q.follows(43141))
