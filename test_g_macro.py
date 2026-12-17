import ctypes
import json
import os
import queue
import tempfile
import logging
from unittest.mock import Mock
from pathlib import Path
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch
import g_macro as macro


class TimingTests(unittest.TestCase):
    def test_defaults_and_bounds(self):
        self.assertEqual(macro.parse_timing('800', '10000', '30'), (.8, 10, .3))
        for base in (.8, 10):
            for factor in (.7, 1.3):
                with patch.object(macro.random, 'uniform', return_value=factor):
                    self.assertAlmostEqual(macro.random_delay(base, .3), base * factor)
        self.assertEqual(macro.random_delay(12, 0), 12)

    def test_invalid_values(self):
        for values in (('', '12', '30'), ('nan', '12', '30'), ('2', 'inf', '30'),
                       ('-1', '12', '30'), ('2', '-1', '30'), ('2', '12', '100'),
                       ('2', '12', '-1'), ('86400001', '12', '30')):
            with self.subTest(values=values), self.assertRaises(ValueError):
                macro.parse_timing(*values)

    def test_search_sorted_by_pid_and_normalizes_spaces(self):
        titles = {30: 'LOST ARK (64-bit, DX11)', 10: 'LostArk', 20: 'Other'}
        pids = {30: 900, 10: 100, 20: 50}
        with patch.object(macro, 'process_name', return_value='lostark.exe'), patch.object(macro.win32gui, 'EnumWindows', side_effect=lambda cb, arg: [cb(h, arg) for h in titles]), patch.object(macro.win32gui, 'IsWindowVisible', return_value=True), patch.object(macro.win32gui, 'GetWindowText', side_effect=titles.get), patch.object(macro.win32process, 'GetWindowThreadProcessId', side_effect=lambda h: (1, pids[h])):
            self.assertEqual([w[1] for w in macro.matching_windows('Lost Ark')], [100, 900])
            self.assertEqual(macro.matching_windows('Missing'), [])
            self.assertEqual(macro.matching_windows(''), [])


class InputTests(unittest.TestCase):
    def setUp(self):
        self.app = macro.MacroApp.__new__(macro.MacroApp)
        self.app._stop_event = threading.Event()
        self.app._state_lock = threading.RLock()
        self.app._ui_events = queue.SimpleQueue()
        self.app._time_deadline = None
        self.app._cycle_limit = None
        self.app._completed_cycles = 0
        self.app._key_due = None
        self.app._run_mode = 'fg'
        for item in (patch.object(macro.win32gui, 'IsWindow', return_value=True),
                     patch.object(macro.win32process, 'GetWindowThreadProcessId', return_value=(1, 50)),
                     patch.object(self.app, 'get_all_target_hwnds', return_value=[100, 101])):
            item.start()
            self.addCleanup(item.stop)

    def test_only_target_messages_without_foreground_or_modifier_checks(self):
        with patch.object(macro.win32gui, 'GetForegroundWindow', side_effect=AssertionError('foreground queried')), patch.object(macro.win32api, 'GetAsyncKeyState', side_effect=AssertionError('keyboard queried')), patch.object(macro.win32api, 'PostMessage') as post:
            self.assertTrue(self.app.force_send_key(100, 50, 'G'))
        calls = post.call_args_list
        self.assertEqual([c.args[0] for c in calls], [100, 101, 100, 101])
        self.assertEqual([c.args[1] for c in calls], [macro.win32con.WM_KEYDOWN] * 2 + [macro.win32con.WM_KEYUP] * 2)
        scan = macro.win32api.MapVirtualKey(ord('G'), 0)
        self.assertEqual(calls[0].args[3], 1 | (scan << 16))
        self.assertEqual(calls[2].args[3] & 0xC0000000, 0xC0000000)

    def test_macro_process_cannot_receive_targeted_key_messages(self):
        with patch.object(macro.os, 'getpid', return_value=50), \
                patch.object(macro.win32api, 'PostMessage') as post:
            with self.assertRaisesRegex(RuntimeError, '매크로 프로그램 자체'):
                self.app.force_send_key(100, 50, 'C')
            post.assert_not_called()
        with patch.object(macro.os, 'getpid', return_value=99), \
                patch.object(macro.win32process, 'GetWindowThreadProcessId',
                             side_effect=lambda hwnd: (1, 99 if hwnd == 101 else 50)), \
                patch.object(macro.win32api, 'PostMessage') as post:
            self.assertTrue(self.app.force_send_key(100, 50, 'C'))
            self.assertEqual([call.args[0] for call in post.call_args_list], [100, 100])

    def test_stale_pid_never_receives_input(self):
        with patch.object(macro.win32api, 'PostMessage') as post:
            with self.assertRaises(RuntimeError):
                self.app.force_send_key(100, 51, 'F')
            post.assert_not_called()

    def test_key_released_when_close_interrupts_hold(self):
        messages = []
        def post(hwnd, msg, key, flags):
            messages.append(msg)
            if msg == macro.win32con.WM_KEYDOWN:
                self.app._stop_event.set()
        with patch.object(macro.win32api, 'PostMessage', side_effect=post):
            self.app.force_send_key(100, 50, 'G')
        self.assertEqual(messages, [macro.win32con.WM_KEYDOWN, macro.win32con.WM_KEYUP])

    def test_time_limit_during_press_releases_key_and_stops_more_input(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        app.selected_pid = 50
        app._time_deadline = 10
        now = [9]
        messages = []
        def post(hwnd, message, key, flags):
            messages.append((hwnd, message))
            if message == macro.win32con.WM_KEYDOWN:
                now[0] = 10
        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), patch.object(macro.win32api, 'PostMessage', side_effect=post):
            self.assertFalse(app.force_send_key(100, 50, 'F', 1))
            self.assertFalse(app._send_if_running(100, 50, 'G', 1))
        self.assertEqual(messages, [(100, macro.win32con.WM_KEYDOWN), (100, macro.win32con.WM_KEYUP)])
        self.assertFalse(app._run_event.is_set())

    def test_partial_press_failure_releases_already_pressed_window(self):
        messages = []
        def post(hwnd, msg, key, flags):
            if hwnd == 101 and msg == macro.win32con.WM_KEYDOWN:
                raise RuntimeError('failed')
            messages.append((hwnd, msg))
        with patch.object(macro.win32api, 'PostMessage', side_effect=post):
            with self.assertRaises(RuntimeError):
                self.app.force_send_key(100, 50, 'F')
        self.assertEqual(messages, [(100, macro.win32con.WM_KEYDOWN), (100, macro.win32con.WM_KEYUP)])

    def test_loop_delays_and_order_and_pause_generation(self):
        app = self.app
        app._stop_event = threading.Event()
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        app.selected_hwnd, app.selected_pid = 100, 50
        app._timing = (2, 12, 0)
        keys, delays = [], []
        def sleep(duration, run_id):
            delays.append(duration)
            if len(delays) == 4:
                app._stop_event.set()
            return not app._stop_event.is_set()
        with patch.object(app, '_send_if_running', side_effect=lambda h, p, k, r: keys.append(k) or True), patch.object(app, 'log_msg'), patch.object(app, '_interruptible_sleep', side_effect=sleep):
            app.macro_loop()
        self.assertEqual(keys, ['F', 'G', 'F', 'G'])
        self.assertEqual(delays, [2, 12, 2, 12])
        app._stop_event.clear()
        app._run_id = 2
        self.assertFalse(macro.MacroApp._interruptible_sleep(app, 12, 1))

    def test_fg_worker_sends_no_keys_if_either_delay_is_zero(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_id = 1
        app.selected_hwnd, app.selected_pid = 100, 50
        for delays in ((0, 12), (2, 0), (0, 0)):
            with self.subTest(delays=delays):
                app._run_event.set()
                app._stop_event.clear()
                app._timing = (*delays, 0)
                with (
                    patch.object(app, '_send_if_running', side_effect=lambda *args: app._stop_event.set()) as send,
                    patch.object(app, '_interruptible_sleep', side_effect=lambda *args: app._stop_event.set()) as wait,
                ):
                    app.macro_loop()
                send.assert_not_called()
                wait.assert_called_once_with(.1, 1)
                self.assertEqual(app._completed_cycles, 0)

    def test_aux_only_starts_immediately_and_stops_at_count_limit(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        app._cycle_limit = 2
        app.selected_pid = 50
        now = [0.0]
        sent = []

        def sleep(delay, run_id):
            now[0] += delay
            return True

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds):
            sent.append((key, now[0], hold_seconds))
            now[0] += hold_seconds
            return True

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(app, '_send_if_running', side_effect=send), \
                patch.object(app, '_interruptible_sleep', side_effect=sleep):
            app._repeat_c(100, 50, 1, 0, 0, (('V', 1, .2),))
        self.assertEqual(sent, [('V', 0, .2), ('V', 1, .2)])
        self.assertFalse(app._run_event.is_set())
        self.assertIn('횟수', app._ui_events.get_nowait()[2])

    def test_hold_skips_all_due_keys_and_keeps_future_slots_on_schedule(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        now = [0.0]
        sent = []

        def sleep(delay, run_id):
            now[0] += delay
            return now[0] < 19

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds):
            sent.append((key, now[0]))
            now[0] += hold_seconds or 0
            return True

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro, 'AUX_IDLE_SECONDS', float('inf')), \
                patch.object(macro.random, 'choice', return_value=0), \
                patch.object(app, '_send_if_running', side_effect=send), \
                patch.object(app, '_interruptible_sleep', side_effect=sleep):
            app._repeat_c(100, 50, 1, 1.0, 0, (('V', 10.0, 5.0), ('D', 4.0, None),
                                                   ('E', 7.0, None), ('F', 17.0, None)))
        self.assertEqual([stamp for key, stamp in sent if key == 'C'], [0, 1, 2, 3, 5, 6, 9, 18])
        self.assertEqual([stamp for key, stamp in sent if key == 'D'], [4, 8, 16])
        self.assertEqual([stamp for key, stamp in sent if key == 'E'], [7])
        self.assertEqual([stamp for key, stamp in sent if key == 'F'], [17])
        self.assertEqual([stamp for key, stamp in sent if key == 'V'], [10])
        self.assertEqual(app._completed_cycles, len(sent))

    def test_configured_hold_uses_windows_keyboard_input_and_releases(self):
        app = self.app
        app._run_event = threading.Event()
        app.selected_pid = 50
        for stop in ('complete', 'time limit', 'pause', 'focus loss'):
            with self.subTest(stop=stop):
                app._run_id = 1
                app._run_event.set()
                app._time_deadline = .1 if stop == 'time limit' else None
                now = [0.0]
                foreground = [100]
                inputs = []
                posted = []

                def wait(seconds):
                    now[0] += seconds
                    if stop == 'pause':
                        app._run_id += 1
                    if stop == 'focus loss':
                        foreground[0] = 200
                    return False

                def send(count, pointer, size):
                    event = ctypes.cast(pointer, ctypes.POINTER(macro.INPUT)).contents
                    inputs.append((event.type, event.ki.wVk, event.ki.wScan, event.ki.dwFlags, now[0]))
                    return count

                with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                        patch.object(app._stop_event, 'wait', side_effect=wait), \
                        patch.object(macro.win32gui, 'GetForegroundWindow', side_effect=lambda: foreground[0]), \
                        patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0), \
                        patch.object(macro.win32api, 'PostMessage',
                                     side_effect=lambda hwnd, message, key, flags: posted.append((message, now[0]))), \
                        patch.object(macro.user32, 'SendInput', side_effect=send):
                    self.assertEqual(app.force_send_key(100, 50, 'V', 1, hold_seconds=.5),
                                     stop in ('complete', 'focus loss'))
                if stop == 'focus loss':
                    self.assertTrue(app._run_event.is_set())
                    self.assertEqual([message for message, _ in posted],
                                     [macro.win32con.WM_KEYDOWN] * 2 + [macro.win32con.WM_KEYUP] * 2)
                    self.assertAlmostEqual(posted[0][1], .02)
                    self.assertAlmostEqual(posted[-1][1], .5)
                else:
                    self.assertEqual(posted, [])
                scan = macro.win32api.MapVirtualKey(ord('V'), 0)
                self.assertEqual([entry[:4] for entry in inputs], [(1, 0, scan, 8), (1, 0, scan, 10)])
                self.assertAlmostEqual(inputs[0][4], 0)
                self.assertAlmostEqual(inputs[1][4], {'complete': .5, 'time limit': .1,
                                                     'pause': .02, 'focus loss': .02}[stop])

    def test_background_hold_switches_to_keyboard_on_focus_and_releases_on_schedule(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        now = [0.0]
        events = []

        def wait(seconds):
            now[0] += seconds

        def post(hwnd, message, key, flags):
            if hwnd == 100:
                events.append(('posted', message == macro.win32con.WM_KEYUP, now[0]))

        def send(count, pointer, size):
            event = ctypes.cast(pointer, ctypes.POINTER(macro.INPUT)).contents
            events.append(('keyboard', bool(event.ki.dwFlags & macro.win32con.KEYEVENTF_KEYUP), now[0]))
            return count

        with (
            patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]),
            patch.object(app._stop_event, 'wait', side_effect=wait),
            patch.object(macro.win32gui, 'GetForegroundWindow', side_effect=lambda: 100 if now[0] >= .1 else 200),
            patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0),
            patch.object(macro.win32api, 'PostMessage', side_effect=post),
            patch.object(macro.user32, 'SendInput', side_effect=send),
        ):
            self.assertTrue(app._send_if_running(100, 50, 'V', 1, hold_limit=.001, hold_seconds=.5))

        self.assertEqual([event[:2] for event in events],
                         [('posted', False), ('posted', True), ('keyboard', False), ('keyboard', True)])
        self.assertAlmostEqual(events[1][2], .1)
        self.assertEqual(events[1][2], events[2][2])
        self.assertAlmostEqual(events[-1][2], .5)

    def test_hold_respects_user_held_key_then_switches_to_messages_on_focus_loss(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        app.selected_pid = 50
        states = [{ord('V')}, set()]
        foreground = [100]
        now = [0.0]
        posted = []

        def key_state(vk):
            return 0x8000 if vk in states[0] else 0

        def wait(seconds):
            now[0] += seconds
            if len(states) > 1:
                states.pop(0)
                foreground[0] = 200
            return False

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro.win32gui, 'GetForegroundWindow', side_effect=lambda: foreground[0]), \
                patch.object(macro.win32api, 'GetAsyncKeyState', side_effect=key_state), \
                patch.object(app._stop_event, 'wait', side_effect=wait), \
                patch.object(macro.win32api, 'PostMessage',
                             side_effect=lambda hwnd, msg, key, flags: posted.append((msg, now[0]))), \
                patch.object(macro.user32, 'SendInput') as send:
            self.assertTrue(app.force_send_key(100, 50, 'V', 1, hold_seconds=.5))
            send.assert_not_called()
        self.assertEqual([message for message, _ in posted],
                         [macro.win32con.WM_KEYDOWN] * 2 + [macro.win32con.WM_KEYUP] * 2)
        self.assertAlmostEqual(posted[0][1], .02)
        self.assertAlmostEqual(posted[-1][1], .52)

    def test_c_worker_repeats_only_c_and_includes_hold_in_period(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        app.selected_hwnd, app.selected_pid = 100, 50
        app._run_mode = 'c'
        app._timing = (.15, .20, ())
        now = [100.0]
        deadlines = []

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds=None):
            now[0] += .04
            return True

        def wait(duration, run_id):
            deadlines.append(app._key_due)
            now[0] += duration
            if len(deadlines) == 3:
                app._stop_event.set()
            return not app._stop_event.is_set()

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro.random, 'uniform', side_effect=[.8, 1.2, 1.0]) as sample, \
                patch.object(app, '_send_if_running', side_effect=send) as key, \
                patch.object(app, '_interruptible_sleep', side_effect=wait):
            app.macro_loop()
        self.assertEqual([call.args[2] for call in key.call_args_list], ['C', 'C', 'C'])
        self.assertEqual([call.args for call in sample.call_args_list], [(.8, 1.2)] * 3)
        for actual, expected in zip(deadlines, [100.12, 100.30, 100.45], strict=True):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(app._completed_cycles, 3)


    def test_c_worker_interleaves_single_optional_presses_with_shared_random_spread(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        now = [100.0]
        presses = []

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds=None):
            presses.append((key, now[0]))
            now[0] += .03125
            return True

        def wait(duration, run_id):
            now[0] += duration
            if len(presses) == 11:
                app._run_event.clear()
            return app._run_event.is_set()

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro.random, 'choice', return_value=0), \
                patch.object(macro.random, 'uniform', return_value=1) as sample, \
                patch.object(app, '_send_if_running', side_effect=send), \
                patch.object(app, '_interruptible_sleep', side_effect=wait):
            app._repeat_c(100, 50, 1, .125, .2, (('V', .5, None),))
        self.assertEqual(presses[:6], [('C', 100.0), ('C', 100.125), ('C', 100.25),
                                     ('C', 100.375), ('V', 100.5), ('C', 100.625)])
        self.assertEqual([stamp for key, stamp in presses if key == 'V'], [100.5, 101.0])
        self.assertEqual(app._completed_cycles, 11)
        self.assertEqual(sample.call_count, 14)
        self.assertTrue(all(call.args == (.8, 1.2) for call in sample.call_args_list))


    def test_aux_keys_keep_separate_periods_and_collision_gap_does_not_shift_them(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        now = [0.0]
        presses = []

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds=None):
            presses.append((key, now[0]))
            now[0] += min(.03125, hold_limit)
            return True

        def wait(duration, run_id):
            now[0] += duration
            if now[0] >= 41:
                app._run_event.clear()
            return app._run_event.is_set()

        def uniform(low, high):
            return .125 if (low, high) == (.1, 1.0) else 1.0

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro, 'AUX_IDLE_SECONDS', float('inf')), \
                patch.object(macro.random, 'choices', side_effect=lambda items, **kwargs: items[:1]), \
                patch.object(macro.random, 'choice', return_value=0), \
                patch.object(macro.random, 'uniform', side_effect=uniform) as sample, \
                patch.object(app, '_send_if_running', side_effect=send), \
                patch.object(app, '_interruptible_sleep', side_effect=wait):
            app._repeat_c(100, 50, 1, 1.0, .2, (('F', 10.0, None), ('D', 6.0, None)))
        self.assertEqual([stamp for key, stamp in presses if key == 'F'], [10, 20, 30, 40])
        self.assertEqual([stamp for key, stamp in presses if key == 'D'], [6, 12, 18, 24, 30.15625, 36])
        self.assertGreater(app._completed_cycles, 30)
        self.assertEqual([call.args for call in sample.call_args_list].count((.1, 1.0)), 1)
        self.assertTrue(all(call.args in ((.8, 1.2), (.1, 1.0)) for call in sample.call_args_list))


    def test_start_selects_an_enabled_key_and_collision_does_not_refill_its_limit(self):
        app = self.app
        app._run_event = threading.Event()
        cases = ((1, 'ABDEF', 'AB'), (2, 'ABDEF', 'ABD'), (3, 'ABDEF', 'ABDE'), (2, 'AB', 'ABG'))
        for cap, simultaneous, expected in cases:
            with self.subTest(cap=cap, simultaneous=simultaneous):
                app._run_event.set()
                app._run_id = 1
                app._completed_cycles = 0
                now = [0.0]
                presses = []

                def send(hwnd, pid, key, run_id, hold_limit, hold_seconds=None):
                    presses.append((key, now[0]))
                    now[0] += .03125
                    return True

                def wait(duration, run_id):
                    now[0] += duration
                    return now[0] < 5.125

                def uniform(low, high):
                    return .25 if (low, high) == (.1, 1.0) else 1.0

                extras = tuple((key, 4, None) for key in simultaneous)
                extras += (('G', 4.25, None), ('X', 0, None))
                with (
                    patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]),
                    patch.object(macro, 'AUX_IDLE_SECONDS', float('inf')),
                    patch.object(macro.random, 'choices', side_effect=lambda items, **kwargs: items[:1]),
                    patch.object(macro.random, 'choice', return_value=1) as choose,
                    patch.object(macro.random, 'randint', return_value=cap) as limit,
                    patch.object(macro.random, 'uniform', side_effect=uniform) as sample,
                    patch.object(app, '_send_if_running', side_effect=send),
                    patch.object(app, '_interruptible_sleep', side_effect=wait),
                ):
                    app._repeat_c(100, 50, 1, .125, .2, extras)
                choose.assert_called_once_with(list(range(len(extras))))
                limit.assert_called_once_with(1, 3)
                self.assertEqual(sample.call_args_list.count(unittest.mock.call(.1, 1.0)), cap)
                self.assertEqual(presses[0], ('A', 0))
                self.assertEqual([key for key, stamp in presses if stamp < 4 and key != 'C'], ['A'])
                self.assertEqual(
                    [(key, stamp) for key, stamp in presses if stamp >= 4 and key != 'C'],
                    [(key, 4 + index * .28125) for index, key in enumerate(expected)],
                )
                self.assertTrue(any(key == 'C' and stamp > 4 + cap * .28125 for key, stamp in presses))
                self.assertFalse(any(key == 'C' and 4 <= stamp <= 4 + cap * .28125 for key, stamp in presses))
                self.assertEqual(app._completed_cycles, len(presses))


    def test_aux_lottery_uses_period_weights_and_resets_bonus_after_a_win(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        now = [0.0]
        presses = []
        draws = []
        first_deadlines = iter((4, 4, 4))

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds=None):
            presses.append((key, now[0]))
            return True

        def wait(duration, run_id):
            now[0] += duration
            return now[0] < 24.5

        def choose(candidates, weights, k):
            draws.append((candidates, weights))
            return [2 if len(draws) == 1 else candidates[0]]

        with (
            patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]),
            patch.object(macro, 'AUX_IDLE_SECONDS', float('inf')),
            patch.object(macro, 'random_delay', side_effect=lambda period, spread: next(first_deadlines, period)),
            patch.object(macro.random, 'choice', return_value=0),
            patch.object(macro.random, 'choices', side_effect=choose),
            patch.object(macro.random, 'randint', return_value=2),
            patch.object(macro.random, 'uniform', return_value=.125),
            patch.object(app, '_send_if_running', side_effect=send),
            patch.object(app, '_interruptible_sleep', side_effect=wait),
        ):
            app._repeat_c(100, 50, 1, 100, 0, (('A', 4, None), ('B', 5, None), ('D', 7, None)))
        self.assertEqual(draws, [([1, 2, 3], [4, 5, 7]), ([1, 3], [5, 8.75]), ([1, 2], [4, 5])])
        self.assertEqual(presses[:4], [('C', 0), ('B', 4), ('A', 4.125), ('D', 4.25)])
        self.assertEqual(presses[-2:], [('A', 24), ('B', 24.125)])

    def test_aux_idle_limit_ignores_c_and_restarts_period_from_the_early_send(self):
        app = self.app
        app._run_event = threading.Event()
        app._run_event.set()
        app._run_id = 1
        now = [0.0]
        presses = []

        def send(hwnd, pid, key, run_id, hold_limit, hold_seconds=None):
            presses.append((key, now[0]))
            return True

        def wait(duration, run_id):
            now[0] += duration
            return now[0] < 5

        with (
            patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]),
            patch.object(macro.random, 'choice', return_value=0),
            patch.object(app, '_send_if_running', side_effect=send),
            patch.object(app, '_interruptible_sleep', side_effect=wait),
        ):
            app._repeat_c(100, 50, 1, .25, 0, (('A', 4, None), ('B', 5, None), ('X', 0, None)))
        self.assertEqual([(key, stamp) for key, stamp in presses if key != 'C'],
                         [('A', 1.5), ('B', 3), ('A', 4.5)])
        self.assertGreater(len(presses), 10)


class DesktopSmokeTests(unittest.TestCase):
    def setUp(self):
        self.settings_folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.settings_folder.cleanup)
        environment = patch.dict(os.environ, {'LOCALAPPDATA': self.settings_folder.name})
        environment.start()
        self.addCleanup(environment.stop)
        worker = patch.object(macro.MacroApp, 'macro_loop', return_value=None)
        worker.start()
        self.addCleanup(worker.stop)
        self.shipped_presets = macro.BUILTIN_C_PRESETS
        presets = patch.object(macro, 'BUILTIN_C_PRESETS', {macro.DEFAULT_C_PRESET: {}})
        presets.start()
        self.addCleanup(presets.stop)
        self.root = tk.Tk()
        self.app = macro.MacroApp(self.root)
        self.root.update()
        self.addCleanup(self.close)

    def close(self):
        self.app._run_event.clear()
        self.app._stop_event.set()
        self.app._closing = True
        self.app._cancel_click()
        self.app._cancel_cursor()
        if self.app._settings_after_id is not None:
            self.root.after_cancel(self.app._settings_after_id)
            self.app._settings_after_id = None
        self.root.after_cancel(self.app._ui_after_id)
        if self.app._error_handler is not None:
            self.app._error_handler.close()
        deadline = time.monotonic() + 2
        while self.app.thread.is_alive() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        try:
            for timer in self.root.tk.call('after', 'info'):
                self.root.after_cancel(timer)
            self.root.update()
            self.root.destroy()
        except tk.TclError:
            pass

    def test_form_defaults_selection_and_layout(self):
        app = self.app
        self.assertEqual(self.root.title(), 'Desktop Utility')
        self.assertFalse(self.root.attributes('-topmost'))
        self.assertFalse(app.click_enabled.get())
        self.assertFalse(app.cursor_enabled.get())
        self.assertEqual((app.cursor_interval_seconds.get(), app.cursor_duration_seconds.get()), ('15', '2'))
        self.assertEqual(app.cursor_random_percent.get(), '15')
        self.assertFalse(app.time_limit_enabled.get())
        self.assertFalse(app.cycle_limit_enabled.get())
        self.assertEqual(app.click_minutes.get(), '30')
        self.assertEqual(app.click_unit.get(), '분')
        self.assertEqual(app.click_delay_seconds.get(), '10')
        self.assertEqual(app.click_random_percent.get(), '20')
        self.assertEqual(app.target_process.get(), 'Lost Ark')
        self.assertEqual((app.f_to_g_ms.get(), app.g_to_f_ms.get(), app.random_percent.get()), ('800', '10000', '30'))
        self.assertEqual((app.macro_mode.get(), app.c_interval_ms.get(), app.c_random_percent.get()),
                         ('fg', '150', '20'))
        with patch.object(macro, 'matching_windows', return_value=[(100, 10, 'Lost Ark')]):
            app.search_target_windows()
        self.assertEqual((app.selected_hwnd, app.selected_pid), (100, 10))
        with patch.object(macro, 'matching_windows', return_value=[]):
            app.search_target_windows()
        self.assertIsNone(app.selected_hwnd)
        shown_controls = [control for control in app.setting_controls if control not in app._c_controls]
        for control in shown_controls + [app.start_btn, app.pause_btn, app.close_btn, app.log_console]:
            self.assertTrue(control.winfo_viewable())
            self.assertLessEqual(control.winfo_rooty() + control.winfo_height(), self.root.winfo_rooty() + self.root.winfo_height())
        app.f_to_g_ms.set('nan')
        app.start_macro()
        self.assertFalse(app._run_event.is_set())

    def test_running_macro_blocks_alphabet_shortcuts_before_widget_bindings(self):
        app = self.app
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            self.assertIsNone(app._block_running_shortcuts(Mock(keysym='v')))
            app.start_macro()
            self.assertEqual(app.pause_btn.bindtags()[0], 'MacroShortcutGuard')
            self.assertEqual(app.entry.bindtags()[0], 'MacroShortcutGuard')
            self.assertEqual(app._block_running_shortcuts(Mock(keysym='V')), 'break')
            self.assertIsNone(app._block_running_shortcuts(Mock(keysym='Tab')))
            app.pause_macro()
            self.assertIsNone(app._block_running_shortcuts(Mock(keysym='v')))

    def test_shared_cursor_option_schedules_in_all_modes_and_cancels_on_pause(self):
        app = self.app
        app.cursor_enabled.set(True)
        app.cursor_duration_seconds.set('31')
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]), \
                patch.object(macro.win32api, 'SetCursorPos') as move:
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.cursor_interval_seconds.set('0.75')
            app.cursor_duration_seconds.set('0.125')
            app.cursor_random_percent.set('0')
            for mode in ('fg', 'c', 'off'):
                with self.subTest(mode=mode), patch.object(self.root, 'after', wraps=self.root.after) as later:
                    app.macro_mode.set(mode)
                    app.start_macro()
                    run_id = app._run_id
                    later.assert_any_call(750, app._begin_cursor_move, run_id, .75, .125)
                    timer = app._cursor_after_id
                    self.assertIn(timer, self.root.tk.call('after', 'info'))
                    app.pause_macro()
                    self.assertNotIn(timer, self.root.tk.call('after', 'info'))
                    app._begin_cursor_move(run_id, .75, .125)
            move.assert_not_called()

    def test_cursor_path_bends_gently_and_stays_inside_the_monitor(self):
        bounds = (0, 0, 1000, 800)
        cases = (
            ((100, 400), (900, 400), 1, (430, 448)),
            ((100, 400), (900, 400), -1, (352, 370)),
            ((100, 0), (900, 0), -1, (30, 48)),
            ((100, 400), (132, 400), 1, (401, 404)),
        )
        for origin, destination, direction, (low, high) in cases:
            with (
                self.subTest(origin=origin, destination=destination, direction=direction),
                patch.object(macro.random, 'randrange', side_effect=destination),
                patch.object(macro.random, 'choice', return_value=direction),
                patch.object(macro.random, 'uniform', side_effect=(.15, -.18, .36)),
            ):
                path = macro.cursor_path(origin, bounds)
                points = [macro.cursor_position(path, step / 100) for step in range(101)]
                self.assertEqual((points[0], points[-1]), (origin, destination))
                peak = max(y for _, y in points) if low >= origin[1] else min(y for _, y in points)
                self.assertTrue(low <= peak <= high, peak)
                self.assertEqual([x for x, _ in points], sorted(x for x, _ in points))
                self.assertTrue(all(0 <= x < 1000 and 0 <= y < 800 for x, y in points))

    def test_cursor_speed_peaks_early_and_tapers_into_the_destination(self):
        path = macro.CursorPath(((0, 0), (260, 0), (550, 0), (850, 0), (1000, 0)), .36)
        positions = [macro.cursor_position(path, step / 20)[0] for step in range(21)]
        speeds = [end - start for start, end in zip(positions, positions[1:])]
        peak = speeds.index(max(speeds))
        self.assertEqual((positions[0], positions[-1]), (0, 1000))
        self.assertTrue(5 <= peak < 10)
        self.assertEqual(speeds[:peak], sorted(speeds[:peak]))
        self.assertEqual(speeds[peak:], sorted(speeds[peak:], reverse=True))
        self.assertLess(speeds[0], 5)
        self.assertLess(speeds[-1], 5)

    def test_cursor_moves_by_curve_in_monitor_and_user_can_cancel_a_move(self):
        app = self.app
        app.macro_mode.set('c')
        self.prepare_run()
        path = macro.CursorPath(((-500, 0), (-400, 100), (-300, 100), (-160, 0), (-100, 0)), .36)
        cursor = [path.points[0]]
        now = [100.0]
        button_state = [0]

        def move(position):
            cursor[0] = position

        def advance(later, time):
            now[0] = time
            delay, callback, *args = later.call_args.args
            callback(*args)

        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro.win32api, 'GetCursorPos', side_effect=lambda: cursor[0]), \
                patch.object(macro.win32api, 'GetAsyncKeyState', side_effect=lambda vk: button_state[0]), \
                patch.object(macro.win32api, 'SetCursorPos', side_effect=move) as set_cursor, \
                patch.object(macro.win32api, 'MonitorFromPoint', return_value=12), \
                patch.object(macro.win32api, 'GetMonitorInfo', return_value={'Monitor': (-600, -10, 0, 300)}), \
                patch.object(macro, 'cursor_path', return_value=path) as choose, \
                patch.object(macro, 'random_delay', side_effect=lambda interval, spread: interval), \
                patch.object(self.root, 'after', return_value='cursor-test') as later:
            app._begin_cursor_move(app._run_id, 30, 3)
            choose.assert_called_once_with(path.points[0], (-600, -10, 0, 300), center=False)
            set_cursor.assert_not_called()
            self.assertEqual(later.call_args.args[0], 8)
            for timestamp in (100.75, 101.5, 102.25, 103.0):
                advance(later, timestamp)
            points = [path.points[0], *[call.args[0] for call in set_cursor.call_args_list]]
            distances = [b[0] - a[0] for a, b in zip(points, points[1:])]
            self.assertLess(distances[0], distances[1])
            self.assertLess(distances[-1], distances[-2])
            self.assertGreater(points[2][1], 0)
            self.assertEqual(points[-1], path.points[-1])
            later.assert_called_with(27000, app._begin_cursor_move, app._run_id, 30, 3)
            set_cursor.reset_mock()
            cursor[0] = path.points[0]
            advance(later, 130)
            cursor[0] = (-321, 15)
            advance(later, 131)
            set_cursor.assert_not_called()
            later.assert_called_with(29000, app._begin_cursor_move, app._run_id, 30, 3)
            button_state[0] = 0x8000
            advance(later, 160)
            set_cursor.assert_not_called()
            later.assert_called_with(30000, app._begin_cursor_move, app._run_id, 30, 3)
            self.assertEqual(app._cursor_move_index, 1)
        app._cursor_after_id = None

    def test_cursor_jitters_period_and_targets_center_after_three_moves(self):
        app = self.app
        self.prepare_run()
        app._run_mode = 'c'
        app._timing = (.15, .20, (), None)
        app._cursor_spread = .2
        now = [0.0]
        cursor = [(-25, 100)]
        bounds = (-600, -300, 300, 600)
        delays = [24, 36, 27, 33, 30]
        destinations = []
        with patch.object(macro.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(macro.win32api, 'GetCursorPos', side_effect=lambda: cursor[0]), \
                patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(macro.win32api, 'SetCursorPos', side_effect=lambda position: cursor.__setitem__(0, position)), \
                patch.object(macro.win32api, 'MonitorFromPoint', return_value=12), \
                patch.object(macro.win32api, 'GetMonitorInfo', return_value={'Monitor': bounds}), \
                patch.object(macro.random, 'randrange', side_effect=lambda start, stop: start), \
                patch.object(macro, 'random_delay', side_effect=delays) as draw, \
                patch.object(self.root, 'after', return_value='cursor-test') as later:
            app._schedule_cursor(app._run_id, 30, 3)
            self.assertEqual(later.call_args.args[0], 24000)
            for next_period in delays[1:]:
                delay, callback, *args = later.call_args.args
                now[0] += delay / 1000
                callback(*args)
                _, frame, *frame_args = later.call_args.args
                now[0] += 3
                frame(*frame_args)
                destinations.append(cursor[0])
                self.assertEqual(later.call_args.args[0], (next_period - 3) * 1000)
        self.assertEqual(destinations, [(-600, -300), (299, -300), (-600, -300), (-300, 0)])
        self.assertEqual(app._cursor_move_index, 0)
        self.assertEqual([call.args for call in draw.call_args_list], [(30, .2)] * 5)
        app._cursor_after_id = None

    def test_start_and_pause_always_refresh_existing_selection(self):
        app = self.app
        app._stop_event.set()  # 이 테스트에서는 실제 키 전송을 막는다.
        app.selected_hwnd, app.selected_pid = 99, 9
        with patch.object(macro, 'matching_windows', side_effect=[[(100, 10, 'Lost Ark')], [(200, 20, 'Lost Ark')], [(300, 30, 'Lost Ark')]]) as search:
            app.start_macro()
            self.assertEqual((app.selected_hwnd, app.selected_pid), (100, 10))
            app.pause_macro()
            self.assertEqual((app.selected_hwnd, app.selected_pid), (200, 20))
            app.start_macro()
            self.assertEqual((app.selected_hwnd, app.selected_pid), (300, 30))
            self.assertEqual(search.call_count, 3)
        app.pause_macro()
        with patch.object(macro, 'matching_windows', return_value=[]):
            app.start_macro()
        self.assertIsNone(app.selected_hwnd)
        self.assertFalse(app._run_event.is_set())

    def test_optional_click_delayed_repeat_and_pause_cancel(self):
        app = self.app
        app.click_random_percent.set('0')
        app._stop_event.set()
        app.click_minutes.set('bad')
        with patch.object(macro, 'matching_windows', return_value=[(100, 10, 'Lost Ark')]):
            app.start_macro()
            self.assertIsNone(app._click_after_id)
            app.pause_macro()
            app.click_enabled.set(True)
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.click_minutes.set('1.5')
            app.click_delay_seconds.set('nan')
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.click_delay_seconds.set('2.5')
            app._click_position = (999, 999)
            with patch.object(self.root, 'after', wraps=self.root.after) as schedule, patch.object(macro, 'click_at_cursor') as click:
                app.start_macro()
                schedule.assert_any_call(2500, app._click_due, app._run_id)
                click.assert_not_called()
            self.assertIsNotNone(app._click_after_id)
            self.assertEqual(app._click_interval_ms, 90000)
            self.assertIsNone(app._click_position)
            app._stop_event.clear()
            app._cancel_click()
            run_id = app._run_id
            with patch.object(macro, 'target_point_matches', return_value=True), patch.object(macro, 'click_at_cursor', return_value=True) as click, patch.object(self.root, 'after', wraps=self.root.after) as schedule:
                app._click_due(run_id)
                click.assert_called_once()
                schedule.assert_any_call(90000, app._click_due, run_id)
                timer = app._click_after_id
                self.assertIsNotNone(timer)
                app.pause_macro()
                self.assertIsNone(app._click_after_id)
                app._click_due(run_id)
                click.assert_called_once()
                self.assertNotIn(timer, self.root.tk.call('after', 'info'))
            app._stop_event.set()
            with patch.object(self.root, 'after', wraps=self.root.after) as schedule:
                app.start_macro()
                schedule.assert_any_call(2500, app._click_due, app._run_id)
            app.pause_macro()

    def test_zero_fg_delay_and_seconds_interval_run_clicks_only(self):
        app = self.app
        app.click_random_percent.set('0')
        app.f_to_g_ms.set('0')
        app.random_percent.set('unused')
        app.cycle_limit_enabled.set(True)
        app.click_minutes.set('45')
        app.click_unit_menu['menu'].invoke(1)
        self.assertEqual(app.click_entry.get(), '30')
        app.click_entry.delete(0, tk.END)
        app.click_entry.insert(0, '2.75')
        app.click_unit_menu['menu'].invoke(0)
        self.assertEqual(app.click_entry.get(), '45')
        app.click_unit_menu['menu'].invoke(1)
        self.assertEqual(app.click_entry.get(), '2.75')

        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.click_enabled.set(True)
            with patch.object(self.root, 'after', wraps=self.root.after) as schedule:
                app.start_macro()
                schedule.assert_any_call(10000, app._click_due, app._run_id)

        self.assertTrue(app._run_event.is_set())
        self.assertEqual(app._timing, (0, 10, 0))
        self.assertIsNone(app._next_key)
        self.assertIsNone(app._key_due)
        self.assertIsNone(app._cycle_limit)
        self.assertIn('키 입력 꺼짐', app.status_text.get())
        self.assertEqual(app.click_unit_menu['state'], 'disabled')
        app._cancel_click()
        with (
            patch.object(macro, 'target_point_matches', return_value=True),
            patch.object(macro, 'click_at_cursor', return_value=True) as click,
            patch.object(self.root, 'after', wraps=self.root.after) as schedule,
        ):
            app._click_due(app._run_id)
            schedule.assert_any_call(2750, app._click_due, app._run_id)
            click.assert_called_once()
        app.pause_macro()
        self.assertIsNone(app._click_after_id)
        self.assertEqual(app.click_unit_menu['state'], 'normal')

    def test_random_click_interval_is_resampled_after_the_fixed_first_delay(self):
        app = self.app
        app.click_enabled.set(True)
        app.click_unit.set('초')
        app.click_seconds.set('0.625')
        app.click_delay_seconds.set('0.125')
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            app.click_random_percent.set('100')
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.click_random_percent.set('12.5')
            with (
                patch.object(macro.random, 'uniform', side_effect=[.875, 1.125]) as draw,
                patch.object(self.root, 'after', wraps=self.root.after) as schedule,
                patch.object(macro, 'target_point_matches', return_value=True),
                patch.object(macro, 'click_at_cursor', return_value=True) as click,
            ):
                app.start_macro()
                run_id = app._run_id
                schedule.assert_any_call(125, app._click_due, run_id)
                draw.assert_not_called()
                for expected_ms in (547, 703):
                    app._cancel_click()
                    app._click_due(run_id)
                    schedule.assert_any_call(expected_ms, app._click_due, run_id)
                self.assertEqual(draw.call_args_list, [unittest.mock.call(.875, 1.125)] * 2)
                self.assertEqual(click.call_count, 2)

    def test_saved_click_position_is_reused_when_cursor_moves(self):
        app = self.app
        with patch.object(macro, 'target_point_matches', return_value=True), patch.object(app, '_running', return_value=True), patch.object(macro.win32api, 'GetCursorPos', return_value=(-120, 250)) as cursor, patch.object(macro, 'click_at_cursor', side_effect=[False, True, True]) as click:
            app._click_due(app._run_id)
            self.assertIsNone(app._click_position)
            app._cancel_click()
            app._click_due(app._run_id)
            self.assertEqual(app._click_position, (-120, 250))
            app._cancel_click()
            cursor.return_value = (900, 800)
            app._click_due(app._run_id)
            self.assertEqual(cursor.call_count, 2)
            self.assertEqual([call.args for call in click.call_args_list],
                             [((-120, 250),)] * 3)
            self.assertEqual(app._click_position, (-120, 250))
            app._cancel_click()

    def test_c_mode_uses_auto_stop_and_can_run_clicks_together(self):
        app = self.app
        app.macro_mode.set('c')
        app.f_to_g_ms.set('invalid')
        app.click_minutes.set('invalid')
        app.click_delay_seconds.set('0.25')
        app.time_limit_enabled.set(True)
        app.cycle_limit_enabled.set(True)
        self.assertEqual(app.click_checkbox['state'], 'normal')
        self.assertTrue(app._mouse_frame.winfo_manager())
        self.assertEqual(app._c_controls[0]['state'], 'normal')
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]), \
                patch.object(app, '_schedule_click', wraps=app._schedule_click) as schedule, \
                patch.object(macro, 'target_point_matches', return_value=True), \
                patch.object(macro, 'click_at_cursor') as click:
            app.c_random_percent.set('100')
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.c_random_percent.set('20')
            app.start_macro()
            self.assertTrue(app._run_event.is_set())
            self.assertEqual((app._run_mode, app._timing, app._next_key), ('c', (.15, .20, (), None), None))
            self.assertIn('C·보조 키 전송', app.status_text.get())
            self.assertGreater(app._time_deadline, time.monotonic())
            self.assertEqual(app._cycle_limit, 100)
            self.assertIsNone(app._click_after_id)
            schedule.assert_not_called()
            click.assert_not_called()
            app.pause_macro()
            app.click_enabled.set(True)
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.click_minutes.set('0.125')
            app.start_macro()
            run_id = app._run_id
            schedule.assert_called_once_with(250, run_id)
            app._cancel_click()
            app._click_due(run_id)
            click.assert_called_once()
            self.assertEqual(app._run_mode, 'c')
            app.pause_macro()
        self.assertEqual(app._c_controls[0]['state'], 'normal')
        self.assertEqual(app.click_checkbox['state'], 'normal')
        app.macro_mode.set('fg')
        self.assertTrue(app.click_enabled.get())
        self.assertEqual(app.click_checkbox['state'], 'normal')

    def test_click_only_mode_ignores_key_fields_and_keeps_fractional_settings(self):
        app = self.app
        app.macro_mode.set('off')
        app.f_to_g_ms.set('invalid')
        app.c_interval_ms.set('invalid')
        app.cycle_limit_enabled.set(True)
        app.cycle_limit_count.set('invalid')
        app.click_enabled.set(True)
        app.click_delay_seconds.set('0.125')
        app.click_random_percent.set('2.75')
        app.time_limit_enabled.set(True)
        app.time_limit_minutes.set('0.0125')
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]), \
                patch.object(macro.time, 'monotonic', return_value=100):
            app.start_macro()
            self.assertTrue(app._run_event.is_set())
            self.assertEqual(app._click_due_at, 100.125)
            self.assertEqual(app._time_deadline, 100.75)
            self.assertIsNone(app._cycle_limit)
            app.pause_macro()
        self.reload_app()
        self.assertEqual((self.app.macro_mode.get(), self.app.click_delay_seconds.get(),
                          self.app.click_random_percent.get(), self.app.time_limit_minutes.get()),
                         ('off', '0.125', '2.75', '0.0125'))

    def prepare_run(self, run_id=10):
        self.app._run_id = run_id
        self.app._run_event.set()
        self.app._stop_event.clear()
        self.app.selected_hwnd, self.app.selected_pid = 100, 50
        self.app._status = '실행'

    def test_covered_first_click_has_no_movement_or_saved_position(self):
        self.prepare_run()
        with patch.object(macro, 'target_point_matches', return_value=False), patch.object(macro.win32api, 'GetCursorPos', return_value=(20, 30)), patch.object(macro, 'click_at_cursor') as click, patch.object(macro.win32api, 'SetCursorPos') as move:
            self.app._click_due(10)
            click.assert_not_called()
            move.assert_not_called()
            self.assertIsNone(self.app._click_position)
            self.assertIsNotNone(self.app._click_after_id)

    def test_old_error_and_old_click_do_not_stop_or_change_new_run(self):
        self.prepare_run(1)
        self.app._request_stop(1, '오류 정지', 'old failure')
        self.assertFalse(self.app._run_event.is_set())
        self.prepare_run(2)
        self.app._completed_cycles = 8
        self.app._click_position = (400, 500)
        self.app._schedule_click(10000, 2)
        timer = self.app._click_after_id
        with patch.object(self.app, 'search_target_windows') as search, patch.object(macro, 'click_at_cursor') as click:
            self.app._poll_ui()
            self.app._click_due(1)
            self.app._request_stop(1, '오류 정지', 'late failure')
            self.app._complete_cycle(1)
            self.assertTrue(self.app._run_event.is_set())
            self.assertEqual(self.app._run_id, 2)
            self.assertEqual(self.app._completed_cycles, 8)
            self.assertEqual(self.app._click_position, (400, 500))
            self.assertEqual(self.app._click_after_id, timer)
            search.assert_not_called()
            click.assert_not_called()

    def test_time_limit_stops_before_key_or_click_and_preserves_window(self):
        self.prepare_run()
        self.app._time_deadline = 100
        self.app._schedule_click(10000, 10)
        with patch.object(macro.time, 'monotonic', return_value=100), patch.object(self.app, 'force_send_key') as key, patch.object(macro, 'click_at_cursor') as click, patch.object(self.app, 'search_target_windows'):
            self.assertFalse(self.app._send_if_running(100, 50, 'F', 10))
            self.app._click_due(10)
            self.app._poll_ui()
            key.assert_not_called()
            click.assert_not_called()
            self.assertFalse(self.app._run_event.is_set())
            self.assertIsNone(self.app._click_after_id)
            self.assertIn('시간 제한', self.app.status_text.get())
            self.assertTrue(self.root.winfo_exists())

    def test_count_limit_and_earlier_time_limit(self):
        self.prepare_run()
        self.app._cycle_limit = 2
        self.app._time_deadline = 200
        with patch.object(macro.time, 'monotonic', return_value=100):
            self.app._complete_cycle(10)
            self.assertTrue(self.app._run_event.is_set())
            self.app._complete_cycle(10)
            self.assertFalse(self.app._run_event.is_set())
        stop = self.app._ui_events.get_nowait()
        while stop[0] != 'stop':
            stop = self.app._ui_events.get_nowait()
        self.assertIn('횟수', stop[2])
        self.prepare_run(11)
        self.app._completed_cycles = 1
        self.app._time_deadline = 99
        with patch.object(macro.time, 'monotonic', return_value=100):
            self.app._complete_cycle(11)
        stop = self.app._ui_events.get_nowait()
        self.assertIn('시간 제한', stop[2])

    def test_start_limits_validation_and_restart_reset(self):
        app = self.app
        app.time_limit_enabled.set(True)
        app.cycle_limit_enabled.set(True)
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            app.cycle_limit_count.set('1.5')
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.cycle_limit_count.set('2')
            app.time_limit_minutes.set('1.5')
            with patch.object(macro.time, 'monotonic', return_value=100):
                app.start_macro()
            self.assertEqual(app._time_deadline, 190)
            self.assertEqual(app._cycle_limit, 2)
            app._completed_cycles = 1
            app._click_position = (20, 30)
            app.pause_macro()
            with patch.object(macro.time, 'monotonic', return_value=200):
                app.start_macro()
            self.assertEqual(app._time_deadline, 290)
            self.assertEqual(app._completed_cycles, 0)
            self.assertIsNone(app._click_position)

    def test_status_uses_real_deadlines_and_layout_all_edges(self):
        self.prepare_run()
        app = self.app
        app._set_next_key('G', 2, 10)
        with patch.object(macro.time, 'monotonic', return_value=100):
            app._set_next_key('G', 2, 10)
            app._schedule_click(10000, 10)
            app._time_deadline = 160
        app._completed_cycles = 3
        with patch.object(macro.time, 'monotonic', return_value=101):
            app._render_status()
        text = app.status_text.get()
        for value in ('PID 50', 'G: 1.000초', '클릭 9.000초', '3회', '59.000초'):
            self.assertIn(value, text)
        self.root.update_idletasks()
        shown_controls = [control for control in app.setting_controls if control not in app._c_controls]
        for control in shown_controls + [app.status_label, app.start_btn, app.pause_btn, app.close_btn]:
            self.assertTrue(control.winfo_viewable())
            self.assertGreaterEqual(control.winfo_rootx(), self.root.winfo_rootx())
            self.assertLessEqual(control.winfo_rootx() + control.winfo_width(), self.root.winfo_rootx() + self.root.winfo_width())
            self.assertLessEqual(control.winfo_rooty() + control.winfo_height(), self.root.winfo_rooty() + self.root.winfo_height())

    def test_log_cap_rotation_and_write_failure(self):
        app = self.app
        for i in range(1100):
            app._append_log(f'line {i}')
        lines = app.log_console.get('1.0', 'end-1c').splitlines()
        self.assertEqual(len(lines), 1000)
        self.assertEqual(lines[0], 'line 100')
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'LOCALAPPDATA': folder}):
            for i in range(4):
                app._record_error(10, 50, f'error {i} ' + 'x' * 600000)
            handler = app._error_handler
            self.assertEqual(handler.maxBytes, 1048576)
            self.assertEqual(handler.backupCount, 2)
            path = Path(folder) / 'DesktopUtility' / 'logs'
            self.assertEqual({p.name for p in path.iterdir()}, {'errors.log', 'errors.log.1', 'errors.log.2'})
            self.assertIn('run=10 PID=50', (path / 'errors.log').read_text(encoding='utf-8'))
            self.prepare_run()
            with patch.object(handler, 'emit', side_effect=OSError('denied')), patch.object(app, 'search_target_windows'):
                app._request_stop(10, '오류 정지', 'send failure')
                app._poll_ui()
            self.assertFalse(app._run_event.is_set())
            self.assertIn('오류 로그 기록 실패', app.log_console.get('1.0', 'end'))
            handler.close()
            app._error_handler = None

    def test_close_cancels_click_timer(self):
        app = self.app
        app._run_event.set()
        app._click_after_id = self.root.after(60000, lambda: None)
        timer = app._click_after_id
        app.close_app()
        self.assertIsNone(app._click_after_id)
        self.assertNotIn(timer, self.root.tk.call('after', 'info'))
        with patch.object(macro, 'click_at_cursor') as click:
            app._click_due(app._run_id)
            click.assert_not_called()

    def reload_app(self):
        self.close()
        self.root = tk.Tk()
        self.app = macro.MacroApp(self.root)
        self.root.update()

    def test_last_settings_round_trip_on_close_without_starting(self):
        app = self.app
        values = {
            'target_process': 'LOST ARK', 'f_to_g_ms': '0',
            'g_to_f_ms': '15000', 'random_percent': '12.5',
            'click_enabled': True, 'click_minutes': '45', 'click_seconds': '12.5', 'click_unit': '초',
            'click_delay_seconds': '7.5', 'click_random_percent': '17.5', 'time_limit_enabled': True,
            'time_limit_minutes': '90', 'cycle_limit_enabled': True,
            'cycle_limit_count': '200',
            'macro_mode': 'c', 'c_interval_ms': '220', 'c_random_percent': '17',
            'c_extra_key': 'v', 'c_extra_interval_ms': '8000',
            'cursor_enabled': True, 'cursor_interval_seconds': '24', 'cursor_duration_seconds': '1.5',
        }
        for name, value in values.items():
            app._settings_variables[name].set(value)
        path = app._settings_path
        app._click_position = (100, 200)
        app.selected_pid = 123
        app.close_app()
        settings = {**macro.SETTING_DEFAULTS, **values}
        preset = {field: settings[field] for field in macro.C_PRESET_FIELDS}
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')),
                         {**settings, 'c_presets': {macro.DEFAULT_C_PRESET: preset}})
        self.reload_app()
        for name, value in values.items():
            self.assertEqual(self.app._settings_variables[name].get(), value)
        self.assertFalse(self.app._run_event.is_set())
        self.assertIsNone(self.app._click_position)
        self.assertEqual(self.app._completed_cycles, 0)
        self.assertIsNone(self.app._click_after_id)
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            self.app.start_macro()
        self.assertEqual(self.app._timing, (.22, .17, (('V', 8, None),), None))

    def test_optional_key_requires_one_ascii_letter_and_a_valid_period(self):
        app = self.app
        app.macro_mode.set('c')
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            for key in ('AB', '1', 'é', 'ß', '!'):
                with self.subTest(key=key):
                    app.c_extra_key.set(key)
                    app.start_macro()
                    self.assertFalse(app._run_event.is_set())
            app.c_extra_key.set('v')
            app.c_extra_interval_ms.set('-1')
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.c_extra_interval_ms.set('8000')
            app.start_macro()
            self.assertTrue(app._run_event.is_set())
            self.assertEqual(app._timing, (.15, .2, (('V', 8, None),), None))
            self.assertIsNone(app._click_after_id)
            app.pause_macro()

    def test_first_input_auto_saves_default_and_restart_always_loads_it(self):
        app = self.app
        app.macro_mode.set('c')
        self.assertEqual(app._preset_name.get(), '프리셋1')
        app.c_extra_key.set('f')
        app.c_extra_interval_ms.set('7500')
        self.root.after(700, self.root.quit)
        self.root.mainloop()
        settings = json.loads(app._settings_path.read_text(encoding='utf-8'))
        self.assertEqual(settings['c_presets']['프리셋1']['c_extra_key'], 'f')
        self.assertEqual(settings['c_presets']['프리셋1']['c_extra_interval_ms'], '7500')
        app._preset_name.set('다른 설정')
        app._save_c_preset()
        app.c_extra_key.set('d')
        app.close_app()
        self.reload_app()
        app = self.app
        self.assertEqual(app._preset_name.get(), '프리셋1')
        self.assertEqual(app.c_extra_key.get(), 'f')
        self.assertEqual(app.c_extra_interval_ms.get(), '7500')
        app._preset_name.set('다른 설정')
        app._load_c_preset()
        self.assertEqual(app.c_extra_key.get(), 'd')

    def test_preset_dropdown_changes_keys_and_keeps_shared_cursor_values(self):
        app = self.app
        app.macro_mode.set('c')
        app.c_extra_key.set('f')
        app.cursor_enabled.set(True)
        app.cursor_interval_seconds.set('15')
        app.cursor_duration_seconds.set('2')
        name = '다른 설정'
        app._preset_name.set(name)
        app._save_c_preset()

        app.c_extra_key.set('d')
        app.cursor_enabled.set(False)
        app.cursor_interval_seconds.set('25')
        app.cursor_duration_seconds.set('1.5')
        app._preset_menu.set(macro.DEFAULT_C_PRESET)
        app._preset_menu.event_generate('<<ComboboxSelected>>')
        self.assertEqual((app.c_extra_key.get(), app.cursor_enabled.get(),
                          app.cursor_interval_seconds.get(), app.cursor_duration_seconds.get()),
                         ('f', False, '25', '1.5'))

        app.cursor_interval_seconds.set('18')
        app.cursor_duration_seconds.set('2.5')
        self.root.after(700, self.root.quit)
        self.root.mainloop()
        settings = json.loads(app._settings_path.read_text(encoding='utf-8'))
        self.assertEqual(settings['cursor_interval_seconds'], '18')
        self.assertEqual(settings['cursor_duration_seconds'], '2.5')
        for preset in settings['c_presets'].values():
            self.assertFalse(any(field.startswith('cursor_') for field in preset))

        self.reload_app()
        app = self.app
        self.assertEqual((app.cursor_interval_seconds.get(), app.cursor_duration_seconds.get()), ('18', '2.5'))
        app._preset_menu.set(name)
        app._preset_menu.event_generate('<<ComboboxSelected>>')
        self.assertEqual((app.c_extra_key.get(), app.cursor_enabled.get(),
                          app.cursor_interval_seconds.get(), app.cursor_duration_seconds.get()),
                         ('d', False, '18', '2.5'))

    def test_shipped_presets_are_available_without_local_settings(self):
        self.assertFalse(self.app._settings_path.exists())
        with patch.object(macro, 'BUILTIN_C_PRESETS', self.shipped_presets):
            self.reload_app()
            app = self.app
            self.assertEqual(set(app._preset_menu['values']), set(self.shipped_presets))
            self.assertEqual(len(self.shipped_presets), 11)
            self.assertEqual((app.c_interval_ms.get(), app.c_extra_slots.get(), app.c_extra_key_k.get()),
                             ('500', '11', 'g'))
            app.macro_mode.set('c')
            for name in self.shipped_presets:
                app._preset_menu.set(name)
                app._preset_menu.event_generate('<<ComboboxSelected>>')
                self.assertEqual(app._active_c_preset, name)
                self.assertEqual((app.cursor_enabled.get(), app.cursor_interval_seconds.get(),
                                  app.cursor_duration_seconds.get()), (False, '15', '2'))
            self.root.geometry('640x600')
            self.root.update_idletasks()
            for widget in (app.click_checkbox, app._preset_menu, app.start_btn, app.log_console):
                self.assertTrue(widget.winfo_viewable())
                self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                     self.root.winfo_rooty() + self.root.winfo_height())
            app._preset_menu.set('인파')
            app._preset_menu.event_generate('<<ComboboxSelected>>')
            self.assertEqual((app.c_extra_slots.get(), app.c_extra_key_l.get()), ('12', 'Z'))
            with patch.object(macro.messagebox, 'askyesno') as confirm:
                app._delete_c_preset()
            confirm.assert_not_called()

    def test_delete_active_preset_restores_default_and_stays_deleted_after_restart(self):
        app = self.app
        app.macro_mode.set('c')
        app.c_extra_key.set('f')
        app.cursor_interval_seconds.set('15')
        name = '삭제할 설정'
        app._preset_name.set(name)
        app._save_c_preset()
        app._expand_aux_btn.invoke()
        app.c_extra_key.set('d')
        app.c_extra_key_c.set('v')
        app.cursor_interval_seconds.set('25')
        self.root.update_idletasks()
        self.assertTrue(app._delete_preset_btn.winfo_viewable())
        with patch.object(macro.messagebox, 'askyesno', return_value=True) as confirm:
            app._delete_preset_btn.invoke()
        self.assertIn(name, confirm.call_args.args[1])
        self.assertEqual(app._preset_name.get(), macro.DEFAULT_C_PRESET)
        self.assertEqual(tuple(app._preset_menu['values']), (macro.DEFAULT_C_PRESET,))
        self.assertEqual((app.c_extra_key.get(), app.c_extra_slots.get(), app.c_extra_key_c.get(),
                          app.cursor_interval_seconds.get()), ('f', '2', '', '25'))
        saved = json.loads(app._settings_path.read_text(encoding='utf-8'))
        self.assertNotIn(name, saved['c_presets'])
        self.assertEqual((saved['c_extra_key'], saved['cursor_interval_seconds']), ('f', '25'))

        self.root.after(650, self.root.quit)
        self.root.mainloop()
        self.reload_app()
        self.assertEqual(tuple(self.app._preset_menu['values']), (macro.DEFAULT_C_PRESET,))
        self.assertEqual((self.app.c_extra_key.get(), self.app.cursor_interval_seconds.get()), ('f', '25'))

    def test_preset_deletion_protects_default_and_handles_cancel_and_save_failure(self):
        app = self.app
        app.macro_mode.set('c')
        with patch.object(macro.messagebox, 'askyesno') as confirm:
            app._delete_preset_btn.invoke()
        confirm.assert_not_called()
        self.assertIn(macro.DEFAULT_C_PRESET, app._c_presets)

        name = '사용자 설정'
        app._preset_name.set(name)
        app._save_c_preset()
        before = app._settings_path.read_bytes()
        with patch.object(macro.messagebox, 'askyesno', return_value=False):
            app._delete_preset_btn.invoke()
        self.assertIn(name, app._c_presets)
        self.assertEqual(app._settings_path.read_bytes(), before)

        with (
            patch.object(macro.messagebox, 'askyesno', return_value=True),
            patch.object(macro.os, 'replace', side_effect=OSError('denied')),
            patch.object(app, '_record_error') as record,
        ):
            app._delete_preset_btn.invoke()
        record.assert_called_once()
        self.assertIn(name, app._c_presets)
        self.assertIn(name, app._preset_menu['values'])
        self.assertEqual(app._preset_name.get(), name)
        self.assertEqual(app._settings_path.read_bytes(), before)

    def test_legacy_preset_cursor_fields_yield_to_existing_shared_settings(self):
        path = self.app._settings_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            'macro_mode': 'c',
            'cursor_enabled': True,
            'cursor_interval_seconds': '21',
            'cursor_duration_seconds': '2.5',
            'c_presets': {
                macro.DEFAULT_C_PRESET: {'c_extra_key': 'f'},
                '부분 설정': {'c_extra_key': 'd', 'cursor_interval_seconds': '18'},
            },
        }), encoding='utf-8')
        self.reload_app()
        app = self.app
        self.assertEqual((app.c_extra_key.get(), app.cursor_enabled.get(),
                          app.cursor_interval_seconds.get(), app.cursor_duration_seconds.get()),
                         ('f', True, '21', '2.5'))
        app._preset_menu.set('부분 설정')
        app._preset_menu.event_generate('<<ComboboxSelected>>')
        self.assertEqual((app.c_extra_key.get(), app.cursor_enabled.get(),
                          app.cursor_interval_seconds.get(), app.cursor_duration_seconds.get()),
                         ('d', True, '21', '2.5'))

    def test_delete_row_compacts_slots_and_keeps_two_visible_after_reload(self):
        app = self.app
        app.macro_mode.set('c')
        app.c_extra_key.set('f')
        app.c_extra_key_b.set('d')
        app.c_extra_interval_ms_b.set('6000')
        app._expand_aux_btn.invoke()
        app.c_extra_key_c.set('v')
        app.c_extra_interval_ms_c.set('8000')
        self.assertTrue(app._save_settings())
        app.c_extra_interval_ms_b.set('invalid')
        app._aux_rows[0][3].invoke()
        self.assertEqual(app.c_extra_slots.get(), '2')
        self.assertEqual((app.c_extra_key.get(), app.c_extra_interval_ms.get()), ('d', '6000'))
        self.assertEqual((app.c_extra_key_b.get(), app.c_extra_interval_ms_b.get()), ('v', '8000'))
        app._aux_rows[1][3].invoke()
        app.close_app()
        self.reload_app()
        app = self.app
        self.assertEqual(app.c_extra_slots.get(), '2')
        self.assertEqual(app.c_extra_key.get(), 'd')
        self.assertEqual(app.c_extra_key_b.get(), '')
        self.assertEqual(app.c_extra_key_c.get(), '')
        self.assertEqual([row[1].winfo_viewable() for row in app._aux_rows], [1, 1] + [0] * 6)

    def test_expand_beyond_eight_and_preset_survives_restart(self):
        app = self.app
        app.macro_mode.set('c')
        self.root.update_idletasks()
        self.assertEqual([row[1].winfo_viewable() for row in app._aux_rows], [1, 1] + [0] * 6)
        app.c_extra_key.set('f')
        app.c_extra_key_b.set('d')
        app.c_extra_interval_ms_b.set('6000')
        app._preset_name.set('두 키')
        app._save_c_preset()
        app._preset_name.set(macro.DEFAULT_C_PRESET)
        app._load_c_preset()
        for _ in range(26):
            app._expand_aux_btn.invoke()
        self.assertEqual(app.c_extra_slots.get(), '28')
        self.assertEqual(app._expand_aux_btn['state'], 'normal')
        app.c_random_percent.set('15')
        bindings = [('f', '10000'), ('d', '6000')] + [('j', '9000')] * 25 + [('o', '4000')]
        for fields, values in zip(app._aux_fields, bindings, strict=True):
            for field, value in zip(fields[:2], values, strict=True):
                app._settings_variables[field].set(value)
        app.c_extra_hold_enabled_28.set(True)
        app.c_extra_hold_ms_28.set('700')
        self.root.update_idletasks()
        self.assertLessEqual(app._aux_canvas.winfo_height(), 204)
        self.assertGreater(app._aux_canvas.yview()[0], 0)
        self.assertEqual(app._aux_rows[-1][0]['text'], '28')
        app._preset_name.set('여러 키')
        app._save_c_preset()
        self.assertFalse(app._run_event.is_set())
        self.reload_app()
        app = self.app
        self.assertEqual(app.c_extra_slots.get(), '28')
        self.assertEqual(app.c_extra_key_28.get(), 'o')
        self.assertTrue(app.c_extra_hold_enabled_28.get())
        self.assertEqual(app.c_extra_hold_ms_28.get(), '700')
        self.assertEqual(set(app._preset_menu['values']), {macro.DEFAULT_C_PRESET, '두 키', '여러 키'})
        app._preset_name.set('두 키')
        app._load_c_preset()
        self.assertEqual(app.c_extra_slots.get(), '2')
        self.assertEqual(app.c_random_percent.get(), '20')
        self.assertFalse(app.c_extra_hold_enabled_28.get())
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            app.start_macro()
            self.assertEqual(app._timing, (.15, .2, (('F', 10.0, None), ('D', 6.0, None)), None))
            app.pause_macro()
            app._preset_name.set('여러 키')
            app._load_c_preset()
            app.start_macro()
            self.assertEqual(app._timing[2][-1], ('O', 4.0, .7))
            self.assertEqual(len(app._timing[2]), 28)
            app.pause_macro()

    def test_zero_period_disables_key_and_hold_fields_are_independent(self):
        app = self.app
        app.macro_mode.set('c')
        self.assertFalse(app.c_hold_enabled.get())
        self.assertFalse(app.c_extra_hold_enabled.get())
        app.c_interval_ms.set('0')
        app.c_hold_enabled.set(True)
        app.c_hold_ms.set('invalid')
        app.c_extra_key.set('f')
        app.c_extra_interval_ms.set('0')
        app.c_extra_hold_enabled.set(True)
        app.c_extra_hold_ms.set('invalid')
        with patch.object(macro, 'matching_windows', return_value=[(100, 50, 'Lost Ark')]):
            app.start_macro()
            self.assertFalse(app._run_event.is_set())
            app.c_extra_key_b.set('d')
            app.c_extra_hold_enabled_b.set(True)
            app.c_extra_hold_ms_b.set('800')
            app.start_macro()
            self.assertEqual(app._timing, (0, .2, (('D', 10, .8),), None))
            self.assertTrue(app._run_event.is_set())
            app.pause_macro()
        self.assertTrue(app._save_settings())
        self.reload_app()
        self.assertEqual(self.app.c_interval_ms.get(), '0')
        self.assertEqual(self.app.c_extra_interval_ms.get(), '0')

    def test_settings_debounce_and_partial_invalid_input(self):
        app = self.app
        with patch.object(app, '_save_settings', wraps=app._save_settings) as save:
            for value in ('1', '12', '123', '1234'):
                app.f_to_g_ms.set(value)
            self.root.after(650, self.root.quit)
            self.root.mainloop()
            self.assertEqual(save.call_count, 1)
        app.f_to_g_ms.set('nan')
        app.g_to_f_ms.set('18000')
        self.assertTrue(app._save_settings())
        data = json.loads(app._settings_path.read_text(encoding='utf-8'))
        self.assertEqual(data['f_to_g_ms'], '1234')
        self.assertEqual(data['g_to_f_ms'], '18000')
        self.assertEqual(set(data), set(macro.SETTING_DEFAULTS) | {'c_presets'})

    def test_damaged_or_wrong_type_settings_load_defaults(self):
        path = self.app._settings_path
        path.parent.mkdir(parents=True, exist_ok=True)
        for content in ('{broken json', '[]'):
            path.write_text(content, encoding='utf-8')
            self.reload_app()
            self.assertEqual(self.app.f_to_g_ms.get(), '800')
            self.assertFalse(self.app.click_enabled.get())
            self.assertFalse(self.app._run_event.is_set())
        path.write_bytes(b'\xff\xfeinvalid')
        self.reload_app()
        self.assertEqual(self.app.g_to_f_ms.get(), '10000')
        with patch.object(Path, 'read_text', side_effect=PermissionError('denied')):
            self.reload_app()
            self.assertEqual(self.app.f_to_g_ms.get(), '800')
            self.assertFalse(self.app._run_event.is_set())

    def test_valid_saved_fields_survive_invalid_fields_and_unknown_keys(self):
        path = self.app._settings_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'f_to_g_ms': '1100', 'g_to_f_ms': 'inf',
            'click_enabled': 'false', 'time_limit_enabled': True,
            'cycle_limit_count': '1.5', 'pid': 999, 'click_position': [1, 2],
            'c_extra_key_b': 'd', 'c_extra_interval_ms_b': '6000'}), encoding='utf-8')
        self.reload_app()
        self.assertEqual(self.app.f_to_g_ms.get(), '1100')
        self.assertEqual(self.app._preset_name.get(), '프리셋1')
        self.assertEqual((self.app.c_extra_key_b.get(), self.app.c_extra_interval_ms_b.get()), ('d', '6000'))
        self.assertEqual(self.app.g_to_f_ms.get(), '10000')
        self.assertFalse(self.app.click_enabled.get())
        self.assertTrue(self.app.time_limit_enabled.get())
        self.assertEqual(self.app.cycle_limit_count.get(), '100')
        self.assertIsNone(self.app._click_position)
        self.assertFalse(self.app._run_event.is_set())

    def test_failed_settings_replace_keeps_previous_file_and_shutdown_works(self):
        app = self.app
        app.f_to_g_ms.set('900')
        app._save_settings()
        before = app._settings_path.read_bytes()
        app.f_to_g_ms.set('1200')
        with patch.object(macro.os, 'replace', side_effect=OSError('denied')), patch.object(app, '_record_error') as record:
            self.assertFalse(app._save_settings())
            self.assertEqual(app._settings_path.read_bytes(), before)
            self.assertEqual(app._saved_settings['f_to_g_ms'], '900')
            self.assertEqual(list(app._settings_path.parent.glob('*.tmp')), [])
            record.assert_called_once()
            app.close_app()
        self.assertTrue(app._closing)
        self.assertTrue(app._stop_event.is_set())

    def test_start_saves_settings_even_without_available_game(self):
        app = self.app
        app.f_to_g_ms.set('1500')
        with patch.object(macro, 'matching_windows', return_value=[]):
            app.start_macro()
        self.assertFalse(app._run_event.is_set())
        self.assertEqual(json.loads(app._settings_path.read_text(encoding='utf-8'))['f_to_g_ms'], '1500')

    def test_real_background_delivery(self):
        received = []
        wc = macro.win32gui.WNDCLASS()
        wc.lpszClassName = 'DesktopUtilityInputTest'
        def callback(h, m, w, l):
            if m in (macro.win32con.WM_KEYDOWN, macro.win32con.WM_KEYUP):
                received.append((m, w, l))
                return 0
            return macro.win32gui.DefWindowProc(h, m, w, l)
        wc.lpfnWndProc = callback
        atom = macro.win32gui.RegisterClass(wc)
        hwnd = macro.win32gui.CreateWindow(atom, 'Input test', 0, 0, 0, 100, 100, 0, 0, 0, None)
        try:
            self.assertNotEqual(macro.win32gui.GetForegroundWindow(), hwnd)
            pid = macro.win32process.GetWindowThreadProcessId(hwnd)[1]
            # This test window lives in the same Python process as the test harness.
            self.prepare_run()
            self.app.selected_hwnd, self.app.selected_pid = hwnd, pid
            self.app._run_mode = 'c'
            self.app._timing = (.15, .2, (('V', 1, .08),), None)
            self.app._schedule_cursor(self.app._run_id, 30, 3)
            self.assertIsNotNone(self.app._cursor_after_id)
            cursor = [(50, 50)]
            hold_result = queue.SimpleQueue()

            def hold():
                try:
                    hold_result.put(self.app._send_if_running(hwnd, pid, 'V', self.app._run_id,
                                                              hold_seconds=.18))
                except Exception as exc:
                    hold_result.put(exc)

            with patch.object(macro.os, 'getpid', return_value=-1), \
                    patch.object(macro.user32, 'SendInput') as native_input, \
                    patch.object(macro.win32api, 'GetCursorPos', side_effect=lambda: cursor[0]), \
                    patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0), \
                    patch.object(macro.win32api, 'SetCursorPos', side_effect=lambda position: cursor.__setitem__(0, position)) as move, \
                    patch.object(macro.win32api, 'MonitorFromPoint', return_value=1), \
                    patch.object(macro.win32api, 'GetMonitorInfo', return_value={'Monitor': (0, 0, 999, 999)}), \
                    patch.object(macro, 'cursor_path', return_value=macro.CursorPath(
                        ((50, 50), (200, 300), (350, 440), (560, 560), (650, 650)), .36)):
                for key in ('F', 'G', 'C'):
                    self.assertTrue(self.app._send_if_running(hwnd, pid, key, self.app._run_id))
                    macro.win32gui.PumpWaitingMessages()
                self.app._cancel_cursor()
                self.app._begin_cursor_move(self.app._run_id, 30, .12)
                worker = threading.Thread(target=hold, daemon=True)
                worker.start()
                deadline = time.monotonic() + 3
                moving_while_held = False
                while worker.is_alive() and time.monotonic() < deadline:
                    self.root.update()
                    macro.win32gui.PumpWaitingMessages()
                    key_down_seen = any(msg == macro.win32con.WM_KEYDOWN and key == ord('V') for msg, key, _ in received)
                    key_up_seen = any(msg == macro.win32con.WM_KEYUP and key == ord('V') for msg, key, _ in received)
                    moving_while_held |= move.called and key_down_seen and not key_up_seen
                    time.sleep(.005)
                worker.join(.1)
                self.assertFalse(worker.is_alive())
                self.assertIs(hold_result.get_nowait(), True)
                self.assertTrue(moving_while_held)
                self.app._cancel_cursor()
                self.assertTrue(self.app._send_if_running(hwnd, pid, 'C', self.app._run_id))
                macro.win32gui.PumpWaitingMessages()
                native_input.assert_not_called()
            self.assertTrue(self.app._run_event.is_set())
            self.assertEqual([(m, w) for m, w, l in received], [
                (macro.win32con.WM_KEYDOWN, ord('F')), (macro.win32con.WM_KEYUP, ord('F')),
                (macro.win32con.WM_KEYDOWN, ord('G')), (macro.win32con.WM_KEYUP, ord('G')),
                (macro.win32con.WM_KEYDOWN, ord('C')), (macro.win32con.WM_KEYUP, ord('C')),
                (macro.win32con.WM_KEYDOWN, ord('V')), (macro.win32con.WM_KEYUP, ord('V')),
                (macro.win32con.WM_KEYDOWN, ord('C')), (macro.win32con.WM_KEYUP, ord('C')),
            ])
        finally:
            macro.win32gui.DestroyWindow(hwnd)
            macro.win32gui.UnregisterClass(atom, None)

    def test_close_without_confirmation_and_worker_stops(self):
        started = time.monotonic()
        self.app.on_closing()
        self.app.on_closing()
        self.assertTrue(self.app._stop_event.is_set())
        self.assertFalse(self.app._run_event.is_set())
        self.assertEqual(self.root.state(), 'withdrawn')
        deadline = time.monotonic() + 1
        while self.app.thread.is_alive() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(self.app.thread.is_alive())
        self.assertLess(time.monotonic() - started, 1)



class MouseTests(unittest.TestCase):
    def test_interval_validation(self):
        self.assertEqual(macro.parse_click_interval('30'), 1800000)
        self.assertEqual(macro.parse_click_interval('1.5'), 90000)
        self.assertEqual(macro.parse_click_interval('1.5', '초'), 1500)
        self.assertEqual(macro.parse_click_interval('0.125', '초'), 125)
        self.assertEqual(macro.parse_click_interval('0.1'), 6000)
        self.assertEqual(macro.parse_click_interval('604800', '초'), 604800000)
        with self.assertRaises(ValueError):
            macro.parse_click_interval('604801', '초')
        for value in ('', 'nan', 'inf', '0', '-1', '.000001', '10081'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                macro.parse_click_interval(value)

    def test_first_delay_validation(self):
        self.assertEqual(macro.parse_click_delay('10'), 10000)
        self.assertEqual(macro.parse_click_delay('2.5'), 2500)
        self.assertEqual(macro.parse_click_delay('0.125'), 125)
        for value in ('', 'nan', 'inf', '0', '-1', '.0001', '86401'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                macro.parse_click_delay(value)

    def test_saved_position_move_happens_before_click(self):
        order = []
        with patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0), patch.object(macro.win32api, 'SetCursorPos', side_effect=lambda pos: order.append(('move', pos))), patch.object(macro.user32, 'SendInput', side_effect=lambda *args: order.append(('click', args[0])) or 2):
            self.assertTrue(macro.click_at_cursor((-100, 300)))
        self.assertEqual(order, [('move', (-100, 300)), ('click', 2)])
        with patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0x8000), patch.object(macro.win32api, 'SetCursorPos') as move, patch.object(macro.user32, 'SendInput') as send:
            self.assertFalse(macro.click_at_cursor((400, 500)))
            move.assert_not_called()
            send.assert_not_called()

    def test_click_pair_does_not_move_cursor(self):
        self.assertEqual(ctypes.sizeof(macro.INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
        sent = []
        def send(count, events, size):
            for i in range(count):
                event = events[i]
                sent.append((event.type, event.mi.dx, event.mi.dy, event.mi.dwFlags))
            return count
        with patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0), patch.object(macro.user32, 'SendInput', side_effect=send):
            self.assertTrue(macro.click_at_cursor())
        self.assertEqual(sent, [(0, 0, 0, macro.win32con.MOUSEEVENTF_LEFTDOWN),
                                (0, 0, 0, macro.win32con.MOUSEEVENTF_LEFTUP)])

    def test_user_held_button_is_not_released(self):
        with patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0x8000), patch.object(macro.user32, 'SendInput') as send:
            self.assertFalse(macro.click_at_cursor())
            send.assert_not_called()

    def test_partial_click_releases_button_and_reports_failure(self):
        with patch.object(macro.win32api, 'GetAsyncKeyState', return_value=0), patch.object(macro.user32, 'SendInput', side_effect=[1, 1]) as send:
            with self.assertRaises(RuntimeError):
                macro.click_at_cursor()
            self.assertEqual(send.call_count, 2)
            release = ctypes.cast(send.call_args.args[1], ctypes.POINTER(macro.INPUT)).contents
            self.assertEqual(release.mi.dwFlags, macro.win32con.MOUSEEVENTF_LEFTUP)


class ProtectionTests(unittest.TestCase):
    def test_live_process_query(self):
        self.assertIn('python', macro.process_name(os.getpid()))
        with self.assertRaises(OSError):
            macro.process_name(0)

    def test_search_rejects_wrong_process_and_query_failure(self):
        reasons = []
        def name(pid):
            if pid == 3:
                raise OSError('access denied')
            return {1: 'chrome.exe', 2: 'lostark.exe'}[pid]
        with patch.object(macro.win32gui, 'EnumWindows', side_effect=lambda cb, arg: [cb(h, arg) for h in (10, 20, 30)]), patch.object(macro.win32gui, 'IsWindowVisible', return_value=True), patch.object(macro.win32gui, 'GetWindowText', return_value='Lost Ark'), patch.object(macro.win32process, 'GetWindowThreadProcessId', side_effect=lambda h: (1, h // 10)), patch.object(macro, 'process_name', side_effect=name):
            self.assertEqual(macro.matching_windows('Lost Ark', reasons.append), [(20, 2, 'Lost Ark')])
        self.assertTrue(any('chrome.exe' in item for item in reasons))
        self.assertTrue(any('조회 실패' in item for item in reasons))

    def test_click_point_protection_closed_minimized_covered_or_unknown(self):
        with patch.object(macro.win32gui, 'IsWindow', return_value=True) as exists, patch.object(macro.win32gui, 'IsWindowVisible', return_value=True), patch.object(macro.win32gui, 'IsIconic', return_value=False) as minimized, patch.object(macro.win32gui, 'WindowFromPoint', return_value=101) as pointed, patch.object(macro.win32gui, 'GetAncestor', return_value=100) as ancestor, patch.object(macro.win32process, 'GetWindowThreadProcessId', return_value=(1, 50)) as pid:
            self.assertTrue(macro.target_point_matches((20, 30), 100, 50))
            ancestor.return_value = 200
            self.assertFalse(macro.target_point_matches((20, 30), 100, 50))
            ancestor.return_value = 100
            minimized.return_value = True
            self.assertFalse(macro.target_point_matches((20, 30), 100, 50))
            minimized.return_value = False
            exists.return_value = False
            self.assertFalse(macro.target_point_matches((20, 30), 100, 50))
            exists.return_value = True
            pid.return_value = (1, 51)
            self.assertFalse(macro.target_point_matches((20, 30), 100, 50))
            pid.return_value = (1, 50)
            pointed.side_effect = OSError('query failure')
            self.assertFalse(macro.target_point_matches((20, 30), 100, 50))

    def test_count_validation(self):
        self.assertEqual(macro.parse_cycle_limit('100'), 100)
        for value in ('', 'nan', '1.5', '0', '-1', '1000001'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                macro.parse_cycle_limit(value)


if __name__ == '__main__':
    unittest.main()
