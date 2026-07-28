# systemd.py - general systemd related types and funcs

import abc
import logging
import functools

from typing import Optional, Tuple, List

from .constants import DISABLED_SERVICES
from .context import CephadmContext
from .call_wrappers import call, CallVerbosity
from .listing import DaemonEntry, daemons_matching

logger = logging.getLogger()

# ---------------------------------------------------------------------------
# Backend ABC and implementations
# ---------------------------------------------------------------------------


class _SystemdBackend(abc.ABC):
    """Abstract interface for systemd operations."""

    @abc.abstractmethod
    def check_unit(self, ctx: CephadmContext, unit_name: str) -> Tuple[bool, str, bool]:
        """Return (enabled, state, installed) for the given unit."""

    @abc.abstractmethod
    def enable_service(self, ctx: CephadmContext, service_name: str) -> None:
        """Enable and start the service."""

    @abc.abstractmethod
    def terminate_service(self, ctx: CephadmContext, service_name: str) -> None:
        """Stop, reset-failed, and disable the service."""

    @abc.abstractmethod
    def start_unit(self, ctx: CephadmContext, unit_name: str) -> None:
        """Start the unit."""


class _SubprocessBackend(_SystemdBackend):
    """Systemd backend that shells out to the systemctl binary."""

    def _systemctl(
        self, ctx: CephadmContext, args: List[str]
    ) -> Tuple[str, str, int]:
        return call(ctx, ['systemctl'] + args, verbosity=CallVerbosity.QUIET)

    def _systemctl_debug(
        self, ctx: CephadmContext, args: List[str]
    ) -> Tuple[str, str, int]:
        return call(ctx, ['systemctl'] + args, verbosity=CallVerbosity.DEBUG)

    def check_unit(
        self, ctx: CephadmContext, unit_name: str
    ) -> Tuple[bool, str, bool]:
        enabled = False
        installed = False
        try:
            out, err, code = self._systemctl(ctx, ['is-enabled', unit_name])
            if code == 0:
                enabled = True
                installed = True
            elif 'disabled' in out:
                installed = True
        except Exception as e:
            logger.warning('unable to run systemctl: %s' % e)

        state = 'unknown'
        try:
            out, err, code = self._systemctl(ctx, ['is-active', unit_name])
            out = out.strip()
            if out in ['active']:
                state = 'running'
            elif out in ['inactive']:
                state = 'stopped'
            elif out in ['failed', 'auto-restart']:
                state = 'error'
        except Exception as e:
            logger.warning('unable to run systemctl: %s' % e)
        return (enabled, state, installed)

    def enable_service(
        self, ctx: CephadmContext, service_name: str
    ) -> None:
        self._systemctl_debug(ctx, ['enable', '--now', service_name])

    def terminate_service(
        self, ctx: CephadmContext, service_name: str
    ) -> None:
        self._systemctl_debug(ctx, ['stop', service_name])
        self._systemctl_debug(ctx, ['reset-failed', service_name])
        self._systemctl_debug(ctx, ['disable', service_name])

    def start_unit(self, ctx: CephadmContext, unit_name: str) -> None:
        out, err, code = self._systemctl_debug(ctx, ['start', unit_name])
        if code:
            logger.warning(
                'Failed to start %s: %s', unit_name, err
            )
        else:
            logger.info('Started %s', unit_name)


class _DbusBackend(_SystemdBackend):
    """Systemd backend that communicates via D-Bus (python3-dbus)."""

    def check_unit(
        self, ctx: CephadmContext, unit_name: str
    ) -> Tuple[bool, str, bool]:
        from . import dbus_systemd  # noqa: PLC0415

        mgr = dbus_systemd.get_manager()

        enabled = False
        installed = False
        try:
            unit_file_state = mgr.is_enabled(unit_name)
            if unit_file_state is not None:
                installed = True
                if unit_file_state in ('enabled', 'enabled-runtime', 'static'):
                    enabled = True
        except Exception as e:
            logger.warning('D-Bus is-enabled query failed for %s: %s', unit_name, e)

        state = 'unknown'
        try:
            active_state = mgr.is_active(unit_name)
            if active_state == 'active':
                state = 'running'
            elif active_state == 'inactive':
                state = 'stopped'
            elif active_state in ('failed', 'maintenance'):
                state = 'error'
        except Exception as e:
            logger.warning('D-Bus is-active query failed for %s: %s', unit_name, e)

        return (enabled, state, installed)

    def enable_service(
        self, ctx: CephadmContext, service_name: str
    ) -> None:
        from . import dbus_systemd  # noqa: PLC0415

        mgr = dbus_systemd.get_manager()
        try:
            mgr.enable_unit_file(service_name)
        except Exception as e:
            logger.warning('D-Bus enable failed for %s: %s', service_name, e)
            return
        try:
            mgr.start_unit(service_name)
        except Exception as e:
            logger.warning('D-Bus start failed for %s: %s', service_name, e)

    def terminate_service(
        self, ctx: CephadmContext, service_name: str
    ) -> None:
        from . import dbus_systemd  # noqa: PLC0415

        mgr = dbus_systemd.get_manager()
        for op, method in [
            ('stop', mgr.stop_unit),
            ('reset-failed', mgr.reset_failed_unit),
            ('disable', mgr.disable_unit_file),
        ]:
            try:
                method(service_name)
            except Exception as e:
                logger.warning('D-Bus %s failed for %s: %s', op, service_name, e)

    def start_unit(self, ctx: CephadmContext, unit_name: str) -> None:
        from . import dbus_systemd  # noqa: PLC0415

        mgr = dbus_systemd.get_manager()
        try:
            mgr.start_unit(unit_name)
            logger.info('Started %s', unit_name)
        except Exception as e:
            logger.warning('Failed to start %s: %s', unit_name, e)


# ---------------------------------------------------------------------------
# Backend selection (once at import/startup)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _get_backend() -> _SystemdBackend:
    """Return the D-Bus backend if available, otherwise subprocess."""
    try:
        import dbus  # noqa: PLC0415
        dbus.SystemBus()
        return _DbusBackend()
    except Exception:
        return _SubprocessBackend()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def check_unit(ctx: CephadmContext, unit_name: str) -> Tuple[bool, str, bool]:
    """Return (enabled, state, installed) for the given systemd unit."""
    return _get_backend().check_unit(ctx, unit_name)


def check_units(ctx: CephadmContext, units: List[str]) -> bool:
    for u in units:
        (enabled, state, installed) = check_unit(ctx, u)
        if enabled and state == 'running':
            logger.info('Unit %s is enabled and running' % u)
            return True
        if installed:
            logger.info('Enabling unit %s' % u)
            enable_service(ctx, u)
    return False


def terminate_service(ctx: CephadmContext, service_name: str) -> None:
    _get_backend().terminate_service(ctx, service_name)


def enable_service(ctx: CephadmContext, service_name: str) -> None:
    """Start and enable the service (typically using systemd)."""
    _get_backend().enable_service(ctx, service_name)


def start_disabled_services_after_maintenance_exit(
    ctx: CephadmContext,
) -> None:
    """Start nfs/keepalived units after host-maintenance exit."""
    if not ctx.fsid:
        return
    backend = _get_backend()
    for daemon_type in DISABLED_SERVICES:
        for entry in daemons_matching(
            ctx, fsid=ctx.fsid, daemon_type=daemon_type
        ):
            if isinstance(entry, DaemonEntry):
                unit = entry.identity.unit_name
            else:
                unit = entry.status['systemd_unit']
            backend.start_unit(ctx, unit)
