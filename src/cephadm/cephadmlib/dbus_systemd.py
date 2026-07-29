"""D-Bus interface to the org.freedesktop.systemd1 manager."""

import functools
import logging
from typing import Callable, Optional, TypeVar

logger = logging.getLogger()

# python3-dbus (dbus-python) is an optional runtime dependency.
# All code that uses the `dbus` name is guarded via SystemdManager.get(),
# which raises ImportError early when the package is absent.
try:
    import dbus
    import dbus.exceptions
    _DBUS_AVAILABLE = True
except ImportError:
    _DBUS_AVAILABLE = False

_SYSTEMD_BUS_NAME = 'org.freedesktop.systemd1'
_SYSTEMD_OBJECT_PATH = '/org/freedesktop/systemd1'
_MANAGER_IFACE = 'org.freedesktop.systemd1.Manager'
_UNIT_IFACE = 'org.freedesktop.systemd1.Unit'
_PROPS_IFACE = 'org.freedesktop.DBus.Properties'

_DISCONNECTED_ERROR = 'org.freedesktop.DBus.Error.Disconnected'

_R = TypeVar('_R')


def retry_connection(fn: Callable[..., _R]) -> Callable[..., _R]:
    """Reconnect and retry once if the D-Bus transport is disconnected."""
    @functools.wraps(fn)
    def wrapper(self: 'SystemdManager', *args: object, **kwargs: object) -> _R:
        try:
            return fn(self, *args, **kwargs)
        except Exception as exc:
            # Only reconnect for transport-level disconnections, not for
            # application-level errors like NoSuchUnit.
            dbus_name = getattr(exc, 'get_dbus_name', lambda: '')()
            if dbus_name != _DISCONNECTED_ERROR:
                raise
            self._connect()
            return fn(self, *args, **kwargs)
    return wrapper  # type: ignore[return-value]


class SystemdManager:
    """Singleton gateway to the org.freedesktop.systemd1 D-Bus service."""

    _instance: Optional['SystemdManager'] = None

    def __init__(self) -> None:
        self._connect()

    @classmethod
    def get(cls) -> 'SystemdManager':
        if not _DBUS_AVAILABLE:
            raise ImportError(
                'python3-dbus is required for D-Bus systemd integration'
            )
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _connect(self) -> None:
        self._bus = dbus.SystemBus()  # type: ignore[name-defined]
        systemd_obj = self._bus.get_object(_SYSTEMD_BUS_NAME, _SYSTEMD_OBJECT_PATH)
        self._manager = dbus.Interface(systemd_obj, dbus_interface=_MANAGER_IFACE)  # type: ignore[name-defined]

    @retry_connection
    def daemon_reload(self) -> None:
        self._manager.Reload()

    @retry_connection
    def start_unit(self, unit_name: str, mode: str = 'replace') -> None:
        self._manager.StartUnit(unit_name, mode)

    @retry_connection
    def stop_unit(self, unit_name: str, mode: str = 'replace') -> None:
        self._manager.StopUnit(unit_name, mode)

    @retry_connection
    def restart_unit(self, unit_name: str, mode: str = 'replace') -> None:
        self._manager.RestartUnit(unit_name, mode)

    @retry_connection
    def reset_failed_unit(self, unit_name: str) -> None:
        self._manager.ResetFailedUnit(unit_name)

    @retry_connection
    def enable_unit_file(self, unit_name: str) -> None:
        self._manager.EnableUnitFiles([unit_name], False, True)
        self._manager.Reload()

    @retry_connection
    def disable_unit_file(self, unit_name: str) -> None:
        self._manager.DisableUnitFiles([unit_name], False)
        self._manager.Reload()

    @retry_connection
    def is_active(self, unit_name: str) -> str:
        """Return the ActiveState for *unit_name* using LoadUnit so stopped units return 'inactive'."""
        unit_path = self._manager.LoadUnit(unit_name)
        unit_obj = self._bus.get_object(_SYSTEMD_BUS_NAME, unit_path)
        props = dbus.Interface(unit_obj, dbus_interface=_PROPS_IFACE)  # type: ignore[name-defined]
        return str(props.Get(_UNIT_IFACE, 'ActiveState'))

    @retry_connection
    def is_enabled(self, unit_name: str) -> Optional[str]:
        """Return the UnitFileState for *unit_name*, or None if the unit file does not exist."""
        try:
            return str(self._manager.GetUnitFileState(unit_name))
        except Exception as exc:
            name = getattr(exc, 'get_dbus_name', lambda: '')()
            if name in (
                'org.freedesktop.systemd1.NoSuchUnit',
                'org.freedesktop.DBus.Error.FileNotFound',
            ):
                return None
            raise
