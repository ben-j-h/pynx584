"""A panel at the other end of a TCP connection that stops answering without closing it."""
import socket
import tempfile
import threading
import time
import unittest

import mock

from nx584 import controller

ZONE_STATUS_REQ, SYSTEM_STATUS_REQ = 0x24, 0x28


class FakePanel(threading.Thread):
    """Speaks just enough of either protocol: zone and system status."""

    def __init__(self, protocol):
        super().__init__(daemon=True)
        self.protocol = protocol
        self.server = socket.create_server(('127.0.0.1', 0))
        self.port = self.server.getsockname()[1]
        self.silent = False
        self.connections = 0
        self.open_zones = set()
        self.requests = []
        self.start()

    def run(self):
        while True:
            conn, _ = self.server.accept()
            self.connections += 1
            # Being reachable again is what a finished switch restart means
            self.silent = False
            threading.Thread(target=self.serve, args=(conn,),
                             daemon=True).start()

    def serve(self, conn):
        proto = self.protocol(conn)
        conn.settimeout(0.1)
        mine = self.connections
        while True:
            try:
                frame = proto.read_frame()
            except controller.ReadTimeout:
                continue
            except (controller.ConnectionLost, OSError):
                return
            if self.silent or mine != self.connections or not frame:
                continue
            self.requests.append(frame[1])
            if frame[1] == ZONE_STATUS_REQ:
                zone = frame[2]
                proto.write_frame([0x04, zone, 1, 0, 0, 0,
                                   1 if zone + 1 in self.open_zones else 0, 0])
            elif frame[1] == SYSTEM_STATUS_REQ:
                proto.write_frame([0x08] + [0] * 11)


class TestDeadConnection(unittest.TestCase):
    protocol = controller.NXASCII

    def setUp(self):
        self.panel = FakePanel(self.protocol)
        self.config = tempfile.NamedTemporaryFile('w', suffix='.ini')
        self.config.write('[config]\nmax_zone = 3\n'
                          'idle_time_heartbeat_seconds = 1\n'
                          'heartbeat_timeout_seconds = 1\n'
                          'use_binary_protocol = %s\n' % (
                              self.protocol is controller.NXBinary) +
                          '[zones]\n1 = Front\n2 = Kitchen\n3 = Garage\n')
        self.config.flush()
        real_sleep = time.sleep
        # Only the pause before a reconnect is long
        patcher = mock.patch.object(controller.time, 'sleep',
                                    lambda s: real_sleep(min(s, 0.05)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sleep = real_sleep
        self.ctrl = controller.NXController(('127.0.0.1', self.panel.port),
                                            self.config.name)
        threading.Thread(target=self.ctrl.controller_loop_safe,
                         daemon=True).start()
        self.addCleanup(setattr, self.ctrl, 'running', False)

    def wait(self, what, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if what():
                return True
            self.sleep(0.05)
        return False

    def started(self):
        # The zones exist from the config already; wait for their real state
        return (self.panel.requests.count(ZONE_STATUS_REQ) >= 3 and
                not self.ctrl._queue)

    def is_open(self, number):
        zone = self.ctrl.zones.get(number)
        return zone.state if zone else None

    def test_answered_heartbeats_keep_the_connection(self):
        self.assertTrue(self.wait(self.started, 10))
        before = self.panel.requests.count(SYSTEM_STATUS_REQ)
        self.sleep(6)
        self.assertGreater(self.panel.requests.count(SYSTEM_STATUS_REQ),
                           before + 1)
        self.assertEqual(1, self.panel.connections)

    def test_a_silent_panel_is_noticed_and_the_zones_are_read_again(self):
        self.assertTrue(self.wait(self.started, 10))
        self.assertFalse(self.is_open(2))
        self.panel.silent = True
        self.panel.open_zones.add(2)      # nobody hears about this one
        self.assertTrue(self.wait(lambda: self.panel.connections == 2, 10))
        self.assertTrue(self.wait(lambda: self.is_open(2), 10))


class TestDeadConnectionBinary(TestDeadConnection):
    protocol = controller.NXBinary


class TestResend(unittest.TestCase):
    def test_a_frame_is_framed_again_after_a_reconnect(self):
        wrapper = controller.StreamWrapper.__new__(controller.StreamWrapper)
        wrapper.reconnect = mock.Mock()
        wrapper.protocol = mock.Mock()
        wrapper.protocol.write_frame.side_effect = [
            controller.ConnectionLost(), None]
        wrapper.write_frame_raw([0x28])
        wrapper.reconnect.assert_called_once_with()
        self.assertEqual([mock.call([0x28])] * 2,
                         wrapper.protocol.write_frame.call_args_list)
        wrapper.protocol.write.assert_not_called()
