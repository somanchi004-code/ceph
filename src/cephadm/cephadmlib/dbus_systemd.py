# dbus_systemd.py - D-Bus interface to the systemd manager
#
# Provides a thin wrapper around the systemd1 D-Bus API so that cephadm can
# query and control host systemd units without invoking the 'systemctl' binary
# as a subprocess.  Using D-Bus instead of subprocess removes the need for
# --pid=host (process inspection) and avoids mounting the systemd namespace
# inside the container.
#
# The interface follows the systemd D-Bus API specification:
#   https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.systemd1.html
#
# Requires: python3-dbus (dbus-python)

import functools
import logging
from typing import Callable, Optional, Tuple

logger = logging.getLogger()

# D-Bus constants for the systemd1 manager object.
_SYSTEMD_BUS_NAME = 'org.freedesktop.systemd1'
_SYSTEMD_OBJECT_PATH = '/org/freedesktop/systemd1'
_MANAGER_IFACE = 'org.freedesktop.systemd1.Manager'
_UNIT_IFACE = 'org.freedesktop.systemd1.Unit'
_PROPS_IFACE = 'org.freedesktop.DBus.Properties'


@functools.lru_cache(maxsize=None)
def _get_bus_and_manager() -> Tuple[object, object]:  # type: ignore[return]
    """Return a cached (SystemBus, Manager proxy) pair for systemd1.

    The connection is established once and reused.  If the cached connection
    becomes stale (e.g. the bus daemon restarts), callers should catch
    dbus.DBusException, call ``_get_bus_and_manager.cache_clear()``, and
    retry — which forces a fresh connection to be established.

    Raises ImportError if python3-dbus is not installed, or dbus.DBusException
    on connection failure.
    """
    import dbus  # noqa: PLC0415 (imported on demand to keep the module importable without dbus)
    bus = dbus.SystemBus()
    systemd = bus.get_object(_SYSTEMD_BUS_NAME, _SYSTEMD_OBJECT_PATH)
    manager = dbus.Interface(systemd, dbus_interface=_MANAGER_IFACE)
    return bus, manager


def _call_with_retry(fn: Callable[[], object]) -> object:
    """Call *fn*, retrying once after clearing the connection cache.

    If the first attempt raises ``dbus.DBusException`` (e.g. stale connection),
    the cached ``(bus, manager)`` pair is discarded and the call is retried
    with a fresh connection.  A second failure propagates to the caller.

    **Contract**: *fn* must call ``_get_bus_and_manager()`` internally on each
    invocation so that the retry picks up the freshly-created connection after
    ``cache_clear()``.  Closures that capture a ``manager`` reference from an
    earlier call will not benefit from the retry.
    """
    import dbus  # noqa: PLC0415
    try:
        return fn()
    except dbus.exceptions.DBusException:
        _get_bus_and_manager.cache_clear()
        return fn()


def daemon_reload() -> None:
    """Equivalent to: systemctl daemon-reload"""
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.Reload()
    _call_with_retry(_do)


def start_unit(unit_name: str, mode: str = 'replace') -> None:
    """Equivalent to: systemctl start <unit_name>

    mode: job mode – 'replace' (default), 'fail', 'isolate', etc.
    """
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.StartUnit(unit_name, mode)
    _call_with_retry(_do)


def stop_unit(unit_name: str, mode: str = 'replace') -> None:
    """Equivalent to: systemctl stop <unit_name>"""
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.StopUnit(unit_name, mode)
    _call_with_retry(_do)


def restart_unit(unit_name: str, mode: str = 'replace') -> None:
    """Equivalent to: systemctl restart <unit_name>"""
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.RestartUnit(unit_name, mode)
    _call_with_retry(_do)


def enable_unit_file(unit_name: str) -> None:
    """Equivalent to: systemctl enable <unit_name>

    Enables the single unit file and calls daemon-reload so the new symlink is
    picked up.  The underlying D-Bus method accepts a list; this wrapper
    provides the common single-unit convenience.
    """
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.EnableUnitFiles([unit_name], False, True)
        manager.Reload()
    _call_with_retry(_do)


def disable_unit_file(unit_name: str) -> None:
    """Equivalent to: systemctl disable <unit_name>

    Disables the single unit file and calls daemon-reload.
    """
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.DisableUnitFiles([unit_name], False)
        manager.Reload()
    _call_with_retry(_do)


def reset_failed_unit(unit_name: str) -> None:
    """Equivalent to: systemctl reset-failed <unit_name>"""
    def _do() -> None:
        _bus, manager = _get_bus_and_manager()
        manager.ResetFailedUnit(unit_name)
    _call_with_retry(_do)


def is_active(unit_name: str) -> str:
    """Return the ActiveState property of the unit.

    Possible values: 'active', 'reloading', 'inactive', 'failed',
                     'activating', 'deactivating', 'maintenance'.

    Returns 'unknown' when the unit is not found or D-Bus is unavailable.

    Uses ``LoadUnit`` (rather than ``GetUnit``) so that units that are
    installed but currently stopped are loaded transiently and their state
    is returned as 'inactive' rather than 'unknown'.
    """
    import dbus  # noqa: PLC0415
    try:
        def _do() -> str:
            bus, manager = _get_bus_and_manager()
            # LoadUnit loads the unit into memory if needed (unlike GetUnit
            # which only works for already-loaded units).
            unit_path = manager.LoadUnit(unit_name)
            unit_obj = bus.get_object(_SYSTEMD_BUS_NAME, unit_path)
            props = dbus.Interface(unit_obj, dbus_interface=_PROPS_IFACE)
            return str(props.Get(_UNIT_IFACE, 'ActiveState'))
        return str(_call_with_retry(_do))
    except dbus.exceptions.DBusException:
        return 'unknown'


def is_enabled(unit_name: str) -> Optional[str]:
    """Return the UnitFileState for the unit file.

    Possible values: 'enabled', 'enabled-runtime', 'linked', 'linked-runtime',
                     'masked', 'masked-runtime', 'static', 'disabled', 'invalid'.

    Returns None when the unit file is not found or D-Bus is unavailable.
    """
    import dbus  # noqa: PLC0415
    try:
        def _do() -> str:
            _bus, manager = _get_bus_and_manager()
            return str(manager.GetUnitFileState(unit_name))
        return str(_call_with_retry(_do))
    except dbus.exceptions.DBusException:
        return None
