"""Deployment requirements for this local HEALER integration."""
from sable_runtime.healer_config import load_healer_config


def available():
    from healer.domain import resolve_bb_path
    resolve_bb_path(load_healer_config().defaults.stock)
    return True
