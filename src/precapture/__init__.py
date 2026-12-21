"""Sony ILCE-7CM2 (fw 2.01) precapture integration over the shared A7_FIXED arena.

Original native precapture reverse-engineering and lifecycle fixes are credited
to cjryrx (https://github.com/cjryrx/a7c2-precapture, non-commercial research).
"""
from .build_native import compile_precapture, find_zig, find_zig_command
from .patch import (
    CP_PREBUFFER_MUTE_GUARD_BYTES,
    CP_PREBUFFER_MUTE_GUARD_OFFSET,
    apply_ap,
    apply_cp,
    initial_state_bytes,
    verify_sound_mute_guard,
)

__all__ = [
    'compile_precapture',
    'find_zig',
    'find_zig_command',
    'apply_ap',
    'apply_cp',
    'initial_state_bytes',
    'verify_sound_mute_guard',
    'CP_PREBUFFER_MUTE_GUARD_OFFSET',
    'CP_PREBUFFER_MUTE_GUARD_BYTES',
]
