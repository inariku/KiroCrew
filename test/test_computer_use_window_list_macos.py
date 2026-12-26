"""Window listing on macOS: ``apps_macos.list_windows`` and the dispatcher over it.

The cases pinned below: every layer-0 window of the resolved process is listed, an
app-modal dialog first; the driver returns them, and a failure in the enumeration is
its guard's refusal; and a browser showing Kiro Crew's own dashboard in any window
lists none, while a window that only mentions the bot's name is listed.

Zero native calls: ``macos_ffi`` is monkeypatched.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from computer_use_window_list_helpers import DASHBOARD_TITLES, route_through
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import apps_macos, enable_state, macos_driver, macos_ffi
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_LIST_WINDOWS,
    UNLISTED_WINDOWS_NOTE,
    AppRef,
)


def _mac_win(window_id: int, pid: int, title: str, bounds=(0.0, 0.0, 800.0, 600.0)):
    return macos_ffi.WindowInfo(
        window_id=window_id, pid=pid, owner_name="Notes", title=title, layer=0, bounds=bounds
    )


@pytest.fixture
def mac_windows(monkeypatch: pytest.MonkeyPatch):
    """A Notes process with a 66x20 helper in front of its main window."""
    windows = [
        _mac_win(71, 500, "Window", bounds=(10.0, 10.0, 66.0, 20.0)),
        _mac_win(72, 500, "All on My Mac", bounds=(0.0, 25.0, 1200.0, 800.0)),
        _mac_win(80, 501, "Other app"),
        macos_ffi.WindowInfo(
            window_id=90, pid=500, owner_name="Notes", title="menu", layer=25, bounds=None
        ),
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    return windows


_NOTES = AppRef(name="Notes", pid=500, bundle_id="com.apple.Notes", window_id=71)


def test_macos_lists_every_layer_zero_window_of_the_process(mac_windows):
    listed = apps_macos.list_windows(_NOTES)
    assert [w.window_id for w in listed] == [71, 72]
    assert listed[0].bounds == (10.0, 10.0, 66.0, 20.0)


def test_macos_lists_no_window_for_a_ref_with_no_process(mac_windows):
    """A ref with no pid names no process, so no window of the window list is its,
    even one the window server reports with pid 0."""
    mac_windows.append(
        macos_ffi.WindowInfo(window_id=96, pid=0, owner_name="", title="stray", layer=0)
    )
    assert apps_macos.list_windows(replace(_NOTES, pid=0)) == ()


def test_macos_lists_an_app_modal_dialog_first(mac_windows, monkeypatch: pytest.MonkeyPatch):
    """An app-modal alert sits on the modal-panel layer over the document, which takes
    no input while it shows. ``list_apps`` keeps it as the app's window, so the listing
    shows it too, in front; a modal panel of a process with no layer-0 window (one
    another process draws for the app) is listed for nobody."""
    alert = macos_ffi.WindowInfo(
        window_id=70,
        pid=500,
        owner_name="Notes",
        title="",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=(300.0, 200.0, 420.0, 160.0),
        alpha=1.0,
    )
    service_panel = replace(alert, window_id=95, pid=502, owner_name="Open and Save Panel")
    mac_windows[:0] = [alert, service_panel]
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    assert [w.window_id for w in apps_macos.list_windows(_NOTES)] == [70, 71, 72]
    assert apps_macos.list_windows(replace(_NOTES, pid=502)) == ()
    assert [app.window_id for app in apps_macos.list_apps() if app.pid == 500] == [70]


@pytest.mark.parametrize("dialog_read", [True, False])
def test_macos_lists_no_window_whose_title_it_could_not_read(mac_windows, dialog_read: bool):
    """A title macOS withheld reads as "", which is unknown, not untitled, and the
    target policy judges a listed window by its title, so that window is not listed.
    A window whose name reads back "" is, an untitled app-modal dialog included."""
    dialog = macos_ffi.WindowInfo(
        window_id=70,
        pid=500,
        owner_name="Notes",
        title="",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=(300.0, 200.0, 420.0, 160.0),
        alpha=1.0,
        title_read=dialog_read,
    )
    mac_windows[1] = replace(mac_windows[1], title="", title_read=False)
    mac_windows[:0] = [dialog]
    mac_windows.append(_mac_win(73, 500, ""))
    listed = [w.window_id for w in apps_macos.list_windows(_NOTES)]
    assert listed == ([70] if dialog_read else []) + [71, 73]
    mac_windows[:] = [replace(w, title="", title_read=False) for w in mac_windows]
    assert apps_macos.list_windows(_NOTES) == ()


def test_the_macos_driver_returns_the_process_windows(mac_windows):
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [71, 72]


def test_a_macos_enumeration_failure_is_the_driver_guards_refusal(monkeypatch):
    """The enumeration runs inside the driver's guard, so a failure in it is a refusal
    in the guard's wording, not an exception out of the driver."""

    def broken(app: AppRef):
        raise RuntimeError("window server gone")

    monkeypatch.setattr(apps_macos, "list_windows", broken)
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert (result.ok, result.text) == (False, "list_windows failed unexpectedly (RuntimeError)")


def _mac_browser(monkeypatch: pytest.MonkeyPatch, *titles: "str | None") -> None:
    """Browser windows 300, 301, ... front to back; ``None`` is a title not read."""
    windows = [
        macos_ffi.WindowInfo(
            window_id=300 + i,
            pid=600,
            owner_name="Google Chrome",
            title=title or "",
            layer=0,
            bounds=(0.0, 0.0, 800.0, 600.0),
            title_read=title is not None,
        )
        for i, title in enumerate(titles)
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())


@pytest.mark.parametrize("dashboard", DASHBOARD_TITLES)
@pytest.mark.parametrize("front", [True, False])
def test_macos_a_browser_showing_the_dashboard_lists_no_window(
    keystone: Path, fake_backend, monkeypatch, dashboard: str, front: bool
):
    """macOS delivers input per process, so a browser with the dashboard in any window
    is refused as a whole: in front, or behind an ordinary window of the same browser."""
    _enable(keystone)
    listed = route_through(monkeypatch, fake_backend, apps_macos)
    titles = (dashboard, "Hacker News") if front else ("Hacker News", dashboard)
    _mac_browser(monkeypatch, *titles)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert out.startswith(ERROR_PREFIX), out
    assert listed == []


def test_macos_a_window_that_only_mentions_the_bot_name_is_listed(
    keystone: Path, fake_backend, monkeypatch
):
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Atlas notes", "Jira — Atlassian - Google Chrome")
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" in out and "window_id 301" in out


@pytest.mark.parametrize("others", [("Hacker News",), ()])
def test_macos_a_dashboard_window_whose_title_was_not_read_is_not_listed(
    keystone: Path, fake_backend, monkeypatch, others: "tuple[str, ...]"
):
    """The dashboard's window with its title withheld would pass the per-window check
    as untitled, so it is not listed, and the reply says in general terms that such
    windows never are, with no count; an app whose every title was withheld lists none."""
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, None, *others)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" not in out and "(untitled)" not in out
    assert ("window_id 301" in out) == bool(others)
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE) and "title could not be read" in out
