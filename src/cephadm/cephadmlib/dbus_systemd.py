# dbus_systemd.py - D-Bus interface to the systemd manager
#
# Provides a class-based wrapper around the systemd1 D-Bus API so that
# cephadm can query and control host systemd units without invoking the
# 'systemctl' binary as a subprocess.  Using D-Bus instead of subprocess
# removes the need for --pid=host and avoids mounting the systemd namespace
# inside the container.
#
# The interface follows the systemd D-Bus API specification:
#   https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.systemd1.html
#
# Requires: python3-dbus (dbus-python)

import functools
import logging
from typing import Any, Callable, Optional, TypeVar

logger = logging.getLogger()

# D-Bus constants for the systemd1 manager object.
_SYSTEMD_BUS_NAME = 'org.freedesktop.systemd1'
_SYSTEMD_OBJECT_PATH = '/org/freedesktop/systemd1'
_MANAGER_IFACE = 'org.freedesktop.systemd1.Manager'
_UNIT_IFACE = 'org.freedesktop.systemd1.Unit'
_PROPS_IFACE = 'org.freedesktop.DBus.Properties'

_F = TypeVar('_F', bound=Callable[..., Any])


def _dbus_method(fn: _F) -> _F:
    """Decorator that retries a SystemdManager method once on a stale connection.

    If the decorated method raises ``dbus.DBusException`` on the first call,
    the shared connection is reset and the method is retried.  A second
    failure propagates to the caller unchanged.
    """
    @functools.wraps(fn)
    def wrapper(self: 'SystemdManager', *args: Any, **kwargs: Any) -> Any:
        import dbus  # noqa: PLC0415
        try:
            return fn(self, *args, **kwargs)
        except dbus.exceptions.DBusException:
            self._reconnect()
            return fn(self, *args, **kwargs)
    return wrapper  # type: ignore[return-value]


class SystemdManager:
    """Singleton gateway to the org.freedesktop.systemd1 D-Bus service.

    Use the module-level :func:`get_manager` factory to obtain the shared
    instance; do not instantiate this class directly.

    All public methods map directly to the corresponding systemd Manager or
    Unit D-Bus methods.  Each call retries once on a stale connection via the
    ``@_dbus_method`` decorator.
    """

    def __init__(self) -> None:
        self._connect()

    def _connect(self) -> None:
        import dbus  # noqa: PLC0415
        self._bus = dbus.SystemBus()
        systemd_obj = self._bus.get_object(_SYSTEMD_BUS_NAME, _SYSTEMD_OBJECT_PATH)
        self._manager = dbus.Interface(systemd_obj, dbus_interface=_MANAGER_IFACE)

    def _reconnect(self) -> None:
        logger.debug('D-Bus connection stale; reconnecting to systemd1')
        self._connect()

    # ------------------------------------------------------------------
    # Manager-level operations
    # ------------------------------------------------------------------

    @_dbus_method
    def daemon_reload(self) -> None:
        """Equivalent to: systemctl daemon-reload"""
        self._manager.Reload()

    # ------------------------------------------------------------------
    # Unit lifecycle operations
    # ------------------------------------------------------------------

    @_dbus_method
    def start_unit(self, unit_name: str, mode: str = 'replace') -> None:
        """Equivalent to: systemctl start <unit_name>"""
        self._manager.StartUnit(unit_name, mode)

    @_dbus_method
    def stop_unit(self, unit_name: str, mode: str = 'replace') -> None:
        """Equivalent to: systemctl stop <unit_name>"""
        self._manager.StopUnit(unit_name, mode)

    @_dbus_method
    def restart_unit(self, unit_name: str, mode: str = 'replace') -> None:
        """Equivalent to: systemctl restart <unit_name>"""
        self._manager.RestartUnit(unit_name, mode)

    @_dbus_method
    def reset_failed_unit(self, unit_name: str) -> None:
        """Equivalent to: systemctl reset-failed <unit_name>"""
        self._manager.ResetFailedUnit(unit_name)

    # ------------------------------------------------------------------
    # Unit file enablement
    # ------------------------------------------------------------------

    @_dbus_method
    def enable_unit_file(self, unit_name: str) -> None:
        """Equivalent to: systemctl enable <unit_name>"""
        self._manager.EnableUnitFiles([unit_name], False, True)
        self._manager.Reload()

    @_dbus_method
    def disable_unit_file(self, unit_name: str) -> None:
        """Equivalent to: systemctl disable <unit_name>"""
        self._manager.DisableUnitFiles([unit_name], False)
        self._manager.Reload()

    # ------------------------------------------------------------------
    # Unit state queries
    # ------------------------------------------------------------------

    @_dbus_method
    def is_active(self, unit_name: str) -> str:
        """Return the ActiveState for *unit_name*.

        Uses ``LoadUnit`` so that stopped-but-installed units return
        'inactive' rather than raising a DBusException.
        """
        import dbus  # noqa: PLC0415
        unit_path = self._manager.LoadUnit(unit_name)
        unit_obj = self._bus.get_object(_SYSTEMD_BUS_NAME, unit_path)
        props = dbus.Interface(unit_obj, dbus_interface=_PROPS_IFACE)
        return str(props.Get(_UNIT_IFACE, 'ActiveState'))

    @_dbus_method
    def is_enabled(self, unit_name: str) -> Optional[str]:
        """Return the UnitFileState for *unit_name*, or None if not found.

        ``GetUnitFileState`` raises ``org.freedesktop.systemd1.NoSuchUnit``
        when the unit file does not exist.  That error is treated as "not
        installed" and returns None.  Any other DBusException (stale
        connection, etc.) propagates so the ``@_dbus_method`` decorator can
        retry.
        """
        import dbus  # noqa: PLC0415
        try:
            return str(self._manager.GetUnitFileState(unit_name))
        except dbus.exceptions.DBusException as exc:
            if 'NoSuchUnit' in str(exc) or 'org.freedesktop.DBus.Error.FileNotFound' in str(exc):
                return None
            raise


# ---------------------------------------------------------------------------
# Module-level singleton factory
# ---------------------------------------------------------------------------

_manager_instance: Optional[SystemdManager] = None


def get_manager() -> SystemdManager:
    """Return the process-wide :class:`SystemdManager` singleton.

    The instance is created on the first call and reused thereafter.
    Raises ``ImportError`` if python3-dbus is not installed, or
    ``dbus.DBusException`` if the system bus is unreachable.
    """
    global _manager_instance
    if _manager_instance is None:
        _manager_instance = SystemdManager()
    return _manager_instance
