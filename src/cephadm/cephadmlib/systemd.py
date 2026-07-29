# systemd.py - general systemd related types and funcs

import logging

from typing import Tuple, List

from .constants import DISABLED_SERVICES
from .context import CephadmContext
from .dbus_systemd import SystemdManager
from .listing import DaemonEntry, daemons_matching

logger = logging.getLogger()

# D-Bus ActiveState -> cephadm state string
_ACTIVE_STATE_MAP = {
    'active': 'running',
    'inactive': 'stopped',
    'failed': 'error',
    'maintenance': 'error',
}

# D-Bus UnitFileState values that count as "enabled"
_ENABLED_STATES = {'enabled', 'enabled-runtime', 'static'}


def check_unit(ctx: CephadmContext, unit_name: str) -> Tuple[bool, str, bool]:
    sysd_mgr = SystemdManager.get()
    enabled = False
    installed = False
    try:
        unit_file_state = sysd_mgr.is_enabled(unit_name)
        if unit_file_state is not None:
            installed = True
            if unit_file_state in _ENABLED_STATES:
                enabled = True
    except Exception as e:
        logger.warning('unable to query systemd for %s: %s', unit_name, e)

    state = 'unknown'
    try:
        state = _ACTIVE_STATE_MAP.get(sysd_mgr.is_active(unit_name), 'unknown')
    except Exception as e:
        logger.warning('unable to query systemd for %s: %s', unit_name, e)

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
    sysd_mgr = SystemdManager.get()
    for op, method in [
        ('stop', sysd_mgr.stop_unit),
        ('reset-failed', sysd_mgr.reset_failed_unit),
        ('disable', sysd_mgr.disable_unit_file),
    ]:
        try:
            method(service_name)
        except Exception as e:
            logger.warning('unable to %s %s: %s', op, service_name, e)


def enable_service(ctx: CephadmContext, service_name: str) -> None:
    """Start and enable the service (typically using systemd)."""
    sysd_mgr = SystemdManager.get()
    try:
        sysd_mgr.enable_unit_file(service_name)
    except Exception as e:
        logger.warning('unable to enable %s: %s', service_name, e)
        return
    try:
        sysd_mgr.start_unit(service_name)
    except Exception as e:
        logger.warning('unable to start %s: %s', service_name, e)


def start_disabled_services_after_maintenance_exit(
    ctx: CephadmContext,
) -> None:
    """Start nfs/keepalived units after host-maintenance exit."""
    if not ctx.fsid:
        return
    sysd_mgr = SystemdManager.get()
    for daemon_type in DISABLED_SERVICES:
        for entry in daemons_matching(
            ctx, fsid=ctx.fsid, daemon_type=daemon_type
        ):
            if isinstance(entry, DaemonEntry):
                unit = entry.identity.unit_name
            else:
                unit = entry.status['systemd_unit']
            try:
                sysd_mgr.start_unit(unit)
                logger.info('Started %s after maintenance exit', unit)
            except Exception as e:
                logger.warning(
                    'Failed to start %s after maintenance exit: %s', unit, e
                )
