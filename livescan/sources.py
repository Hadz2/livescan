"""Where frames come from. Screen capture is explicit: only the area the user picked is read."""
import ctypes
import sys
from pathlib import Path

import cv2
import numpy as np

WINDOWS = sys.platform == "win32"
FRAMES = Path(__file__).resolve().parent.parent / "evidence" / "frames"


class SourceError(Exception):
    pass


def dpi_aware():
    """Without this Windows reports scaled coordinates and every crop is offset."""
    if WINDOWS:
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per-monitor v2
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()


def _user32():
    from ctypes import wintypes as wt
    u = ctypes.windll.user32
    u.WindowFromPoint.argtypes, u.WindowFromPoint.restype = [wt.POINT], wt.HWND
    u.GetAncestor.argtypes, u.GetAncestor.restype = [wt.HWND, wt.UINT], wt.HWND
    for f in ("IsWindow", "IsIconic", "IsWindowVisible", "GetWindowTextLengthW"):
        getattr(u, f).argtypes = [wt.HWND]
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    return u, wt


def window_rect(hwnd):
    """Visible frame in physical pixels, without the invisible resize border."""
    u, wt = _user32()
    r = wt.RECT()
    d = ctypes.windll.dwmapi.DwmGetWindowAttribute
    d.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    if d(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def list_windows():
    if not WINDOWS:
        return []
    u, wt = _user32()
    out = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        n = u.GetWindowTextLengthW(hwnd)
        if n and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            x, y, w, h = window_rect(hwnd)
            if w >= 150 and h >= 250 and "LiveScan" not in buf.value and buf.value != "Program Manager":
                out.append({"id": int(hwnd), "title": buf.value, "size": [w, h]})
        return True

    u.EnumWindows(each, 0)
    return sorted(out, key=lambda r: "airserver" not in r["title"].lower())


def list_monitors():
    import mss
    with mss.mss() as s:
        return [{"id": i, "size": [m["width"], m["height"]]} for i, m in enumerate(s.monitors) if i]


class Screen:
    """A monitor, a rectangle on a monitor, or a window's area of the desktop."""
    live = True

    def __init__(self, monitor=1, rect=None, hwnd=None):
        self.monitor, self.rect, self.hwnd = monitor, rect, hwnd
        self.sct = None
        self.origin, self.owner = (0, 0), None
        self.label = "window" if hwnd else "rectangle" if rect else f"monitor{monitor}"

    def grab(self):
        import mss
        try:
            if self.sct is None:          # must be created on the thread that uses it
                self.sct = mss.mss()
            if self.hwnd:
                u, _ = _user32()
                if not u.IsWindow(self.hwnd) or u.IsIconic(self.hwnd):
                    raise SourceError("The mirror window was closed or minimised.")
                x, y, w, h = window_rect(self.hwnd)
            else:
                mons = self.sct.monitors
                if self.monitor >= len(mons):
                    raise SourceError("That monitor is no longer connected.")
                m = mons[self.monitor]
                x, y, w, h = m["left"], m["top"], m["width"], m["height"]
                if self.rect:
                    rx, ry, w, h = self.rect
                    x, y = x + rx, y + ry
            self.origin = (x, y)
            shot = self.sct.grab({"left": x, "top": y, "width": w, "height": h})
            return np.ascontiguousarray(np.asarray(shot)[:, :, :3])
        except SourceError:
            raise
        except Exception as e:
            self.sct = None
            raise SourceError(f"Windows did not return a picture ({type(e).__name__}). Is the PC locked?") from e

    def covered(self, box, trusted):
        """True when a different window sits on top of the phone area."""
        if not WINDOWS or box is None:
            return False
        u, wt = _user32()
        tops = []
        for fx, fy in ((.5, .5), (.2, .86), (.8, .86), (.86, .085), (.3, .72)):
            pt = wt.POINT(int(self.origin[0] + box[0] + box[2] * fx), int(self.origin[1] + box[1] + box[3] * fy))
            tops.append(u.GetAncestor(u.WindowFromPoint(pt), 2))
        if self.hwnd:
            return any(t != self.hwnd for t in tops)
        if trusted and self.owner is None:
            self.owner = tops[0]
        return self.owner is not None and any(t != self.owner for t in tops)


class Video:
    live = False
    label = "video"

    def __init__(self, path, step=0.25):
        self.cap = cv2.VideoCapture(str(path))
        if not self.cap.isOpened():
            raise SourceError("That video could not be opened. Try an MP4 file.")
        self.step = step
        self.total = (self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / (self.cap.get(cv2.CAP_PROP_FPS) or 30)

    def frames(self):
        nxt, n = 0.0, 0
        fps = self.cap.get(cv2.CAP_PROP_FPS) or 30
        while self.cap.grab():
            t = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 or n / fps
            n += 1
            if t + 1e-6 >= nxt:
                ok, frame = self.cap.retrieve()
                if ok:
                    nxt = t + self.step
                    yield t, frame
        self.cap.release()


class Replay:
    """Screenshots in filename order. Each is held to test duplicates, so its clock is artificial."""
    live = False
    label = "replay"

    def __init__(self, folder=FRAMES, hold=14, step=0.4):
        self.files = sorted(p for p in Path(folder).glob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
        if not self.files:
            raise SourceError("No screenshots found to replay.")
        self.hold, self.step = hold, step
        self.total = len(self.files) * hold * step

    def frames(self):
        n = 0
        for p in self.files:
            img = cv2.imread(str(p))
            if img is None:
                raise SourceError(f"{p.name} could not be read.")
            for _ in range(self.hold):
                yield n * self.step, img
                n += 1
