"""Version-agnostic Zig C11/ASM compiler for AP and CP precapture payloads.

Uses whatever `zig` binary is available (0.14+, 0.17.x, etc.) purely as a
freestanding cross-compiler/linker; resolves entry symbols dynamically from the
linked ELF `.symtab` rather than pinning exact compiler versions or machine-code
hashes.
"""
from functools import lru_cache
import importlib.util
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from looktool import fixedarena, nativebuild

NATIVE_DIR = Path(__file__).resolve().parent / 'native'

# Single source of truth: query shared A7_FIXED allocator for CP code/state slots.
CP_CODE_BASE_VA, CP_CODE_MAX_BYTES = fixedarena.slot_code_va('precapture')
CP_STATE_BASE_VA, CP_STATE_MAX_BYTES = fixedarena.slot_state_va('precapture')

AP_CODE_BASE_VA = 0x051A6D00
AP_CODE_MAX_BYTES = 0x051A7718 - AP_CODE_BASE_VA  # 2584 B inside appFw.so PT_LOAD #0 tail

CP_REQUIRED_SYMBOLS = (
    'cp_setting', 'cp_fastoff', 'cp_busy_reject', 'cp_event_entry', 'cp_event_done',
    'cp_stop_f1', 'cp_worker_done', 'cp_release_clear', 'cp_frame_epoch', 'cp_time_config',
    'cp_prequeue_prepare', 'cp_prequeue_no_alias', 'cp_prequeue_finish',
    'cp_capture_done_token', 'cp_pool_allocate_clear', 'raw_pressure_owner',
    'precache_exposure_filter', 'pair_mark', 'pair_stop_bypass', 'pair_stop_normal',
    'pair_fallback',
)

AP_REQUIRED_SYMBOLS = ('bridge_setting', 'bridge_shooting', 'bridge_exit_still')

COMMON_CFLAGS = (
    '-Os', '-g', '-std=c11',
    '-ffreestanding', '-fno-builtin', '-fno-stack-protector',
    '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
    '-ffunction-sections', '-fdata-sections',
    '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow', '-Wstrict-prototypes',
)


def _bundled_zig_command():
    spec = importlib.util.find_spec('ziglang')
    if spec is None:
        return None
    for folder in spec.submodule_search_locations or []:
        binary = Path(folder) / ('zig.exe' if os.name == 'nt' else 'zig')
        if binary.is_file():
            return [str(binary.resolve())]
    return [sys.executable, '-m', 'ziglang']


def find_zig_command(zig=None):
    """Locate a working `zig` command deterministically across CLI, GUI, and packaged app.

    Order: explicit `--zig` / `A7C2_ZIG` override -> bundled `ziglang` (ensures CLI,
    Finder launch, and frozen `.app` emit identical firmware bytes) -> `PATH` `zig`.
    No Zig version string is hardcoded; entry symbols are resolved from ELF `.symtab`.
    """
    explicit = str(zig) if zig else (os.environ.get('A7C2_ZIG') or '')
    if explicit:
        resolved = shutil.which(explicit) or str(Path(explicit).expanduser().resolve())
        if not Path(resolved).is_file():
            raise FileNotFoundError('zig 可执行文件不存在：' + resolved)
        return [resolved]
    bundled = _bundled_zig_command()
    if bundled is not None:
        return bundled
    try:
        return nativebuild.zig_command()
    except ValueError as exc:
        raise FileNotFoundError('未找到 zig 编译器（内置 ziglang 与 PATH 均不可用）；请安装 zig 或设置 A7C2_ZIG') from exc


def _extract_elf(elf_path, expected_va, max_bytes, required_symbols, *, thumb=False):
    with Path(elf_path).open('rb') as stream:
        elf = ELFFile(stream)
        for sec in elf.iter_sections():
            if sec['sh_type'] in ('SHT_REL', 'SHT_RELA') and sec['sh_size'] > 0:
                raise ValueError(f'Unresolved relocations in {elf_path.name}: {sec.name}')
            if sec.name in ('.data', '.bss') and sec['sh_size'] > 0:
                raise ValueError(f'Unexpected writable section {sec.name} in freestanding payload {elf_path.name}')
        text = elf.get_section_by_name('.text')
        if text is None:
            raise ValueError(f'Missing .text section in {elf_path.name}')
        addr = text['sh_addr']
        raw = text.data()
        if addr != expected_va:
            raise ValueError(f'Payload {elf_path.name} linked at {hex(addr)}, expected {hex(expected_va)}')
        if not raw or len(raw) > max_bytes:
            raise ValueError(f'Payload {elf_path.name} size {len(raw)} exceeds limit {max_bytes}')
        symtab = elf.get_section_by_name('.symtab')
        if symtab is None:
            raise ValueError(f'Missing .symtab in {elf_path.name}; cannot resolve entry points')
        undef = [s.name for s in symtab.iter_symbols() if s['st_shndx'] == 'SHN_UNDEF' and s.name]
        if undef:
            raise ValueError(f'Undefined symbols in {elf_path.name}: {undef}')
        symbols = {}
        for sym in symtab.iter_symbols():
            if sym.name in required_symbols:
                val = sym['st_value']
                va = (val & ~1) if thumb else val
                if thumb and not (val & 1):
                    raise ValueError(f'Expected Thumb STT_FUNC bit on {sym.name}: {hex(val)}')
                if not (expected_va <= va < expected_va + len(raw)):
                    raise ValueError(f'Symbol {sym.name} ({hex(va)}) outside .text range')
                symbols[sym.name] = va
        missing = [name for name in required_symbols if name not in symbols]
        if missing:
            raise ValueError(f'Missing required entry symbols in {elf_path.name}: {missing}')
        return dict(va=addr, bytes=raw, symbols=symbols)


@lru_cache(maxsize=4)
def compile_precapture(zig=None):
    """Compile CP (ARMv7-A Thumb-2) and AP (AArch64) precapture payloads via zig cc."""
    zig_cmd = find_zig_command(zig)
    base_env = nativebuild.zig_environment()
    version = subprocess.check_output([*zig_cmd, 'version'], env=base_env, text=True).strip()
    code_va, code_cap = fixedarena.slot_code_va('precapture')
    state_va, state_cap = fixedarena.slot_state_va('precapture')
    with tempfile.TemporaryDirectory(prefix='a7c2-precapture-cc-') as td:
        work = Path(td)
        env = base_env.copy()
        env['ZIG_GLOBAL_CACHE_DIR'] = str(work / 'zig-global')
        env['ZIG_LOCAL_CACHE_DIR'] = str(work / 'zig-local')

        cp_ld = work / 'cp_link.ld'
        cp_ld_template = (NATIVE_DIR / 'cp_link.ld').read_text(encoding='utf-8')
        if '@PC_CODE_BASE_VA@' not in cp_ld_template:
            raise ValueError('cp_link.ld missing @PC_CODE_BASE_VA@ placeholder')
        cp_ld.write_text(cp_ld_template.replace('@PC_CODE_BASE_VA@', f'0x{code_va:08X}'), encoding='utf-8')

        cp_elf = work / 'cp_precapture.elf'
        cp_cmd = [
            *zig_cmd, 'cc', '-target', 'arm-freestanding-eabi', '-mcpu=cortex_a9', '-mthumb',
            *COMMON_CFLAGS,
            f'-DPC_CODE_BASE_VA=0x{code_va:08X}U',
            f'-DPC_STATE_BASE_VA=0x{state_va:08X}U',
            f'-DPC_STATE_SLOT_BYTES=0x{state_cap:08X}U',
            '-I', str(NATIVE_DIR),
            str(NATIVE_DIR / 'pc_core.c'),
            str(NATIVE_DIR / 'cp_hooks.c'),
            str(NATIVE_DIR / 'cp_stubs.S'),
            '-nostdlib', '-Wl,--gc-sections', '-Wl,--build-id=none',
            '-Wl,-e,cp_setting', '-Wl,-T,' + str(cp_ld),
            '-o', str(cp_elf),
        ]
        subprocess.run(cp_cmd, check=True, env=env, capture_output=True, text=True)

        ap_elf = work / 'ap_precapture.elf'
        ap_cmd = [
            *zig_cmd, 'cc', '-target', 'aarch64-freestanding-none',
            *COMMON_CFLAGS,
            '-I', str(NATIVE_DIR),
            str(NATIVE_DIR / 'pc_core.c'),
            str(NATIVE_DIR / 'ap_bridge.c'),
            str(NATIVE_DIR / 'ap_stubs.S'),
            '-nostdlib', '-Wl,--gc-sections', '-Wl,--build-id=none',
            '-Wl,-e,bridge_setting', '-Wl,-T,' + str(NATIVE_DIR / 'ap_link.ld'),
            '-o', str(ap_elf),
        ]
        subprocess.run(ap_cmd, check=True, env=env, capture_output=True, text=True)

        cp = _extract_elf(cp_elf, code_va, code_cap, CP_REQUIRED_SYMBOLS, thumb=True)
        ap = _extract_elf(ap_elf, AP_CODE_BASE_VA, AP_CODE_MAX_BYTES, AP_REQUIRED_SYMBOLS, thumb=False)
        return dict(zig_version=version, cp=cp, ap=ap)
