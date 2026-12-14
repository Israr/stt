"""Native macOS shortcut and paste support for the push-to-talk client."""

import ctypes as ct
import os
import subprocess


HOTKEY = "Control+Shift+Space"


class EventTypeSpec(ct.Structure):
    _fields_ = [("event_class", ct.c_uint32), ("kind", ct.c_uint32)]


class EventHotKeyID(ct.Structure):
    _fields_ = [("signature", ct.c_uint32), ("id", ct.c_uint32)]


class ProcessSerialNumber(ct.Structure):
    _fields_ = [("high", ct.c_uint32), ("low", ct.c_uint32)]


def _framework(name):
    return ct.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")


def _bind(library, name, result, *args):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = args
    return function


class GlobalHotkey:
    def __init__(self):
        carbon = _framework("Carbon")
        self.ref = ct.c_void_p()
        self.pressed, released = 5, 6  # kEventHotKeyPressed, kEventHotKeyReleased
        keyboard = int.from_bytes(b"keyb", "big")
        self.events = (EventTypeSpec * 2)(
            EventTypeSpec(keyboard, self.pressed), EventTypeSpec(keyboard, released)
        )
        self.receive = _bind(carbon, "ReceiveNextEvent", ct.c_int32, ct.c_ulong,
                             ct.POINTER(EventTypeSpec), ct.c_double, ct.c_ubyte,
                             ct.POINTER(ct.c_void_p))
        self.kind = _bind(carbon, "GetEventKind", ct.c_uint32, ct.c_void_p)
        self.release = _bind(carbon, "ReleaseEvent", None, ct.c_void_p)
        self.unregister = _bind(carbon, "UnregisterEventHotKey", ct.c_int32, ct.c_void_p)
        target = _bind(carbon, "GetApplicationEventTarget", ct.c_void_p)
        register = _bind(carbon, "RegisterEventHotKey", ct.c_int32, ct.c_uint32,
                         ct.c_uint32, EventHotKeyID, ct.c_void_p, ct.c_uint32,
                         ct.POINTER(ct.c_void_p))

        space = 0x31  # kVK_Space
        control_shift = (1 << 12) | (1 << 9)
        exclusive = 1  # kEventHotKeyExclusive
        hotkey_id = EventHotKeyID(int.from_bytes(b"stt!", "big"), 1)
        status = register(space, control_shift, hotkey_id, target(), exclusive, ct.byref(self.ref))
        if status == -9878:  # eventHotKeyExistsErr
            raise RuntimeError(f"{HOTKEY} is already registered by another app")
        if status:
            raise RuntimeError(f"could not register {HOTKEY} (macOS status {status}). "
                               "Run ptt from a terminal in your macOS desktop session.")

    def poll(self):
        """Return True on press, False on release, or None on timeout."""
        event = ct.c_void_p()
        status = self.receive(len(self.events), self.events, 0.05, True, ct.byref(event))
        if status == -9875:  # eventLoopTimedOutErr
            return None
        if status:
            raise RuntimeError(f"could not read shortcut events (macOS status {status})")
        try:
            return self.kind(event) == self.pressed
        finally:
            self.release(event)

    def close(self):
        self.unregister(self.ref)


class PasteTarget:
    def __init__(self):
        carbon = _framework("Carbon")
        quartz = _framework("CoreGraphics")
        foundation = _framework("CoreFoundation")
        self.front_process = _bind(carbon, "GetFrontProcess", ct.c_int32,
                                   ct.POINTER(ProcessSerialNumber))
        self.process_pid = _bind(carbon, "GetProcessPID", ct.c_int32,
                                 ct.POINTER(ProcessSerialNumber), ct.POINTER(ct.c_int))
        self.has_permission = _bind(quartz, "CGPreflightPostEventAccess", ct.c_bool)
        self.key_event = _bind(quartz, "CGEventCreateKeyboardEvent", ct.c_void_p,
                               ct.c_void_p, ct.c_uint16, ct.c_bool)
        self.set_flags = _bind(quartz, "CGEventSetFlags", None, ct.c_void_p, ct.c_uint64)
        self.post = _bind(quartz, "CGEventPostToPid", None, ct.c_int, ct.c_void_p)
        self.release = _bind(foundation, "CFRelease", None, ct.c_void_p)

    def front_pid(self):
        process = ProcessSerialNumber()
        pid = ct.c_int()
        if self.front_process(ct.byref(process)) == 0 and self.process_pid(
            ct.byref(process), ct.byref(pid)
        ) == 0:
            return pid.value
        return None

    def copy_and_paste(self, text, pid):
        subprocess.run(["/usr/bin/pbcopy"], input=text.encode("utf-8"), check=True,
                       env={**os.environ, "LC_ALL": "en_US.UTF-8"})
        if not pid or not self.has_permission() or self.front_pid() != pid:
            return False

        key_v = 0x09  # kVK_ANSI_V
        command = 1 << 20  # kCGEventFlagMaskCommand
        down = self.key_event(None, key_v, True)
        up = self.key_event(None, key_v, False)
        try:
            if not down or not up:
                return False
            self.set_flags(down, command)
            self.set_flags(up, command)
            self.post(pid, down)
            self.post(pid, up)
            return True
        finally:
            if down:
                self.release(down)
            if up:
                self.release(up)
