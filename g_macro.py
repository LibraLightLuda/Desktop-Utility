import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
import threading
import time
import random
import ctypes
from ctypes import wintypes
import math
import subprocess
import sys
import os
import json
import tempfile
import queue
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import NamedTuple
import win32gui
import win32api
import win32con
import win32process
from builtin_presets import BUILTIN_C_PRESETS

ES_CONTINUOUS        = 0x80000000
ES_SYSTEM_REQUIRED   = 0x00000001
ES_DISPLAY_REQUIRED  = 0x00000002

# 관리자 권한 확인 및 요청
def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except:
        return False

def parse_key_interval(value):
    milliseconds = float(value)
    if not 1 <= milliseconds <= 86400000:
        raise ValueError('지연은 1~86,400,000ms 범위로 입력하세요.')
    return milliseconds / 1000


def parse_repeat_period(value):
    return 0 if float(value) == 0 else parse_key_interval(value)


def parse_random_percent(value):
    percent = float(value)
    if not 0 <= percent < 100:
        raise ValueError('랜덤 폭은 0 이상 100 미만의 %로 입력하세요.')
    return percent / 100


def parse_timing(f_to_g, g_to_f, percent):
    f_delay, g_delay = parse_repeat_period(f_to_g), parse_repeat_period(g_to_f)
    return f_delay, g_delay, parse_random_percent(percent) if f_delay and g_delay else 0


def random_delay(base_seconds, spread):
    return base_seconds * random.uniform(1 - spread, 1 + spread)


def parse_click_interval(interval, unit='분'):
    if unit not in ('분', '초'):
        raise ValueError('클릭 간격 단위를 선택하세요.')
    value = float(interval)
    scale, max_value = (1000, 604800) if unit == '초' else (60000, 10080)
    if not (1 <= value * scale and value <= max_value):
        raise ValueError(f'간격은 1ms 이상 {max_value:,}{unit} 이하로 입력하세요.')
    return value * scale


def parse_click_delay(seconds):
    value = float(seconds)
    if not .001 <= value <= 86400:
        raise ValueError('시간은 0.001~86,400초 범위로 입력하세요.')
    return value * 1000


class CursorPath(NamedTuple):
    points: tuple[tuple[float, float], ...]
    acceleration_bias: float


def cursor_path(origin, bounds, center=False):
    left, top, right, bottom = bounds
    x, y = origin
    inset_x = (right - left) // 3 if center else 0
    inset_y = (bottom - top) // 3 if center else 0
    target_x = (left + inset_x, right - inset_x)
    target_y = (top + inset_y, bottom - inset_y)
    destination = (random.randrange(*target_x), random.randrange(*target_y))
    if math.dist(origin, destination) < 16:
        far_x = max((target_x[0], target_x[1] - 1), key=lambda edge: abs(edge - x))
        far_y = max((target_y[0], target_y[1] - 1), key=lambda edge: abs(edge - y))
        if abs(far_x - x) >= abs(far_y - y):
            destination = (far_x, destination[1])
        else:
            destination = (destination[0], far_y)
    dx, dy = destination[0] - x, destination[1] - y

    def control(fraction, bend):
        return (max(left, min(right - 1, x + dx * fraction - dy * bend)),
                max(top, min(bottom - 1, y + dy * fraction + dx * bend)))

    distance = math.hypot(dx, dy)
    bend = random.choice((-1, 1)) * min(random.uniform(.10, .18), 72 / max(1, distance))
    middle = control(.55, bend)
    # Bend inward when the monitor edge clips the preferred direction.
    if dx * (middle[1] - y) == dy * (middle[0] - x):
        bend = -bend
        middle = control(.55, bend)
    first = control(.26, bend * .7)
    approach = control(.85, bend * random.uniform(-.22, .32))
    return CursorPath((origin, first, middle, approach, destination), random.uniform(.26, .48))


def cursor_position(path, progress):
    # Shift the peak speed earlier while keeping acceleration smooth at both ends.
    shifted = progress + path.acceleration_bias * progress * (1 - progress)
    eased = shifted ** 3 * (10 + shifted * (-15 + 6 * shifted))
    backward = 1 - eased
    weights = (backward ** 4, 4 * backward ** 3 * eased, 6 * backward ** 2 * eased ** 2,
               4 * backward * eased ** 3, eased ** 4)
    return tuple(round(sum(weight * coordinate for weight, coordinate in zip(weights, axis)))
                 for axis in zip(*path.points))


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG),
                ('mouseData', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD),
                ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD),
                ('dwExtraInfo', ctypes.c_size_t)]


class INPUT_DATA(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ('data',)
    _fields_ = [('type', wintypes.DWORD), ('data', INPUT_DATA)]


user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT


def click_at_cursor(position=None):
    if win32api.GetAsyncKeyState(win32con.VK_LBUTTON) & 0x8000:
        return False
    if position is not None:
        win32api.SetCursorPos(position)
    events = (INPUT * 2)(
        INPUT(type=0, mi=MOUSEINPUT(dwFlags=win32con.MOUSEEVENTF_LEFTDOWN)),
        INPUT(type=0, mi=MOUSEINPUT(dwFlags=win32con.MOUSEEVENTF_LEFTUP)))
    sent = user32.SendInput(2, events, ctypes.sizeof(INPUT))
    if sent != 2:
        if sent == 1:
            release = INPUT(type=0, mi=MOUSEINPUT(dwFlags=win32con.MOUSEEVENTF_LEFTUP))
            if user32.SendInput(1, ctypes.byref(release), ctypes.sizeof(INPUT)) != 1:
                raise RuntimeError('마우스 버튼 해제 실패. 왼쪽 버튼 상태를 확인하세요.')
        raise RuntimeError('마우스 클릭 전송에 실패했습니다.')
    return True


class ErrorLogHandler(RotatingFileHandler):
    def handleError(self, record):
        raise OSError('오류 로그 기록 실패') from sys.exc_info()[1]


def parse_cycle_limit(value):
    count = int(value)
    if not 1 <= count <= 1000000:
        raise ValueError('반복 제한은 1~1,000,000회의 정수로 입력하세요.')
    return count


def valid_optional_key(value):
    key = value.strip()
    return not key or (len(key) == 1 and key.isascii() and key.isalpha())


AUX_SETTINGS = {
    'c_extra_key': ('', valid_optional_key),
    'c_extra_interval_ms': ('10000', lambda value: parse_repeat_period(value) >= 0),
    'c_extra_hold_enabled': (False, None),
    'c_extra_hold_ms': ('500', parse_key_interval),
}


def aux_slot_label(index):
    return chr(ord('A') + index) if index < 26 else str(index + 1)


def aux_fields(index):
    suffix = '_' + aux_slot_label(index).lower() if index else ''
    return tuple(prefix + suffix for prefix in AUX_SETTINGS)


def saved_aux_count(settings):
    value = settings.get('c_extra_slots', '2')
    if not valid_setting('c_extra_slots', value):
        return 2
    count = int(value)
    # A file cannot request rows beyond the fields it actually contains.
    for index in range(len(AUX_FIELDS), count):
        if not all(field in settings for field in aux_fields(index)[:2]):
            return index
    return count


AUX_FIELDS = tuple(aux_fields(index) for index in range(8))
AUX_IDLE_SECONDS = 1.5
DEFAULT_C_PRESET = '프리셋1'
C_PRESET_FIELDS = ('c_interval_ms', 'c_random_percent', 'c_extra_slots', 'c_hold_enabled', 'c_hold_ms') + tuple(
    name for fields in AUX_FIELDS for name in fields
)


SETTING_DEFAULTS = {
    'target_process': 'Lost Ark', 'f_to_g_ms': '800', 'g_to_f_ms': '10000',
    'random_percent': '30', 'click_enabled': False, 'click_minutes': '30',
    'click_seconds': '30', 'click_unit': '분', 'click_random_percent': '20',
    'click_delay_seconds': '10', 'time_limit_enabled': False,
    'time_limit_minutes': '60', 'cycle_limit_enabled': False, 'cycle_limit_count': '100',
    'macro_mode': 'fg', 'c_interval_ms': '150', 'c_random_percent': '20',
    'c_extra_slots': '2', 'c_hold_enabled': False, 'c_hold_ms': '500',
    'cursor_enabled': False, 'cursor_interval_seconds': '15', 'cursor_duration_seconds': '2',
    'cursor_random_percent': '15',
    **{field: default for row in AUX_FIELDS
       for field, (default, _) in zip(row, AUX_SETTINGS.values())},
}
SETTING_VALIDATORS = {
    'target_process': lambda value: bool(value.strip()),
    'f_to_g_ms': lambda value: parse_repeat_period(value) >= 0,
    'g_to_f_ms': lambda value: parse_repeat_period(value) >= 0,
    'random_percent': lambda value: parse_random_percent(value) >= 0,
    'macro_mode': lambda value: value in ('fg', 'c', 'off'),
    'c_interval_ms': lambda value: parse_repeat_period(value) >= 0,
    'c_hold_ms': parse_key_interval,
    'cursor_interval_seconds': parse_click_delay, 'cursor_duration_seconds': parse_click_delay,
    'cursor_random_percent': lambda value: parse_random_percent(value) >= 0,
    'c_extra_slots': lambda value: int(value) >= 2,
    'c_random_percent': lambda value: parse_random_percent(value) >= 0,
    'click_minutes': parse_click_interval,
    'click_seconds': lambda value: parse_click_interval(value, '초'),
    'click_unit': lambda value: value in ('분', '초'),
    'click_random_percent': lambda value: parse_random_percent(value) >= 0,
    'click_delay_seconds': parse_click_delay,
    'time_limit_minutes': parse_click_interval, 'cycle_limit_count': parse_cycle_limit,
}


def valid_setting(name, value):
    auxiliary = AUX_SETTINGS.get(name) or AUX_SETTINGS.get(name.rsplit('_', 1)[0])
    if auxiliary is not None:
        default, validator = auxiliary
    elif name in SETTING_DEFAULTS:
        default, validator = SETTING_DEFAULTS[name], SETTING_VALIDATORS.get(name)
    else:
        return False
    if type(value) is not type(default):
        return False
    try:
        return validator is None or bool(validator(value))
    except (ValueError, TypeError, OverflowError):
        return False


kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


def process_name(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(buffer.value).name.casefold()
    finally:
        kernel32.CloseHandle(handle)


def target_point_matches(position, hwnd, pid):
    try:
        if (not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd)
                or win32gui.IsIconic(hwnd)
                or win32process.GetWindowThreadProcessId(hwnd)[1] != pid):
            return False
        pointed = win32gui.WindowFromPoint(position)
        if not pointed:
            return False
        root = win32gui.GetAncestor(pointed, 2)
        return root == hwnd and win32process.GetWindowThreadProcessId(root)[1] == pid
    except (win32gui.error, OSError):
        return False


def matching_windows(target, on_rejected=None):
    target = ''.join(target.casefold().split())
    found = []
    def collect(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if target and target in ''.join(title.casefold().split()):
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    try:
                        executable = process_name(pid)
                    except OSError as exc:
                        if on_rejected:
                            on_rejected(f'검색 제외 PID {pid}: 프로세스 조회 실패 ({exc})')
                    else:
                        if executable == 'lostark.exe':
                            found.append((hwnd, pid, title))
                        elif on_rejected:
                            on_rejected(f'검색 제외 PID {pid}: {executable} (LOSTARK.exe 필요)')
        except win32gui.error:
            pass  # 검색 도중 닫힌 창은 제외한다.
        return True
    win32gui.EnumWindows(collect, None)
    return sorted(found, key=lambda item: (item[1], item[0]))

class MacroApp:
    def __init__(self, root):
        self.root = root
        self.root.title('Desktop Utility')
        width = min(760, root.winfo_screenwidth() - 60)
        height = min(720, root.winfo_screenheight() - 100)
        root.geometry(f'{width}x{height}')
        root.minsize(min(width, 640), min(height, 600))
        root.protocol('WM_DELETE_WINDOW', self.on_closing)
        for sequence in ('<KeyPress>', '<KeyRelease>'):
            root.bind_class('MacroShortcutGuard', sequence, self._block_running_shortcuts)
        self._run_event = threading.Event()
        self._stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self._ui_events = queue.SimpleQueue()
        self._error_handler = None
        self._cached_target = ''
        self._settings_variables = {}
        self._setting_defaults = SETTING_DEFAULTS.copy()
        self._aux_fields = list(AUX_FIELDS)
        for name, value in self._setting_defaults.items():
            self._add_setting(name, value)
        self._settings_path = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local')) / 'DesktopUtility' / 'settings.json'
        self._settings_after_id = None
        self._saved_settings = SETTING_DEFAULTS.copy()
        self._c_presets = {}
        self._active_c_preset = DEFAULT_C_PRESET
        self._click_interval_ms = 1800000
        self._click_spread = .2
        self._click_position = None
        self._click_after_id = None
        self._click_due_at = None
        self._cursor_after_id = None
        self._cursor_move_index = 0
        self._cursor_spread = parse_random_percent(SETTING_DEFAULTS['cursor_random_percent'])
        self._time_deadline = None
        self._cycle_limit = None
        self._completed_cycles = 0
        self._next_key = None
        self._key_due = None
        self._status = '정지'
        self._timing = (.8, 10.0, .3)
        self._closing = False
        self._run_id = 0
        self.selected_hwnd = None
        self.selected_pid = None
        self.found_windows = []
        self._load_c_presets(BUILTIN_C_PRESETS)
        self._load_settings()
        default_preset = self._c_presets.setdefault(DEFAULT_C_PRESET, {
            field: self._saved_settings[field]
            for field in self._preset_fields(int(self._saved_settings['c_extra_slots']))
        })
        for field, value in default_preset.items():
            self._settings_variables[field].set(value)
        self._saved_settings.update(default_preset)
        self._run_mode = self.macro_mode.get()
        root.columnconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)

        top = tk.Frame(root)
        top.grid(row=0, column=0, sticky='ew', padx=12, pady=6)
        top.columnconfigure(1, weight=1)
        tk.Label(top, text='대상 창 제목').grid(row=0, column=0, padx=4)
        self.entry = tk.Entry(top, textvariable=self.target_process)
        self.entry.grid(row=0, column=1, sticky='ew', padx=4)
        self.search_btn = tk.Button(top, text='창 검색', command=self.search_target_windows)
        self.search_btn.grid(row=0, column=2, padx=4)
        self.selected_label = tk.Label(top, text='선택된 창: 없음', anchor='w')
        self.selected_label.grid(row=1, column=0, columnspan=3, sticky='ew')
        self.window_listbox = tk.Listbox(root, height=3, font=('맑은 고딕', 9), exportselection=False)
        self.window_listbox.grid(row=1, column=0, sticky='ew', padx=12)
        self.window_listbox.bind('<<ListboxSelect>>', self.on_window_select)
        self.setting_controls = [self.entry, self.search_btn, self.window_listbox]
        self._fg_controls = []
        self._c_controls = []

        settings = tk.Frame(root)
        settings.grid(row=2, column=0, sticky='ew', padx=12, pady=5)
        keyboard_settings, mouse_settings = tk.Frame(settings), tk.Frame(settings)
        for column, panel in enumerate((keyboard_settings, mouse_settings)):
            settings.columnconfigure(column, weight=1, uniform='settings')
            panel.grid(row=0, column=column, sticky='new', padx=4)
            panel.columnconfigure(0, weight=1)
        timing = tk.LabelFrame(keyboard_settings, text='키 입력 간격')
        timing.grid(row=0, column=0, sticky='ew', pady=3)
        modes = tk.Frame(timing)
        modes.grid(row=0, column=0, columnspan=2, sticky='w')
        for label, value in (('F/G 반복', 'fg'), ('C 반복', 'c'), ('키 입력 끄기', 'off')):
            control = tk.Radiobutton(modes, text=label, variable=self.macro_mode, value=value)
            control.pack(side=tk.LEFT, padx=4)
            self.setting_controls.append(control)
        mouse = tk.LabelFrame(mouse_settings, text='마우스 클릭')
        mouse.grid(row=0, column=0, sticky='ew', pady=3)
        self._mouse_frame = mouse
        self._build_aux_controls(keyboard_settings)
        limits = tk.LabelFrame(keyboard_settings, text='자동 정지')
        limits.grid(row=2, column=0, sticky='ew', pady=3)
        status = tk.LabelFrame(mouse_settings, text='실행 상태')
        status.grid(row=2, column=0, sticky='ew', pady=3)
        self._timing_rows = {'fg': [], 'c': []}
        for row, (label, variable, mode) in enumerate((
                ('F → G (ms)', self.f_to_g_ms, 'fg'),
                ('G → 다음 F (ms)', self.g_to_f_ms, 'fg'),
                ('F/G 랜덤 폭 (±%)', self.random_percent, 'fg'),
                ('C 반복 간격 (ms)', self.c_interval_ms, 'c'),
                ('C·보조 키 랜덤 폭 (±%)', self.c_random_percent, 'c')), start=1):
            caption = tk.Label(timing, text=label)
            caption.grid(row=row, column=0, sticky='w', padx=6, pady=2)
            control = tk.Entry(timing, textvariable=variable, width=12)
            control.grid(row=row, column=1, padx=6, pady=2)
            self.setting_controls.append(control)
            (self._fg_controls if mode == 'fg' else self._c_controls).append(control)
            self._timing_rows[mode].extend((caption, control))
        hold_options = tk.Frame(timing)
        hold_options.grid(row=6, column=0, columnspan=2, sticky='w', padx=4, pady=2)
        self._timing_rows['c'].append(hold_options)
        c_hold = tk.Checkbutton(hold_options, text='C 홀딩 (ms)', variable=self.c_hold_enabled)
        c_hold.pack(side=tk.LEFT)
        c_hold_ms = tk.Entry(hold_options, textvariable=self.c_hold_ms, width=9)
        c_hold_ms.pack(side=tk.LEFT)
        self._c_controls.extend((c_hold, c_hold_ms))
        self.setting_controls.extend((c_hold, c_hold_ms))
        cursor = tk.LabelFrame(mouse_settings, text='커서 이동')
        cursor.grid(row=1, column=0, sticky='ew', pady=3)
        cursor_toggle = tk.Checkbutton(cursor, text='랜덤 커서 이동', variable=self.cursor_enabled)
        cursor_toggle.grid(row=0, column=0, columnspan=4, sticky='w')
        self.setting_controls.append(cursor_toggle)
        for row, (title, variable) in enumerate((('주기 A (초)', self.cursor_interval_seconds),
                                                ('이동 시간 B (초)', self.cursor_duration_seconds),
                                                ('커서 이동 랜덤 폭 (±%)', self.cursor_random_percent)), 1):
            tk.Label(cursor, text=title).grid(row=row, column=0, sticky='w', padx=6)
            control = tk.Entry(cursor, textvariable=variable, width=10)
            control.grid(row=row, column=1, sticky='w', padx=6, pady=2)
            self.setting_controls.append(control)
        self.click_checkbox = tk.Checkbutton(mouse, text='저장 위치로 이동 후 좌클릭', variable=self.click_enabled)
        self.click_checkbox.grid(row=0, column=0, columnspan=2, sticky='w')
        tk.Label(mouse, text='첫 클릭 대기 (초)').grid(row=1, column=0, sticky='w', padx=6)
        self.click_delay_entry = tk.Entry(mouse, textvariable=self.click_delay_seconds, width=10)
        self.click_delay_entry.grid(row=1, column=1, padx=6, pady=3)
        tk.Label(mouse, text='반복 간격').grid(row=2, column=0, sticky='w', padx=6)
        click_repeat = tk.Frame(mouse)
        click_repeat.grid(row=2, column=1, padx=6, pady=3, sticky='w')
        self.click_entry = tk.Entry(click_repeat, width=10)
        self.click_entry.pack(side=tk.LEFT)
        self.click_unit_menu = tk.OptionMenu(click_repeat, self.click_unit, '분', '초')
        self.click_unit_menu.pack(side=tk.LEFT, padx=(4, 0))
        self.click_unit.trace_add('write', self._update_click_interval_entry)
        self._update_click_interval_entry()
        tk.Label(mouse, text='클릭 랜덤 폭 (±%)').grid(row=3, column=0, sticky='w', padx=6)
        click_random_entry = tk.Entry(mouse, textvariable=self.click_random_percent, width=10)
        click_random_entry.grid(row=3, column=1, sticky='w', padx=6, pady=3)
        tk.Label(mouse, text='첫 클릭 때 위치 저장 · 가려진 창은 건너뜀',
                 font=('맑은 고딕', 8)).grid(row=4, column=0, columnspan=2, sticky='w', padx=4)
        click_controls = (self.click_checkbox, self.click_delay_entry, self.click_entry,
                          self.click_unit_menu, click_random_entry)
        self.setting_controls.extend(click_controls)
        for row, (label, enabled, variable) in enumerate((
                ('시간 제한 (분)', self.time_limit_enabled, self.time_limit_minutes),
                ('입력 횟수 제한 (회)', self.cycle_limit_enabled, self.cycle_limit_count))):
            check = tk.Checkbutton(limits, text=label, variable=enabled)
            check.grid(row=row, column=0, sticky='w')
            control = tk.Entry(limits, textvariable=variable, width=10)
            control.grid(row=row, column=1, padx=5, pady=3)
            self.setting_controls.extend((check, control))
        tk.Label(limits, text='둘 다 켜면 먼저 도달한 기준에서 정지',
                 font=('맑은 고딕', 8)).grid(row=2, column=0, columnspan=2, sticky='w', padx=4)
        self.status_text = tk.StringVar()
        self.status_label = tk.Label(status, textvariable=self.status_text, anchor='w', justify='left',
                                     font=('맑은 고딕', 9))
        self.status_label.pack(fill=tk.X, padx=6, pady=4)
        buttons = tk.Frame(root)
        buttons.grid(row=3, column=0, pady=5)
        self.start_btn = tk.Button(buttons, text='시작', command=self.start_macro, width=12, bg='#d4edda')
        self.pause_btn = tk.Button(buttons, text='일시정지', command=self.pause_macro, width=12, state='disabled')
        self.close_btn = tk.Button(buttons, text='완전 종료', command=self.on_closing, width=12, bg='#f8d7da')
        for column, button in enumerate((self.start_btn, self.pause_btn, self.close_btn)):
            button.grid(row=0, column=column, padx=5)
        self.log_console = scrolledtext.ScrolledText(root, height=5, state='disabled',
            bg='#1e1e1e', fg='white', font=('맑은 고딕', 9))
        self.log_console.grid(row=4, column=0, sticky='nsew', padx=12, pady=(0, 10))
        self.log_msg('Desktop Utility 준비 완료 · LOSTARK.exe만 선택합니다.')
        self.thread = threading.Thread(target=self.macro_loop, daemon=True)
        self.thread.start()
        self._ui_after_id = root.after(200, self._poll_ui)
        self.root.after_idle(self.search_target_windows)
        self._render_status()
        for variable in self._settings_variables.values():
            variable.trace_add('write', self._queue_settings_save)
        self.macro_mode.trace_add('write', self._update_mode_controls)
        self.c_extra_slots.trace_add('write', self._refresh_aux_rows)
        self._update_mode_controls()

    def _add_setting(self, name, default):
        variable_type = tk.BooleanVar if isinstance(default, bool) else tk.StringVar
        variable = variable_type(master=self.root, value=default)
        setattr(self, name, variable)
        self._settings_variables[name] = variable
        return variable

    def _ensure_aux_settings(self, count):
        for index in range(len(self._aux_fields), count):
            fields = aux_fields(index)
            for field, (default, _) in zip(fields, AUX_SETTINGS.values()):
                self._setting_defaults[field] = default
                self._saved_settings[field] = default
                variable = self._add_setting(field, default)
                if hasattr(self, '_aux_table'):
                    variable.trace_add('write', self._queue_settings_save)
            self._aux_fields.append(fields)

    def _preset_fields(self, count):
        return C_PRESET_FIELDS + tuple(field for row in self._aux_fields[len(AUX_FIELDS):count] for field in row)

    def _build_aux_controls(self, parent):
        self._aux_panel = tk.LabelFrame(parent, text='C 모드 보조 키')
        self._aux_panel.grid(row=1, column=0, sticky='ew', pady=3)
        viewport = tk.Frame(self._aux_panel)
        viewport.pack(fill=tk.X, padx=4)
        self._aux_canvas = canvas = tk.Canvas(viewport, height=112, width=270, highlightthickness=0)
        scrollbar = ttk.Scrollbar(viewport, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.X, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._aux_table = table = tk.Frame(canvas)
        canvas.create_window(0, 0, window=table, anchor='nw')
        table.bind('<Configure>', lambda event: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<MouseWheel>', self._scroll_aux)
        for column, title in enumerate(('슬롯', '키', '주기(ms)', '', '홀딩', '길이(ms)')):
            tk.Label(table, text=title).grid(row=0, column=column, padx=2)
        self._aux_rows = []
        self._expand_aux_btn = tk.Button(self._aux_panel, text='+ 보조 키 추가', command=self._expand_aux)
        self._expand_aux_btn.pack(anchor='w', padx=6, pady=(3, 0))
        preset = tk.Frame(self._aux_panel)
        preset.pack(anchor='w', padx=6, pady=4)
        tk.Label(preset, text='프리셋').pack(side=tk.LEFT)
        self._preset_name = tk.StringVar(master=self.root, value=DEFAULT_C_PRESET)
        self._preset_menu = ttk.Combobox(preset, textvariable=self._preset_name,
                                         values=sorted(self._c_presets), width=13)
        self._preset_menu.pack(side=tk.LEFT, padx=3)
        self._preset_menu.bind('<<ComboboxSelected>>', self._load_c_preset)
        save = tk.Button(preset, text='저장', command=self._save_c_preset)
        load = tk.Button(preset, text='불러오기', command=self._load_c_preset)
        self._delete_preset_btn = tk.Button(preset, text='삭제', command=self._delete_c_preset)
        for widget in (save, load, self._delete_preset_btn):
            widget.pack(side=tk.LEFT, padx=2)
        self._c_controls.extend((self._expand_aux_btn, self._preset_menu, save, load, self._delete_preset_btn))
        self.setting_controls.extend(self._c_controls)

    def _scroll_aux(self, event):
        self._aux_canvas.yview_scroll(-int(event.delta / 120), 'units')
        return 'break'

    def _expand_aux(self):
        if self._closing or self._run_event.is_set():
            return
        count = int(self.c_extra_slots.get())
        self.c_extra_slots.set(str(count + 1))
        self._aux_canvas.update_idletasks()
        self._aux_canvas.yview_moveto(1)
        self._aux_rows[count][1].focus_set()

    def _delete_aux(self, slot):
        count = int(self.c_extra_slots.get())
        if self._closing or self._run_event.is_set() or not 0 <= slot < count:
            return
        if count > 2:
            for index in range(slot, count - 1):
                for target, source in zip(self._aux_fields[index], self._aux_fields[index + 1]):
                    value = self._settings_variables[source].get()
                    self._settings_variables[target].set(
                        value if valid_setting(source, value) else self._saved_settings[source])
            slot = count - 1
            self.c_extra_slots.set(str(count - 1))
        for field in self._aux_fields[slot]:
            self._settings_variables[field].set(self._setting_defaults[field])

    def _refresh_aux_rows(self, *_):
        count = int(self.c_extra_slots.get())
        self._ensure_aux_settings(count)
        table = self._aux_table
        for index in range(len(self._aux_rows), max(len(AUX_FIELDS), count)):
            key, period, hold, hold_ms = self._aux_fields[index]
            row = (
                tk.Label(table, text=aux_slot_label(index)),
                tk.Entry(table, textvariable=self._settings_variables[key], width=4),
                tk.Entry(table, textvariable=self._settings_variables[period], width=7),
                tk.Button(table, text='삭제', command=lambda slot=index: self._delete_aux(slot)),
                tk.Checkbutton(table, variable=self._settings_variables[hold]),
                tk.Entry(table, textvariable=self._settings_variables[hold_ms], width=7),
            )
            for column, widget in enumerate(row):
                widget.grid(row=index + 1, column=column, padx=2, pady=1)
                widget.bind('<MouseWheel>', self._scroll_aux)
            self._aux_rows.append(row)
            self._c_controls.extend(row[1:])
            self.setting_controls.extend(row[1:])
        editable = self.macro_mode.get() == 'c' and not self._run_event.is_set()
        for index, row in enumerate(self._aux_rows):
            for widget in row:
                if index < count:
                    widget.grid()
                else:
                    widget.grid_remove()
            for widget in row[1:]:
                widget.config(state='normal' if editable else 'disabled')
        self._expand_aux_btn.config(state='normal' if editable else 'disabled')

    def _update_click_interval_entry(self, *_):
        self.click_entry.config(textvariable=self._click_interval_variable())

    def _click_interval_variable(self):
        return self.click_seconds if self.click_unit.get() == '초' else self.click_minutes

    def _update_mode_controls(self, *_):
        mode = self.macro_mode.get()
        c_mode = mode == 'c'
        if c_mode:
            self._aux_panel.grid()
        else:
            self._aux_panel.grid_remove()
        for key_mode, widgets in self._timing_rows.items():
            for widget in widgets:
                if key_mode == mode:
                    widget.grid()
                else:
                    widget.grid_remove()
        for controls, enabled in ((self._fg_controls, mode == 'fg'), (self._c_controls, c_mode)):
            state = 'normal' if enabled and not self._run_event.is_set() else 'disabled'
            for control in controls:
                control.config(state=state)
        self._refresh_aux_rows()

    def _load_settings(self):
        try:
            saved = json.loads(self._settings_path.read_text(encoding='utf-8'))
            if not isinstance(saved, dict):
                raise ValueError('설정 파일은 JSON 객체여야 합니다.')
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, ValueError) as exc:
            self.log_msg(f'설정 불러오기 실패 · 기본값으로 실행합니다: {exc}')
            return
        has_flat_preset = any(field in saved for field in C_PRESET_FIELDS)
        count = saved_aux_count(saved)
        self._ensure_aux_settings(count)
        saved['c_extra_slots'] = str(count)
        for name, value in saved.items():
            if name not in self._settings_variables:
                continue
            if valid_setting(name, value):
                self._settings_variables[name].set(value)
                self._saved_settings[name] = value
            else:
                self.log_msg(f'잘못된 저장 설정 · {name}은 기본값을 사용합니다.')
        presets = saved.get('c_presets')
        if isinstance(presets, dict):
            self._load_c_presets(presets)
        elif has_flat_preset:
            self._load_c_presets({DEFAULT_C_PRESET: self._saved_settings})
        self.log_msg('마지막으로 저장한 설정을 불러왔습니다.')

    def _load_c_presets(self, presets):
        for name, values in presets.items():
            if not (1 <= len(name) <= 40 and isinstance(values, dict)):
                continue
            count = saved_aux_count(values)
            self._ensure_aux_settings(count)
            snapshot = {field: values.get(field, self._setting_defaults[field])
                        for field in self._preset_fields(count)}
            snapshot['c_extra_slots'] = str(count)
            if all(valid_setting(field, value) for field, value in snapshot.items()):
                self._c_presets[name] = snapshot

    def _save_c_preset(self):
        if self._closing or self._run_event.is_set():
            return
        name = self._preset_name.get().strip()
        if not 1 <= len(name) <= 40:
            self.log_msg('프리셋 이름을 1~40자로 입력하세요.')
            return
        snapshot = {field: self._settings_variables[field].get()
                    for field in self._preset_fields(int(self.c_extra_slots.get()))}
        if not all(valid_setting(field, value) for field, value in snapshot.items()):
            self.log_msg('키와 주기 설정을 확인한 뒤 프리셋을 저장하세요.')
            return
        if self._save_settings(name):
            self._active_c_preset = name
            self._preset_name.set(name)
            self._preset_menu.configure(values=sorted(self._c_presets))
            self.log_msg(f'프리셋 저장 · {name}')

    def _load_c_preset(self, _event=None):
        if self._closing or self._run_event.is_set():
            return
        name = self._preset_name.get().strip()
        if name not in self._c_presets:
            self.log_msg('불러올 프리셋을 선택하세요.')
            return
        if not self._save_settings():
            self._preset_name.set(self._active_c_preset)
            return
        self._apply_c_preset(name)
        if self._save_settings():
            self.log_msg(f'프리셋 적용 · {name}')

    def _c_preset_values(self, name):
        preset = self._c_presets[name]
        return {field: preset.get(field, self._setting_defaults[field])
                for field in self._preset_fields(len(self._aux_fields))}

    def _apply_c_preset(self, name):
        self._active_c_preset = name
        self._preset_name.set(name)
        values = self._c_preset_values(name)
        for field, value in values.items():
            self._settings_variables[field].set(value)
        self._saved_settings.update(values)

    def _delete_c_preset(self):
        if self._closing or self._run_event.is_set():
            return
        name = self._preset_name.get().strip()
        if name == DEFAULT_C_PRESET or name in BUILTIN_C_PRESETS:
            self.log_msg(f'내장 프리셋은 삭제할 수 없습니다 · {name}')
            return
        if name not in self._c_presets:
            self.log_msg('삭제할 프리셋을 선택하세요.')
            return
        if not messagebox.askyesno('프리셋 삭제', f'“{name}” 프리셋을 삭제하시겠습니까?',
                                   default=messagebox.NO, parent=self.root):
            return
        if not self._save_settings(delete_preset=name):
            return
        if name == self._active_c_preset:
            self._apply_c_preset(DEFAULT_C_PRESET)
        else:
            self._preset_name.set(self._active_c_preset)
        self._preset_menu.configure(values=sorted(self._c_presets))
        self.log_msg(f'프리셋 삭제 · {name}')

    def _queue_settings_save(self, *_):
        if self._closing:
            return
        if self._settings_after_id is not None:
            self.root.after_cancel(self._settings_after_id)
        self._settings_after_id = self.root.after(500, self._save_settings)

    def _save_settings(self, preset_name=None, *, delete_preset=None):
        if self._settings_after_id is not None:
            self.root.after_cancel(self._settings_after_id)
            self._settings_after_id = None
        candidate = self._saved_settings.copy()
        for name, variable in self._settings_variables.items():
            value = variable.get()
            if valid_setting(name, value):
                candidate[name] = value
        snapshot = {field: candidate[field] for field in self._preset_fields(int(candidate['c_extra_slots']))}
        presets = {**self._c_presets, self._active_c_preset: snapshot}
        if preset_name is not None:
            presets[preset_name] = snapshot
        if delete_preset is not None:
            del presets[delete_preset]
            if delete_preset == self._active_c_preset:
                candidate.update(self._c_preset_values(DEFAULT_C_PRESET))
        temporary = None
        try:
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                    dir=self._settings_path.parent, prefix='settings-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({**candidate, 'c_presets': presets}, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._settings_path)
            self._saved_settings = candidate
            self._c_presets = presets
            return True
        except OSError as exc:
            self.log_msg(f'설정 저장 실패: {exc}')
            self._record_error(self._run_id, self.selected_pid, f'설정 저장 실패: {exc}')
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def log_msg(self, msg):
        if not self._stop_event.is_set():
            self._ui_events.put(('log', time.strftime('[%H:%M:%S] ') + str(msg)))

    def _append_log(self, text):
        self.log_console.config(state='normal')
        self.log_console.insert(tk.END, text + '\n')
        lines = int(self.log_console.index('end-1c').split('.')[0]) - 1
        if lines > 1000:
            self.log_console.delete('1.0', f'{lines - 1000 + 1}.0')
        self.log_console.see(tk.END)
        self.log_console.config(state='disabled')

    def _record_error(self, run_id, pid, message):
        try:
            if self._error_handler is None:
                folder = Path(os.environ['LOCALAPPDATA']) / 'DesktopUtility' / 'logs'
                folder.mkdir(parents=True, exist_ok=True)
                self._error_handler = ErrorLogHandler(folder / 'errors.log',
                    maxBytes=1048576, backupCount=2, encoding='utf-8')
                self._error_handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
            record = logging.LogRecord('DesktopUtility', logging.ERROR, '', 0,
                                       f'run={run_id} PID={pid}: {message}', (), None)
            self._error_handler.emit(record)
        except Exception as exc:
            self.log_msg(f'오류 로그 기록 실패: {exc}')

    def _poll_ui(self):
        if self._closing:
            return
        self._eligible(self._run_id)
        for _ in range(2000):
            try:
                event = self._ui_events.get_nowait()
            except queue.Empty:
                break
            if event[0] == 'log':
                self._append_log(event[1])
            elif event[0] == 'stop':
                self._finish_run(*event[1:])
        self._render_status()
        self._ui_after_id = self.root.after(200, self._poll_ui)

    def _render_status(self):
        now = time.monotonic()
        with self._state_lock:
            running = self._running(self._run_id)
            key = f'{self._next_key}: {max(0, self._key_due - now):.3f}초' if running and self._key_due is not None else '대기 없음'
            click = f'{max(0, self._click_due_at - now):.3f}초' if running and self._click_due_at is not None else '예약 없음'
            limit = f'{max(0, self._time_deadline - now):.3f}초' if running and self._time_deadline is not None else '해제'
            count = f'{self._completed_cycles}' + (f' / {self._cycle_limit}' if self._cycle_limit is not None else '')
            keys = 'C·보조 키' if self._run_mode == 'c' else 'F/G'
            key_count = f'{keys} 전송 {count}회'
            if self._run_mode == 'off':
                key, key_count = '꺼짐', '키 입력 꺼짐'
            text = (f'{self._status} · PID {self.selected_pid or "없음"}\n'
                    f'다음 키 {key} · 클릭 {click}\n'
                    f'저장 좌표 {self._click_position or "미지정"}\n'
                    f'{key_count} · 시간 제한 {limit}')
        self.status_text.set(text)

    def _block_running_shortcuts(self, event):
        key = event.keysym
        if self._run_event.is_set() and len(key) == 1 and key.isascii() and key.isalpha():
            return 'break'

    def _install_shortcut_guard(self):
        widgets = [self.root]
        while widgets:
            widget = widgets.pop()
            tags = widget.bindtags()
            if 'MacroShortcutGuard' not in tags:
                widget.bindtags(('MacroShortcutGuard', *tags))
            widgets.extend(widget.winfo_children())

    def on_closing(self):
        self.close_app()

    def start_macro(self):
        if self._closing or self._run_event.is_set():
            return
        self._save_settings()
        self.search_target_windows()
        mode = self.macro_mode.get()
        click_enabled = self.click_enabled.get()
        keys_enabled = False
        timing = ()
        cursor_timing = None
        time_limit = count_limit = None
        try:
            if mode == 'c':
                c_period = parse_repeat_period(self.c_interval_ms.get())
                c_hold = parse_key_interval(self.c_hold_ms.get()) if c_period and self.c_hold_enabled.get() else None
                extras = []
                for index, (key_field, period_field, hold_field, hold_ms) in enumerate(
                        self._aux_fields[:int(self.c_extra_slots.get())]):
                    key = self._settings_variables[key_field].get().strip()
                    if not key:
                        continue
                    period = parse_repeat_period(self._settings_variables[period_field].get())
                    if not period:
                        continue
                    if not valid_optional_key(key):
                        raise ValueError(f'보조 키 {aux_slot_label(index)}에 영문 알파벳 한 글자를 입력하세요.')
                    hold = parse_key_interval(self._settings_variables[hold_ms].get()) if self._settings_variables[hold_field].get() else None
                    extras.append((key.upper(), period, hold))
                keys_enabled = bool(c_period or extras)
                if keys_enabled:
                    timing = (c_period, parse_random_percent(self.c_random_percent.get()), tuple(extras), c_hold)
            elif mode == 'fg':
                timing = parse_timing(self.f_to_g_ms.get(), self.g_to_f_ms.get(), self.random_percent.get())
                keys_enabled = all(timing[:2])
            if click_enabled:
                interval = parse_click_interval(self._click_interval_variable().get(), self.click_unit.get())
                delay = parse_click_delay(self.click_delay_seconds.get())
                click_spread = parse_random_percent(self.click_random_percent.get())
            if self.cursor_enabled.get():
                cursor_interval = parse_click_delay(self.cursor_interval_seconds.get()) / 1000
                cursor_duration = parse_click_delay(self.cursor_duration_seconds.get()) / 1000
                if cursor_duration > cursor_interval:
                    raise ValueError('커서 이동 시간 B는 주기 A 이하여야 합니다.')
                cursor_timing = cursor_interval, cursor_duration
                cursor_spread = parse_random_percent(self.cursor_random_percent.get())
            if not (keys_enabled or click_enabled or cursor_timing):
                raise ValueError('실행할 키 입력, 마우스 클릭 또는 커서 이동을 켜세요.')
            if self.time_limit_enabled.get():
                time_limit = parse_click_interval(self.time_limit_minutes.get()) / 1000
            if keys_enabled and self.cycle_limit_enabled.get():
                count_limit = parse_cycle_limit(self.cycle_limit_count.get())
        except ValueError as exc:
            self.log_msg(f'설정 오류: {exc}')
            return
        if not self.selected_hwnd:
            self.log_msg('시작할 LOSTARK.exe 창이 없습니다. 게임 실행/권한을 확인하세요.')
            return
        self._cancel_click()
        self._cancel_cursor()
        self._cursor_move_index = 0
        self._install_shortcut_guard()
        with self._state_lock:
            self._run_id += 1
            run_id = self._run_id
            self._timing = timing
            self._run_mode = mode if keys_enabled else 'off'
            self._cached_target = self.target_process.get()
            self._click_position = None
            self._completed_cycles = 0
            self._cycle_limit = count_limit
            self._time_deadline = time.monotonic() + time_limit if time_limit is not None else None
            self._next_key = 'F' if keys_enabled and mode == 'fg' else None
            self._key_due = time.monotonic() if self._next_key else None
            self._status = '실행'
            self._run_event.set()
        self._set_sleep_prevention(True)
        self.start_btn.config(state='disabled')
        self.pause_btn.config(state='normal')
        for control in self.setting_controls:
            control.config(state='disabled')
        actions = []
        if keys_enabled:
            actions.append('C·보조 키' if mode == 'c' else 'F/G 키')
        if click_enabled:
            actions.append('마우스 클릭')
            self._click_interval_ms = interval
            self._click_spread = click_spread
            self._schedule_click(delay, run_id)
        if cursor_timing is not None:
            actions.append('커서 이동')
            self._cursor_spread = cursor_spread
            self._schedule_cursor(run_id, *cursor_timing)
        self.log_msg(f'{", ".join(actions)} 시작 · PID {self.selected_pid}')
        self._render_status()

    def pause_macro(self):
        self._finish_run(self._run_id, '일시정지')

    def _request_stop(self, run_id, reason, error=None):
        with self._state_lock:
            if run_id != self._run_id or not self._run_event.is_set() or self._stop_event.is_set():
                return
            self._run_event.clear()
            self._ui_events.put(('stop', run_id, reason, error, self.selected_pid))

    def _finish_run(self, run_id, reason, error=None, pid=None):
        with self._state_lock:
            if self._closing or run_id != self._run_id:
                return
            self._run_event.clear()
            self._run_id += 1
            self._next_key, self._key_due = None, None
            self._status = reason
        self._cancel_click()
        self._cancel_cursor()
        self._set_sleep_prevention(False)
        self.start_btn.config(state='normal')
        self.pause_btn.config(state='disabled')
        for control in self.setting_controls:
            control.config(state='normal')
        self._update_mode_controls()
        self.search_target_windows()
        if error is not None:
            self._record_error(run_id, pid, error)
        self.log_msg(f'{reason}' + (f': {error}' if error is not None else ''))
        self._render_status()

    def _eligible(self, run_id):
        with self._state_lock:
            if not self._running(run_id):
                return False
            if self._time_deadline is not None and time.monotonic() >= self._time_deadline:
                self._request_stop(run_id, '자동정지 · 시간 제한 도달')
                return False
            return True

    def _set_next_key(self, key, delay, run_id):
        with self._state_lock:
            if run_id == self._run_id:
                self._next_key, self._key_due = key, time.monotonic() + delay

    def _complete_cycle(self, run_id):
        with self._state_lock:
            if run_id != self._run_id:
                return
            self._completed_cycles += 1
            if self._eligible(run_id) and self._cycle_limit is not None and self._completed_cycles >= self._cycle_limit:
                self._request_stop(run_id, '자동정지 · 입력 횟수 도달')

    def _schedule_cursor(self, run_id, interval, duration, elapsed=0):
        cycle = max(duration, random_delay(interval, self._cursor_spread))
        delay_ms = max(1, math.ceil((cycle - elapsed) * 1000))
        self._cursor_after_id = self.root.after(delay_ms, self._begin_cursor_move, run_id, interval, duration)

    def _cancel_cursor(self):
        if self._cursor_after_id is not None:
            self.root.after_cancel(self._cursor_after_id)
            self._cursor_after_id = None

    def _begin_cursor_move(self, run_id, interval, duration):
        if not self._eligible(run_id):
            return
        self._cursor_after_id = None
        try:
            origin = win32api.GetCursorPos()
            monitor = win32api.MonitorFromPoint(origin, 2)
            path = cursor_path(origin, win32api.GetMonitorInfo(monitor)['Monitor'],
                               center=self._cursor_move_index == 3)
            self._cursor_frame(run_id, interval, duration, time.monotonic(), path, origin)
        except win32api.error as exc:
            self.log_msg(f'커서 이동 중단: {exc}')

    def _cursor_frame(self, run_id, interval, duration, started, path, previous):
        if not self._eligible(run_id):
            return
        self._cursor_after_id = None
        now = time.monotonic()
        progress = min(1, (now - started) / duration)
        try:
            cancelled = (win32api.GetCursorPos() != previous or
                         any(win32api.GetAsyncKeyState(button) & 0x8000
                             for button in (win32con.VK_LBUTTON, win32con.VK_RBUTTON, win32con.VK_MBUTTON)))
            if not cancelled:
                position = cursor_position(path, progress)
                if position != previous:
                    win32api.SetCursorPos(position)
                previous = position
        except win32api.error as exc:
            self.log_msg(f'커서 이동 중단: {exc}')
            return
        if not cancelled and progress < 1:
            next_frame_ms = min(8, max(1, math.ceil((duration - (now - started)) * 1000)))
            self._cursor_after_id = self.root.after(next_frame_ms, self._cursor_frame, run_id,
                                                   interval, duration, started, path, previous)
        else:
            if not cancelled:
                self._cursor_move_index = (self._cursor_move_index + 1) % 4
            self._schedule_cursor(run_id, interval, duration, elapsed=now - started)

    def _schedule_click(self, delay_ms, run_id):
        if run_id != self._run_id:
            return
        delay_ms = max(1, round(delay_ms))
        self._click_due_at = time.monotonic() + delay_ms / 1000
        self._click_after_id = self.root.after(delay_ms, self._click_due, run_id)

    def _cancel_click(self):
        self._click_due_at = None
        if self._click_after_id is not None:
            self.root.after_cancel(self._click_after_id)
            self._click_after_id = None

    def _click_due(self, run_id):
        if not self._eligible(run_id):
            return
        self._click_after_id = None
        self._click_due_at = None
        try:
            position = self._click_position
            if position is None:
                position = win32api.GetCursorPos()
            if not target_point_matches(position, self.selected_hwnd, self.selected_pid):
                self.log_msg('클릭 건너뜀: 해당 위치의 창이 대상이 아니거나 가려짐/최소화/확인 실패')
            elif self._eligible(run_id) and click_at_cursor(position):
                self._click_position = position
                self.log_msg(f'저장 위치 {position}로 이동 후 좌클릭 전송')
            else:
                self.log_msg('클릭 건너뜀: 사용자 버튼 조작 또는 정지 상태')
        except Exception as exc:
            self._request_stop(run_id, '오류 정지', str(exc))
            return
        if self._eligible(run_id):
            interval = random_delay(self._click_interval_ms / 1000, self._click_spread)
            self._schedule_click(interval * 1000, run_id)

    def close_app(self):
        if self._closing:
            return
        self._save_settings()
        self._closing = True
        self._run_event.clear()
        self._run_id += 1
        self._cancel_click()
        self._cancel_cursor()
        self._stop_event.set()
        self._set_sleep_prevention(False)
        self.root.after_cancel(self._ui_after_id)
        self.root.withdraw()
        self.root.after(0, self._check_thread_done)

    def _check_thread_done(self):
        if self.thread.is_alive():
            self.root.after(10, self._check_thread_done)
        else:
            if self._error_handler is not None:
                self._error_handler.close()
            self.root.destroy()

    def _set_sleep_prevention(self, enabled):
        if enabled:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
        else:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)

    def _running(self, run_id):
        return (self._run_event.is_set() and not self._stop_event.is_set()
                and run_id == self._run_id)

    def _interruptible_sleep(self, duration, run_id):
        with self._state_lock:
            deadline = self._key_due if run_id == self._run_id and self._key_due is not None else time.monotonic() + duration
        while self._eligible(run_id):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            self._stop_event.wait(min(0.05, remaining))
        return False

    def search_target_windows(self):
        if self._run_event.is_set():
            return
        target = self.target_process.get().strip()
        self.selected_hwnd = None
        self.selected_pid = None
        self.window_listbox.delete(0, tk.END)
        self.selected_label.config(text='선택된 창: 없음', fg='gray')
        if not target:
            self.log_msg("❌ 실패: 대상 프로그램 이름을 입력하세요.")
            return
        self.selected_hwnd = None
        self.selected_pid = None
        self.selected_label.config(text="선택된 창: 없음", fg="gray")
        self.found_windows = matching_windows(target, self.log_msg)
        self.window_listbox.delete(0, tk.END)
        if not self.found_windows:
            self.log_msg(f"🔍 '{target}' 와 일치하는 창을 찾지 못했습니다.")
            return
        for hwnd, pid, title in self.found_windows:
            self.window_listbox.insert(tk.END, f"[PID:{pid}] {title}")
        self.window_listbox.selection_set(0)
        self.on_window_select(None)
        self.log_msg(f"🔍 {len(self.found_windows)}개 검색 · 가장 작은 PID 자동 선택")

    def on_window_select(self, event):
        if self._run_event.is_set():
            return
        selection = self.window_listbox.curselection()
        if not selection:
            return
        idx = selection[0]
        hwnd, pid, title = self.found_windows[idx]
        self.selected_hwnd = hwnd
        self.selected_pid = pid
        short_title = (title[:28] + "...") if len(title) > 31 else title
        self.selected_label.config(text=f"선택됨: [PID:{pid}] {short_title}", fg="green")
        self.log_msg(f"✅ 창 선택됨: [PID:{pid}] {title} (HWND:{hwnd})")

    def get_all_target_hwnds(self, root_hwnd):
        hwnds = [root_hwnd]
        def collect(hwnd, _):
            hwnds.append(hwnd)
            return True
        win32gui.EnumChildWindows(root_hwnd, collect, None)
        return hwnds

    def _check_key_target(self, hwnd, pid):
        if pid == os.getpid():
            raise RuntimeError('매크로 프로그램 자체에는 키를 전송할 수 없습니다.')
        if (not win32gui.IsWindow(hwnd)
                or win32process.GetWindowThreadProcessId(hwnd)[1] != pid):
            raise RuntimeError('선택된 창이 닫히거나 변경되었습니다. 다시 검색하세요.')

    def _hold_key(self, hwnd, pid, key, duration, run_id):
        vk_code = ord(key.upper())
        scan = win32api.MapVirtualKey(vk_code, 0)
        if not scan:
            raise RuntimeError(f'{key} 키의 스캔 코드를 확인할 수 없습니다.')
        down = INPUT(type=1, ki=KEYBDINPUT(wScan=scan, dwFlags=0x0008))
        up = INPUT(type=1, ki=KEYBDINPUT(wScan=scan, dwFlags=0x0008 | win32con.KEYEVENTF_KEYUP))
        size = ctypes.sizeof(INPUT)
        blocked_keys = (vk_code, win32con.VK_SHIFT, win32con.VK_CONTROL, win32con.VK_MENU,
                        win32con.VK_LWIN, win32con.VK_RWIN)
        deadline = None
        waiting = False

        def can_use_keyboard():
            return (win32gui.GetForegroundWindow() == hwnd
                    and not any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in blocked_keys))

        def wait_while_pressed(switch_route):
            nonlocal deadline
            if deadline is None:
                deadline = time.monotonic() + duration
            while self._eligible(run_id):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or switch_route():
                    return True
                self._stop_event.wait(min(.02, remaining))
            return False

        while self._eligible(run_id):
            if deadline is not None and time.monotonic() >= deadline:
                return True
            self._check_key_target(hwnd, pid)
            if can_use_keyboard():
                if not self._eligible(run_id):
                    return False
                if win32gui.GetForegroundWindow() != hwnd:
                    continue
                if user32.SendInput(1, ctypes.byref(down), size) != 1:
                    raise RuntimeError(f'{key} 홀딩 키 누름 전송 실패')
                try:
                    if not wait_while_pressed(lambda: win32gui.GetForegroundWindow() != hwnd):
                        return False
                finally:
                    if user32.SendInput(1, ctypes.byref(up), size) != 1:
                        if user32.SendInput(1, ctypes.byref(up), size) != 1:
                            message = f'{key} 홀딩 키 해제 실패 · 해당 키를 눌렀다 떼세요.'
                            self.log_msg(message)
                            raise RuntimeError(message)
            elif deadline is not None or win32gui.GetForegroundWindow() != hwnd:
                if not self._post_key(hwnd, pid, key, run_id,
                                      on_pressed=lambda: wait_while_pressed(can_use_keyboard)):
                    return False
            else:
                if not waiting:
                    self.log_msg(f'{key} 홀딩 대기 · 눌린 키를 떼세요.')
                    waiting = True
                self._stop_event.wait(.02)
        return False

    def force_send_key(self, hwnd, pid, key, run_id=None, hold_limit=None, hold_seconds=None):
        if hold_seconds is not None:
            return self._hold_key(hwnd, pid, key, hold_seconds, run_id)
        return self._post_key(hwnd, pid, key, run_id, hold_limit)

    def _post_key(self, hwnd, pid, key, run_id, hold_limit=None, on_pressed=None):
        self._check_key_target(hwnd, pid)
        vk_code = ord(key.upper())
        scan_code = win32api.MapVirtualKey(vk_code, 0)
        lparam_down = 1 | (scan_code << 16)
        lparam_up = lparam_down | (1 << 30) | (1 << 31)
        pressed = []
        try:
            for target in self.get_all_target_hwnds(hwnd):
                if win32process.GetWindowThreadProcessId(target)[1] == os.getpid():
                    continue
                if self._stop_event.is_set() or (run_id is not None and not self._eligible(run_id)):
                    return False
                win32api.PostMessage(target, win32con.WM_KEYDOWN, vk_code, lparam_down)
                pressed.append(target)
            if not pressed:
                return False
            if on_pressed is not None:
                return on_pressed()
            hold = random.uniform(0.03, 0.06)
            self._stop_event.wait(min(hold, hold_limit) if hold_limit is not None else hold)
        finally:
            # 종료 요청이 와도 누름을 보낸 창에는 해제를 보낸다.
            errors = []
            for target in pressed:
                try:
                    win32api.PostMessage(target, win32con.WM_KEYUP, vk_code, lparam_up)
                except win32api.error as exc:
                    errors.append(str(exc))
            if errors:
                raise RuntimeError("키 해제 메시지 전송 실패: " + "; ".join(errors))
        return True

    def _send_if_running(self, hwnd, pid, key, run_id, hold_limit=None, hold_seconds=None):
        with self._state_lock:
            if not self._eligible(run_id):
                return False
            self._next_key, self._key_due = key, None
        return self.force_send_key(hwnd, pid, key, run_id, hold_limit, hold_seconds)

    def _repeat_c(self, hwnd, pid, run_id, base, spread, extras, c_hold=None):
        if not self._eligible(run_id) or (not base and not extras):
            return
        schedules = (('C', base, c_hold), *extras)
        active = [index for index, (_, period, _) in enumerate(schedules) if period > 0]
        auxiliary = [index for index in active if index != 0]
        bonus = dict.fromkeys(auxiliary, 0.0)
        first = random.choice(active)
        started = time.monotonic()
        deadlines = {
            index: started if index == first else started + random_delay(schedules[index][1], spread)
            for index in active
        }
        idle_due = started + AUX_IDLE_SECONDS if auxiliary else math.inf
        pending = {}
        admissions_left = None

        def due_slots(cutoff):
            return sorted(
                (index for index, due in deadlines.items() if due <= cutoff),
                key=deadlines.__getitem__,
            )

        def choose_aux(candidates):
            if len(candidates) == 1:
                return candidates[0]
            weights = [schedules[index][1] + bonus[index] for index in candidates]
            winner = random.choices(candidates, weights=weights, k=1)[0]
            for index in candidates:
                if index != winner:
                    # Four seconds earns one point. Longer periods earn proportionally more.
                    bonus[index] += schedules[index][1] / 4
            return winner

        def advance(index, due, interval, cutoff):
            steps = max(1, math.floor((cutoff - due) / interval) + 1)
            deadlines[index] = max(due + steps * interval, math.nextafter(cutoff, math.inf))

        def defer_due(cutoff, just_sent=None):
            nonlocal admissions_left
            for index in due_slots(cutoff):
                interval = random_delay(schedules[index][1], spread)
                advance(index, deadlines[index], interval, cutoff)
                if not index or index == just_sent or index in pending:
                    continue
                if admissions_left is None:
                    admissions_left = random.randint(1, 3)
                if admissions_left:
                    pending[index] = interval
                    admissions_left -= 1

        slot = first
        queued_interval = None
        pulled_forward = False
        while self._eligible(run_id):
            key, period, hold = schedules[slot]
            started = time.monotonic()
            interval = random_delay(period, spread) if queued_interval is None else queued_interval
            if not self._send_if_running(
                hwnd, pid, key, run_id, hold_limit=interval / 2, hold_seconds=hold,
            ):
                return
            self._complete_cycle(run_id)
            if not self._eligible(run_id):
                return
            released = time.monotonic()
            if slot:
                bonus[slot] = 0.0
                idle_due = released + AUX_IDLE_SECONDS
            if queued_interval is None:
                anchor = started if slot == 0 or pulled_forward else deadlines[slot]
                advance(slot, anchor, interval, released)

            if hold is not None:
                pending.clear()
                admissions_left = None
                for index in due_slots(released):
                    advance(index, deadlines[index], random_delay(schedules[index][1], spread), released)
            else:
                defer_due(released, just_sent=slot)

            if pending:
                next_key = '보조 키' if len(pending) > 1 else schedules[next(iter(pending))][0]
                delay = random.uniform(0.1, 1.0)
            else:
                admissions_left = None
                next_slot = min(active, key=lambda index: (deadlines[index], index == 0))
                due_at = deadlines[next_slot]
                if idle_due <= due_at:
                    next_slot = min(auxiliary, key=deadlines.__getitem__)
                    due_at = idle_due
                next_key = schedules[next_slot][0]
                delay = max(0, due_at - time.monotonic())
            self._set_next_key(next_key, delay, run_id)
            if not self._interruptible_sleep(delay, run_id):
                return

            now = time.monotonic()
            pulled_forward = False
            if pending:
                # The admission limit applies to the whole batch, including arrivals during the gap.
                defer_due(now)
                slot = choose_aux(list(pending))
                queued_interval = pending.pop(slot)
            else:
                queued_interval = None
                ready = [index for index in due_slots(now) if index]
                if ready:
                    slot = choose_aux(ready)
                elif idle_due <= now:
                    nearest = min(deadlines[index] for index in auxiliary)
                    slot = choose_aux([index for index in auxiliary if deadlines[index] == nearest])
                    pulled_forward = True
                else:
                    slot = next_slot

    def macro_loop(self):
        while not self._stop_event.is_set():
            if not self._run_event.wait(timeout=.1):
                continue
            with self._state_lock:
                run_id = self._run_id
                hwnd, pid = self.selected_hwnd, self.selected_pid
                mode, timing = self._run_mode, self._timing
            try:
                if mode == 'off':
                    self._interruptible_sleep(.1, run_id)
                    continue
                if mode == 'c':
                    self._repeat_c(hwnd, pid, run_id, *timing)
                    continue
                f_to_g, g_to_f, spread = timing
                if not (f_to_g and g_to_f):
                    self._interruptible_sleep(.1, run_id)
                    continue
                while self._eligible(run_id):
                    if not self._send_if_running(hwnd, pid, 'F', run_id):
                        break
                    delay = random_delay(f_to_g, spread)
                    self._set_next_key('G', delay, run_id)
                    self.log_msg(f'F 전송 → {delay * 1000:.0f}ms 후 G')
                    if not self._interruptible_sleep(delay, run_id):
                        break
                    if not self._send_if_running(hwnd, pid, 'G', run_id):
                        break
                    self._complete_cycle(run_id)
                    if not self._eligible(run_id):
                        break
                    delay = random_delay(g_to_f, spread)
                    self._set_next_key('F', delay, run_id)
                    self.log_msg(f'G 전송 → {delay * 1000:.0f}ms 후 다음 F')
                    if not self._interruptible_sleep(delay, run_id):
                        break
            except Exception as exc:
                self._request_stop(run_id, '오류 정지', str(exc))


if __name__ == "__main__":
    if not is_admin():
        arguments = sys.argv[1:] if getattr(sys, 'frozen', False) else sys.argv
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, subprocess.list2cmdline(arguments), None, 1)
        if result <= 32:
            ctypes.windll.user32.MessageBoxW(None, "관리자 권한 실행이 취소되거나 실패했습니다.",
                                            "Desktop Utility", 0x10)
        sys.exit(0 if result > 32 else 1)
    root = tk.Tk()
    app = MacroApp(root)
    root.mainloop()
