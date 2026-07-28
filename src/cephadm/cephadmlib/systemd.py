# systemd.py - general systemd related types and funcs

import logging
import functools

from typing import Tuple, List

from .constants import DISABLED_SERVICES
from .context import CephadmContext
from .call_wrappers import call, CallVerbosity
from .listing import DaemonEntry, daemons_matching

logger = logging.getLogger()

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def _dbus_available() -> bool:
    """Return True when python3-dbus is importable and the system bus is up.

    The result is cached for the lifetime of the process; the probe is only
    performed once regardless of how many times the function is called.
    """
    try:
        import dbus  # noqa: PLC0415
        dbus.SystemBus()
        return True
    except Exception:
        return False


def _systemctl(ctx: CephadmContext, args: List[str]) -> Tuple[str, str, int]:
    """Run a systemctl command via subprocess (legacy fallback)."""
    return call(ctx, ['systemctl'] + args, verbosity=CallVerbosity.QUIET)


def _systemctl_debug(ctx: CephadmContext, args: List[str]) -> Tuple[str, str, int]:
    return call(ctx, ['systemctl'] + args, verbosity=CallVerbosity.DEBUG)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_unit(ctx: CephadmContext, unit_name: str) -> Tuple[bool, str, bool]:
    """Return (enabled, state, installed) for the given systemd unit.

    Prefers the D-Bus interface (no subprocess / no --pid=host required).
    Falls back to 'systemctl' when python3-dbus is unavailable.
    """
    if _dbus_available():
        return _check_unit_dbus(unit_name)
    return _check_unit_subprocess(ctx, unit_name)


def _check_unit_dbus(unit_name: str) -> Tuple[bool, str, bool]:
    from . import dbus_systemd  # noqa: PLC0415

    enabled = False
    installed = False
    try:
        unit_file_state = dbus_systemd.is_enabled(unit_name)
        if unit_file_state is not None:
            installed = True
            if unit_file_state in ('enabled', 'enabled-runtime', 'static'):
                enabled = True
    except Exception as e:
        logger.warning('D-Bus is-enabled query failed for %s: %s', unit_name, e)

    state = 'unknown'
    try:
        active_state = dbus_systemd.is_active(unit_name)
        if active_state == 'active':
            state = 'running'
        elif active_state == 'inactive':
            state = 'stopped'
        elif active_state in ('failed', 'maintenance'):
            state = 'error'
        else:
            state = 'unknown'
    except Exception as e:
        logger.warning('D-Bus is-active query failed for %s: %s', unit_name, e)

    return (enabled, state, installed)


def _check_unit_subprocess(
    ctx: CephadmContext, unit_name: str
) -> Tuple[bool, str, bool]:
    # NOTE: we ignore the exit code here because systemctl outputs
    # various exit codes based on the state of the service, but the
    # string result is more explicit (and sufficient).
    enabled = False
    installed = False
    try:
        out, err, code = _systemctl(ctx, ['is-enabled', unit_name])
        if code == 0:
            enabled = True
            installed = True
        elif 'disabled' in out:
            installed = True
    except Exception as e:
        logger.warning('unable to run systemctl: %s' % e)
        enabled = False
        installed = False

    state = 'unknown'
    try:
        out, err, code = _systemctl(ctx, ['is-active', unit_name])
        out = out.strip()
        if out in ['active']:
            state = 'running'
        elif out in ['inactive']:
            state = 'stopped'
        elif out in ['failed', 'auto-restart']:
            state = 'error'
        else:
            state = 'unknown'
    except Exception as e:
        logger.warning('unable to run systemctl: %s' % e)
        state = 'unknown'
    return (enabled, state, installed)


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
    if _dbus_available():
        _terminate_service_dbus(service_name)
    else:
        _terminate_service_subprocess(ctx, service_name)


def _terminate_service_dbus(service_name: str) -> None:
    from . import dbus_systemd  # noqa: PLC0415
    try:
        dbus_systemd.stop_unit(service_name)
    except Exception as e:
        logger.warning('D-Bus stop failed for %s: %s', service_name, e)
    try:
        dbus_systemd.reset_failed_unit(service_name)
    except Exception as e:
        logger.warning('D-Bus reset-failed failed for %s: %s', service_name, e)
    try:
        dbus_systemd.disable_unit_file(service_name)
    except Exception as e:
        logger.warning('D-Bus disable failed for %s: %s', service_name, e)


def _terminate_service_subprocess(
    ctx: CephadmContext, service_name: str
) -> None:
    _systemctl_debug(ctx, ['stop', service_name])
    _systemctl_debug(ctx, ['reset-failed', service_name])
    _systemctl_debug(ctx, ['disable', service_name])


def enable_service(ctx: CephadmContext, service_name: str) -> None:
    """Start and enable the service (typically using systemd)."""
    if _dbus_available():
        _enable_service_dbus(service_name)
    else:
        _enable_service_subprocess(ctx, service_name)


def _enable_service_dbus(service_name: str) -> None:
    from . import dbus_systemd  # noqa: PLC0415
    try:
        dbus_systemd.enable_unit_file(service_name)
    except Exception as e:
        logger.warning('D-Bus enable failed for %s: %s', service_name, e)
        # Mirror the behaviour of "systemctl enable --now": if enable fails,
        # do not attempt to start the unit.
        return
    try:
        dbus_systemd.start_unit(service_name)
    except Exception as e:
        logger.warning('D-Bus start failed for %s: %s', service_name, e)


def _enable_service_subprocess(
    ctx: CephadmContext, service_name: str
) -> None:
    _systemctl_debug(ctx, ['enable', '--now', service_name])


def start_disabled_services_after_maintenance_exit(
    ctx: CephadmContext,
) -> None:
    """Start nfs/keepalived units after host-maintenance exit."""
    if not ctx.fsid:
        return
    use_dbus = _dbus_available()
    for daemon_type in DISABLED_SERVICES:
        for entry in daemons_matching(
            ctx, fsid=ctx.fsid, daemon_type=daemon_type
        ):
            if isinstance(entry, DaemonEntry):
                unit = entry.identity.unit_name
            else:
                unit = entry.status['systemd_unit']
            if use_dbus:
                from . import dbus_systemd  # noqa: PLC0415
                try:
                    dbus_systemd.start_unit(unit)
                    logger.info('Started %s after maintenance exit', unit)
                except Exception as e:
                    logger.warning(
                        'Failed to start %s after maintenance exit: %s',
                        unit,
                        e,
                    )
            else:
                _out, _err, code = _systemctl_debug(ctx, ['start', unit])
                if code:
                    logger.warning(
                        'Failed to start %s after maintenance exit: %s',
                        unit,
                        _err,
                    )
                else:
                    logger.info('Started %s after maintenance exit', unit)
