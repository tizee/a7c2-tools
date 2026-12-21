"""Sony ILCE-7CM2 (fw 2.01) precapture integration over the shared A7_FIXED arena.

Original native precapture reverse-engineering and lifecycle fixes are credited
to cjryrx (https://github.com/cjryrx/a7c2-precapture, non-commercial research).
"""
from .build_native import compile_precapture, find_zig
from .patch import apply_ap, apply_cp, initial_state_bytes

__all__ = ['compile_precapture', 'find_zig', 'apply_ap', 'apply_cp', 'initial_state_bytes']
