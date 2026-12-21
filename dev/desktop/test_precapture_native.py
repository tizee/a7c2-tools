"""Unicorn ARMv7-A Thumb-2 and AArch64 ABI/control-flow tests for compiled precapture payloads."""
import struct
import pytest
from unicorn import Uc, UC_ARCH_ARM, UC_ARCH_ARM64, UC_MODE_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
)
from unicorn.arm64_const import (
    UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
    UC_ARM64_REG_X4, UC_ARM64_REG_X5, UC_ARM64_REG_X19, UC_ARM64_REG_X20,
    UC_ARM64_REG_X21, UC_ARM64_REG_X22, UC_ARM64_REG_X23, UC_ARM64_REG_X24,
    UC_ARM64_REG_X25, UC_ARM64_REG_X26, UC_ARM64_REG_X27, UC_ARM64_REG_X28,
    UC_ARM64_REG_X29, UC_ARM64_REG_X30, UC_ARM64_REG_SP, UC_ARM64_REG_PC,
)

from looktool import fixedarena
from precapture import compile_precapture, initial_state_bytes


def _align_down(addr):
    return addr & ~0xFFF


def _map_and_write(uc, addr, data):
    start = _align_down(addr)
    end = (addr + len(data) + 0xFFF) & ~0xFFF
    try:
        uc.mem_map(start, end - start)
    except Exception:
        pass
    uc.mem_write(addr, data)


class APHarness:
    STOP = 0x06000000
    STACK = 0x07000000
    SCRATCH = 0x08000000

    def __init__(self, compiled_ap):
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.syms = compiled_ap['symbols']
        self.calls = []
        self.hooks = {}
        self.uc.mem_map(0x051A0000, 0x20000)
        self.uc.mem_write(compiled_ap['va'], compiled_ap['bytes'])
        self.uc.mem_map(self.STOP, 0x1000)
        self.uc.mem_map(self.STACK, 0x20000)
        self.uc.mem_map(self.SCRATCH, 0x10000)
        # Map pages for hooked native appFw.so addresses
        self.native_addrs = {
            'send': 0x035358B8,
            'lock': 0x02E06CC0,
            'unlock': 0x02E068CC,
            'time_get': 0x02867CFC,
            'trig_get': 0x02867D24,
            'trig_set': 0x02566EB8,
            'mode_get': 0x027677BC,
            'opt_get': 0x02767864,
            'exit_resume': 0x0338DB7C,
            'sys_err': 0x035AA4B4,
            'abort': 0x0165FF50,
        }
        mapped = set()
        for va in self.native_addrs.values():
            pg = _align_down(va)
            if pg not in mapped:
                self.uc.mem_map(pg, 0x1000)
                mapped.add(pg)
        self.uc.hook_add(UC_HOOK_CODE, self._on_code)

    def _on_code(self, uc, addr, size, _):
        if addr in self.hooks:
            self.hooks[addr](self)

    def ret(self, val=None):
        if val is not None:
            self.uc.reg_write(UC_ARM64_REG_X0, val & 0xFFFFFFFFFFFFFFFF)
        self.uc.reg_write(UC_ARM64_REG_PC, self.uc.reg_read(UC_ARM64_REG_X30))

    def call(self, sym, x0=0, x1=0, stop_at=None):
        callee = [
            UC_ARM64_REG_X19, UC_ARM64_REG_X20, UC_ARM64_REG_X21, UC_ARM64_REG_X22,
            UC_ARM64_REG_X23, UC_ARM64_REG_X24, UC_ARM64_REG_X25, UC_ARM64_REG_X26,
            UC_ARM64_REG_X27, UC_ARM64_REG_X28, UC_ARM64_REG_X29,
        ]
        saved = {r: 0xAB0000 + i * 0x111 for i, r in enumerate(callee)}
        for r, v in saved.items():
            self.uc.reg_write(r, v)
        self.uc.reg_write(UC_ARM64_REG_X0, x0)
        self.uc.reg_write(UC_ARM64_REG_X1, x1)
        sp0 = self.STACK + 0x18000
        self.uc.reg_write(UC_ARM64_REG_SP, sp0)
        self.uc.reg_write(UC_ARM64_REG_X30, self.STOP)
        end = stop_at if stop_at is not None else self.STOP
        self.uc.emu_start(self.syms[sym], end, count=5000)
        assert self.uc.reg_read(UC_ARM64_REG_PC) == end
        if stop_at is None:
            assert self.uc.reg_read(UC_ARM64_REG_SP) == sp0
            for r, v in saved.items():
                assert self.uc.reg_read(r) == v, f'AArch64 callee-saved mismatch {r}'


def test_ap_bridge_500ms_restored_halfpress_and_mode_exit():
    compiled = compile_precapture()
    h = APHarness(compiled['ap'])

    sent = []
    time_idx_val = [14]  # Index 14 -> 500ms (restored!)
    trig_val = [2]       # Start on AF-ON (2); must be normalized to half-press (1)
    mode_val = [2]       # Still mode
    opt_val = [0]
    reply_status = [0xF000]

    h.uc.mem_write(h.SCRATCH + 0x100, struct.pack('<I', time_idx_val[0]))
    h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', trig_val[0]))

    def on_send(hh):
        target = hh.uc.reg_read(UC_ARM64_REG_X0)
        req_ptr = hh.uc.reg_read(UC_ARM64_REG_X1)
        req_len = hh.uc.reg_read(UC_ARM64_REG_X2)
        rep_cmd = hh.uc.reg_read(UC_ARM64_REG_X3)
        rep_ptr = hh.uc.reg_read(UC_ARM64_REG_X4)
        pkt = bytes(hh.uc.mem_read(req_ptr, req_len))
        sent.append((target, pkt, rep_cmd))
        if rep_ptr:
            hh.uc.mem_write(rep_ptr, struct.pack('<3I', 1 | (rep_cmd << 16), 0, reply_status[0]))
        hh.ret()

    def on_trig_set(hh):
        trig_val[0] = hh.uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
        hh.uc.mem_write(hh.SCRATCH + 0x104, struct.pack('<I', trig_val[0]))
        hh.ret()

    h.hooks = {
        h.native_addrs['send']: on_send,
        h.native_addrs['lock']: lambda hh: hh.ret(),
        h.native_addrs['unlock']: lambda hh: hh.ret(),
        h.native_addrs['time_get']: lambda hh: hh.ret(h.SCRATCH + 0x100),
        h.native_addrs['trig_get']: lambda hh: hh.ret(h.SCRATCH + 0x104),
        h.native_addrs['trig_set']: on_trig_set,
        h.native_addrs['mode_get']: lambda hh: hh.ret(mode_val[0]),
        h.native_addrs['opt_get']: lambda hh: hh.ret(opt_val[0]),
    }

    # 1. bridge_setting with index 14 must send EXACTLY 500ms (not 800ms!)
    req_addr, err_addr = h.SCRATCH + 0x200, h.SCRATCH + 0x220
    h.uc.mem_write(req_addr, struct.pack('<3I', 77, 14, 1))
    h.call('bridge_setting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert len(sent) == 1
    kind, pad0, cmd, seq, trig_code, win_ms = struct.unpack('<BBHIII', sent[0][1])
    assert (kind, cmd, seq, trig_code, win_ms) == (5, 0x4172, 77, 2, 500)

    # 2. Invalid time index returns err=1 without sending IPC
    h.uc.mem_write(req_addr, struct.pack('<3I', 78, 20, 1))
    h.call('bridge_setting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 1
    assert len(sent) == 1

    # 3. bridge_shooting normalizes AF-ON(2) -> half-press(1) and enables precapture in still mode
    sent.clear()
    h.uc.mem_write(req_addr, struct.pack('<3I', 88, 0, 0))
    h.call('bridge_shooting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert trig_val[0] == 1
    assert len(sent) == 2
    assert struct.unpack('<BBHIII', sent[0][1]) == (5, 0, 0x4172, 88, 2, 500)
    assert struct.unpack('<BBHII', sent[1][1]) == (5, 0, 0x4173, 88, 1)

    # 4. Non-still mode forces enabled=0 even if flags request enable
    sent.clear()
    mode_val[0] = 3  # Movie mode
    h.uc.mem_write(req_addr, struct.pack('<3I', 89, 0, 0))
    h.call('bridge_shooting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert struct.unpack('<BBHII', sent[1][1]) == (5, 0, 0x4173, 89, 0)

    # 5. bridge_exit_still disables precapture and resumes native exit with sp -= 0x850
    sent.clear()
    mode_val[0] = 2
    obj = h.SCRATCH + 0x300
    h.uc.mem_write(obj + 0x14, struct.pack('<I', 99))
    sp0 = h.STACK + 0x18000
    h.call('bridge_exit_still', obj, 0, stop_at=h.native_addrs['exit_resume'])
    assert h.uc.reg_read(UC_ARM64_REG_SP) == sp0 - 0x850
    assert h.uc.reg_read(UC_ARM64_REG_X0) == obj
    assert struct.unpack('<BBHII', sent[1][1]) == (5, 0, 0x4173, 99, 0)


class CPHarness:
    STOP = 0x03000000
    STACK = 0x03100000
    SCRATCH = 0x03200000

    def __init__(self, compiled_cp):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.syms = compiled_cp['symbols']
        self.hooks = {}
        # Map A7_FIXED code (0x02700000) and state (0x02880000)
        self.uc.mem_map(0x02700000, 0x10000)
        self.uc.mem_write(compiled_cp['va'], compiled_cp['bytes'])
        self.uc.mem_map(0x02880000, 0x4000)
        self.uc.mem_write(0x02880000, initial_state_bytes())
        # Map low-address veneers at 0x00C2F000
        self.uc.mem_map(0x00C2F000, 0x2000)
        targets = [(name, va) for name, va in sorted(self.syms.items()) if name not in ('cp_setting', 'cp_fastoff', 'cp_busy_reject')]
        vbase, vblob, self.veneers = fixedarena.compose_veneers(targets)
        self.uc.mem_write(vbase, vblob)
        # Map hardware globals & RTOS structs
        self.uc.mem_map(0x01A30000, 0x30000)  # covers 0x01A31F40..0x01A53417
        self.uc.mem_map(self.STOP, 0x1000)
        self.uc.mem_map(self.STACK, 0x10000)
        self.uc.mem_map(self.SCRATCH, 0x10000)
        # Map native CP hook return/call pages
        self.native_addrs = {
            'route': 0x00BEC02A,
            'send': 0x008DAA14,
            'enqueue': 0x004B5FE4,
            'idle': 0x00B22030,
            'reserve': 0x00B1FEAE,
            'dispatch': 0x004B4CF0,
            'prune': 0x0047A2FC,
            'discard': 0x0047A418,
            'dev_get': 0x006E4FFA,
            'time_idle': 0x00B11D4C,
            'time_nonidle': 0x00B11D36,
            'emit': 0x00AE3CCA,
            'bypass_stop': 0x00458ED6,
            'normal_stop': 0x00458E84,
            'stop_finish': 0x00458EE6,
            'lamp_resume': 0x00B17426,
        }
        mapped = {0x00C2F000, 0x00C30000}
        for va in self.native_addrs.values():
            pg = _align_down(va)
            if pg not in mapped:
                self.uc.mem_map(pg, 0x1000)
                mapped.add(pg)
        self.uc.hook_add(UC_HOOK_CODE, self._on_code)

    def _on_code(self, uc, addr, size, _):
        if addr in self.hooks:
            self.hooks[addr](self)

    def ret(self, val=None):
        if val is not None:
            self.uc.reg_write(UC_ARM_REG_R0, val & 0xFFFFFFFF)
        self.uc.reg_write(UC_ARM_REG_PC, self.uc.reg_read(UC_ARM_REG_LR))

    def run(self, entry_va, *, regs=None, lr=None, stop_at=None):
        callee = [UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                  UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11]
        saved = {r: 0xCC0000 + i * 0x101 for i, r in enumerate(callee)}
        for r, v in saved.items():
            self.uc.reg_write(r, v)
        if regs:
            for r, v in regs.items():
                self.uc.reg_write(r, v & 0xFFFFFFFF)
                if r in saved:
                    saved[r] = v & 0xFFFFFFFF
        sp0 = self.STACK + 0xE000
        self.uc.reg_write(UC_ARM_REG_SP, sp0)
        self.uc.reg_write(UC_ARM_REG_LR, (lr if lr is not None else (self.STOP | 1)))
        end = stop_at if stop_at is not None else self.STOP
        self.uc.emu_start(entry_va | 1, end, count=10000)
        assert (self.uc.reg_read(UC_ARM_REG_PC) & ~1) == (end & ~1)
        if stop_at is None:
            assert self.uc.reg_read(UC_ARM_REG_SP) == sp0
            for r, v in saved.items():
                assert self.uc.reg_read(r) == v, f'ARM callee-saved mismatch {r}'
        return self.uc.reg_read(UC_ARM_REG_R0)


def test_cp_compiled_thumb_via_a7_fixed_and_veneers():
    compiled = compile_precapture()
    h = CPHarness(compiled['cp'])
    sent = []
    discarded = []

    def on_send(hh):
        pkt = bytes(hh.uc.mem_read(hh.uc.reg_read(UC_ARM_REG_R0), hh.uc.reg_read(UC_ARM_REG_R1)))
        sent.append((pkt, hh.uc.reg_read(UC_ARM_REG_R2)))
        hh.ret()

    def on_discard(hh):
        discarded.append((hh.uc.reg_read(UC_ARM_REG_R0), hh.uc.reg_read(UC_ARM_REG_R1)))
        hh.ret()

    h.hooks = {
        h.native_addrs['route']: lambda hh: hh.ret(0x55),
        h.native_addrs['send']: on_send,
        h.native_addrs['enqueue']: lambda hh: hh.ret(0),
        h.native_addrs['prune']: lambda hh: hh.ret(),
        h.native_addrs['discard']: on_discard,
    }

    # 1. cp_setting via direct table entry (A7_FIXED 0x02701000+) stages 900ms
    pkt_addr = h.SCRATCH + 0x100
    h.uc.mem_write(pkt_addr, struct.pack('<BBHIII', 5, 0, 0x4172, 1, 1, 900))
    assert h.run(h.syms['cp_setting'], regs={UC_ARM_REG_R0: pkt_addr}) == 1
    staged_trig, staged_ms = struct.unpack('<2I', h.uc.mem_read(0x0288001C, 8))
    assert (staged_trig, staged_ms) == (0x40, 900)

    # 2. cp_time_config via 8-byte low veneer at 0x00C2FD00+ writes default 500ms
    ctrl = h.SCRATCH + 0x200
    h.uc.mem_write(ctrl, bytes(40))
    h.run(h.veneers['cp_time_config'], regs={UC_ARM_REG_R0: ctrl})
    assert struct.unpack('<2I', h.uc.mem_read(ctrl + 20, 8)) == (0, 500)
    # Clamp check: active_ms=950 -> hardware receives 800ms
    h.uc.mem_write(0x02880038, struct.pack('<I', 950))
    h.run(h.veneers['cp_time_config'], regs={UC_ARM_REG_R0: ctrl})
    assert struct.unpack('<2I', h.uc.mem_read(ctrl + 20, 8)) == (0, 800)

    # 3. cp_fastoff direct table entry from external dispatcher LR 0x0035D07D acknowledges OK without enqueue
    sht_addr = h.SCRATCH + 0x140
    h.uc.mem_write(sht_addr, struct.pack('<BBHII', 5, 0, 0x4173, 21, 0))
    # Map stop page for custom LR 0x0035D07C
    h.uc.mem_map(0x0035D000, 0x1000)
    assert h.run(h.syms['cp_fastoff'], regs={UC_ARM_REG_R0: sht_addr}, lr=0x0035D07D, stop_at=0x0035D07C) == 1
    assert len(sent) == 1 and struct.unpack('<3I', sent[0][0]) == (1 | (0x4173 << 16), 21, 0xF000)

    # 4. raw_pressure_owner via low veneer discards 1 frame under uncompressed RAW pressure
    owner = h.SCRATCH + 0x400
    node = h.SCRATCH + 0x440
    item = h.SCRATCH + 0x480
    frame = h.SCRATCH + 0x1000
    h.uc.mem_write(owner + 0x08, struct.pack('<2I', node, 3))
    h.uc.mem_write(node + 0x08, struct.pack('<I', item))
    h.uc.mem_write(item, struct.pack('<I', frame))
    h.uc.mem_write(frame + 0x5EC4, struct.pack('<I', 0x0005056E))  # uncompressed RAW (weight 4 -> threshold 8)
    h.uc.mem_write(0x01A3F380 + 0x1C, struct.pack('<3I', 15, 0, 20))  # 5 free < 8 -> pressure!
    h.run(h.veneers['raw_pressure_owner'], regs={UC_ARM_REG_R0: owner})
    assert discarded == [(owner, 1)]

    # 5. pair_mark -> pair_fallback -> pair_stop_bypass via low veneers (SMP-atomic 64-bit pair state)
    h.uc.mem_write(0x01A533A4 + 0xF1, b'\x11')
    rec_owner = h.SCRATCH + 0x600
    rec_table = h.SCRATCH + 0x900
    h.uc.mem_write(rec_owner + 0x288, struct.pack('<I', 0))
    h.uc.mem_write(rec_table + (3 << 4) + 0x14, b'\x00')
    h.run(h.veneers['pair_mark'], regs={UC_ARM_REG_R4: rec_owner, UC_ARM_REG_R1: 3}, stop_at=h.native_addrs['emit'])
    # Should take bypass_stop because slot 3 is marked for rec_owner
    h.run(h.veneers['pair_fallback'],
          regs={UC_ARM_REG_R6: 0, UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R5: 3, UC_ARM_REG_R4: rec_table},
          stop_at=h.native_addrs['bypass_stop'])
    # Consume clears slot 3, so next fallback takes normal_stop
    h.run(h.veneers['pair_stop_bypass'], regs={UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R1: 3}, stop_at=h.native_addrs['emit'])
    h.run(h.veneers['pair_fallback'],
          regs={UC_ARM_REG_R6: 0, UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R5: 3, UC_ARM_REG_R4: rec_table},
          stop_at=h.native_addrs['normal_stop'])
