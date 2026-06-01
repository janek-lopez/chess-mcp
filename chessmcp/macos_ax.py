"""Self-contained macOS Accessibility (AX) layer for driving Chess.app.

This is the only place chess-mcp touches the OS. It wraps the pyobjc
``ApplicationServices`` C API into small functions that return plain Python
values (``None`` on error) plus a minimal ``AppSession`` that attaches to a
running application and exposes its window tree.

It is deliberately tiny — read attributes, walk the element tree, press
buttons, launch/attach to an app — which is all the chess layer needs. (It was
distilled from the more general ``uia`` package so this project stands alone
with no path dependency.)
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Any

from ApplicationServices import (
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    kAXChildrenAttribute,
    kAXDescriptionAttribute,
    kAXPressAction,
    kAXRoleAttribute,
    kAXTitleAttribute,
    kAXTrustedCheckOptionPrompt,
    kAXValueAttribute,
)
from AppKit import NSRunningApplication
from CoreFoundation import CFDictionaryCreate, kCFBooleanTrue

__all__ = [
    "ensure_ax_trusted",
    "host_process_label",
    "ax_attr",
    "ax_attr_with_err",
    "ax_press",
    "children",
    "walk",
    "AppSession",
    "AXUIElementPerformAction",
    "kAXChildrenAttribute",
    "kAXDescriptionAttribute",
    "kAXPressAction",
    "kAXRoleAttribute",
    "kAXTitleAttribute",
    "kAXValueAttribute",
]


# ---------- Permission ----------

def host_process_label() -> str:
    """Best-effort label for the process the user must enable in System Settings."""
    parts = [f"pid {os.getpid()}", f"executable {sys.executable}"]
    parent = os.environ.get("TERM_PROGRAM")
    if parent:
        parts.append(f"launched from {parent}")
    return " | ".join(parts)


def ensure_ax_trusted(*, prompt: bool = True) -> bool:
    """Return True if this process can use the AX API.

    If not, prints exact steps and returns False. With `prompt=True`, macOS
    shows its built-in Accessibility dialog on first call.
    """
    options = CFDictionaryCreate(
        None,
        [kAXTrustedCheckOptionPrompt],
        [kCFBooleanTrue if prompt else None],
        1,
        None,
        None,
    )
    if AXIsProcessTrustedWithOptions(options):
        return True
    print(
        "\n[ACCESSIBILITY PERMISSION REQUIRED]\n"
        "The process running this code is NOT trusted for Accessibility.\n"
        "Open: System Settings > Privacy & Security > Accessibility\n"
        "and toggle ON the app that launched this process, then fully quit\n"
        "and reopen it.\n"
        f"  this process: {host_process_label()}\n",
        file=sys.stderr,
    )
    return False


# ---------- AX attribute / action wrappers ----------

def ax_attr(el, name: str) -> Any:
    """Read an AX attribute, returning None instead of an (err, value) tuple."""
    err, value = AXUIElementCopyAttributeValue(el, name, None)
    if err != 0:
        return None
    return value


def ax_attr_with_err(el, name: str) -> tuple[int, Any]:
    err, value = AXUIElementCopyAttributeValue(el, name, None)
    return err, value


def ax_press(el) -> bool:
    """Perform the AXPress action; True on success."""
    return AXUIElementPerformAction(el, kAXPressAction) == 0


# ---------- App launch + attach ----------

def _launch_app(bundle_id: str) -> None:
    subprocess.run(["open", "-b", bundle_id], check=True)


def _find_pid_by_bundle_id(bundle_id: str, timeout: float = 5.0) -> int:
    # Process name inferred from bundle id (e.g. "com.apple.Chess" -> "Chess").
    # The pgrep fallback works even when NSRunningApplication can't see apps
    # across Mach bootstrap namespaces (e.g. from a subprocess of an Electron
    # app like Claude Code).
    process_name = bundle_id.rsplit(".", 1)[-1]
    deadline = time.time() + timeout
    while time.time() < deadline:
        apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)
        if apps:
            return int(apps[0].processIdentifier())
        try:
            r = subprocess.run(
                ["pgrep", "-x", process_name],
                capture_output=True, text=True, timeout=1.0,
            )
            if r.returncode == 0 and r.stdout.strip():
                return int(r.stdout.strip().splitlines()[0])
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"app {bundle_id} did not start within {timeout}s")


def _wait_for_main_window(app_el, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for child in children(app_el):
            if ax_attr(child, kAXRoleAttribute) == "AXWindow":
                return child
        time.sleep(0.1)
    raise RuntimeError("main window did not appear within timeout")


# ---------- Tree walking ----------

def children(el) -> list:
    return list(ax_attr(el, kAXChildrenAttribute) or [])


def walk(el):
    """Depth-first iterator over (element, depth)."""
    yield el, 0
    stack = [(c, 1) for c in reversed(children(el))]
    while stack:
        node, depth = stack.pop()
        yield node, depth
        for c in reversed(children(node)):
            stack.append((c, depth + 1))


# ---------- Application session ----------

class AppSession:
    """A handle on a running application, addressed by AX element tree.

    Bound to the *application* (by bundle id / pid), so ``windows()`` sees every
    open window — dialogs and sheets included. ``is_alive()`` lets callers
    detect the target process being quit or relaunched.
    """

    def __init__(self, bundle_id: str, pid: int, app_el):
        self.bundle_id = bundle_id
        self.pid = pid
        self.app_el = app_el

    @classmethod
    def launch(cls, bundle_id: str, *, timeout: float = 5.0) -> "AppSession":
        _launch_app(bundle_id)
        pid = _find_pid_by_bundle_id(bundle_id, timeout=timeout)
        app_el = AXUIElementCreateApplication(pid)
        _wait_for_main_window(app_el, timeout=timeout)  # readiness only
        return cls(bundle_id, pid, app_el)

    @classmethod
    def attach(cls, bundle_id: str, *, timeout: float = 5.0) -> "AppSession":
        pid = _find_pid_by_bundle_id(bundle_id, timeout=timeout)
        app_el = AXUIElementCreateApplication(pid)
        _wait_for_main_window(app_el, timeout=timeout)  # readiness only
        return cls(bundle_id, pid, app_el)

    @classmethod
    def connect(cls, bundle_id: str, *, launch: bool = True,
                timeout: float = 15.0) -> "AppSession":
        """Attach to a running app, or launch it if not running (and allowed)."""
        try:
            return cls.attach(bundle_id, timeout=3.0)
        except RuntimeError:
            if not launch:
                raise
            return cls.launch(bundle_id, timeout=timeout)

    def is_alive(self) -> bool:
        """True if the target process is still reachable over the AX API.

        Returns False once the app has quit (or relaunched under a new pid),
        so callers can reconnect instead of operating on a dead reference.
        """
        err, _ = ax_attr_with_err(self.app_el, kAXRoleAttribute)
        return err == 0

    def windows(self) -> list:
        """The target app's currently open windows (live, re-read each call)."""
        return [c for c in children(self.app_el)
                if ax_attr(c, kAXRoleAttribute) == "AXWindow"]
