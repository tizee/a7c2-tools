"""Unicorn ARMv7-A Thumb-2 and AArch64 ABI/control-flow tests for compiled precapture payloads."""
import struct
import pytest
from unicorn import Uc, UC_ARCH_ARM, UC_ARCH_ARM64, UC_MODE_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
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


def test_ap_bridge_500ms_restored_all_three_triggers_and_mode_exit():
    compiled = compile_precapture()
    h = APHarness(compiled['ap'])

    sent = []
    trig_set_calls = []
    time_idx_val = [14]  # Index 14 -> 500ms (restored!)
    trig_val = [2]       # AF-ON (2)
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
        new_val = hh.uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
        trig_set_calls.append(new_val)
        trig_val[0] = new_val
        hh.uc.mem_write(hh.SCRATCH + 0x104, struct.pack('<I', new_val))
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

    # 1b. Finding 26: direct RPC 0x12b call bridge_setting(trig=0) normalizes to IPC code 2 (0x10)
    #     so CP staged_trigger never retains unverified 0x40 across a subsequent disable/mode-exit.
    sent.clear()
    h.uc.mem_write(req_addr, struct.pack('<3I', 79, 14, 0))
    h.call('bridge_setting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert len(sent) == 1
    assert struct.unpack('<BBHIII', sent[0][1]) == (5, 0, 0x4172, 79, 2, 500)
    # Also verify menu 2 (AF-ON) passes through as IPC code 3.
    sent.clear()
    h.uc.mem_write(req_addr, struct.pack('<3I', 80, 14, 2))
    h.call('bridge_setting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert len(sent) == 1
    assert struct.unpack('<BBHIII', sent[0][1]) == (5, 0, 0x4172, 80, 3, 500)

    # 2. Invalid time index returns err=1 without sending IPC
    sent.clear()
    h.uc.mem_write(req_addr, struct.pack('<3I', 78, 20, 1))
    h.call('bridge_setting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 1
    assert len(sent) == 0

    # 3. Finding 24: menu 0 (untested 0x41 Both path) normalizes to 1 (half-press, IPC code 2),
    #    while menu 1 (half-press, IPC code 2) and menu 2 (AF-ON, IPC code 3) pass through untouched.
    sent.clear()
    trig_set_calls.clear()
    trig_val[0] = 0
    h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', 0))
    h.uc.mem_write(req_addr, struct.pack('<3I', 85, 0, 0))
    h.call('bridge_shooting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert trig_set_calls == [1], f'Expected menu 0 -> 1 normalization, got {trig_set_calls}'
    assert trig_val[0] == 1
    assert len(sent) == 2
    assert struct.unpack('<BBHIII', sent[0][1]) == (5, 0, 0x4172, 85, 2, 500)
    assert struct.unpack('<BBHII', sent[1][1]) == (5, 0, 0x4173, 85, 1)

    for menu_idx, expected_ipc_code in ((1, 2), (2, 3)):
        sent.clear()
        trig_set_calls.clear()
        trig_val[0] = menu_idx
        h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', menu_idx))
        h.uc.mem_write(req_addr, struct.pack('<3I', 85 + menu_idx, 0, 0))
        h.call('bridge_shooting', req_addr, err_addr)
        assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
        assert trig_set_calls == [], f'menu {menu_idx} must pass through without calling setter'
        assert len(sent) == 2
        assert struct.unpack('<BBHIII', sent[0][1]) == (5, 0, 0x4172, 85 + menu_idx, expected_ipc_code, 500)
        assert struct.unpack('<BBHII', sent[1][1]) == (5, 0, 0x4173, 85 + menu_idx, 1)

    # 3b. Fail-closed check: if setter fails to change menu 0 away from 0, reject with err=1 & zero IPC
    sent.clear()
    trig_set_calls.clear()
    h.hooks[h.native_addrs['trig_set']] = lambda hh: (
        trig_set_calls.append(hh.uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF),
        hh.ret(),
    )
    h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', 0))
    h.uc.mem_write(req_addr, struct.pack('<3I', 87, 0, 0))
    h.call('bridge_shooting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 1
    assert trig_set_calls == [1]
    assert sent == [], 'Must not send IPC when trigger setter failed to normalize menu 0'
    h.hooks[h.native_addrs['trig_set']] = on_trig_set

    # Invalid trigger index (>= 3) is rejected without sending IPC
    sent.clear()
    h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', 3))
    h.uc.mem_write(req_addr, struct.pack('<3I', 88, 0, 0))
    h.call('bridge_shooting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 1
    assert sent == []
    h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', 1))

    # 4. Non-still mode forces enabled=0 without touching trigger menu or sending 0x4172
    sent.clear()
    trig_set_calls.clear()
    mode_val[0] = 3  # Movie mode
    h.uc.mem_write(req_addr, struct.pack('<3I', 89, 0, 0))
    h.call('bridge_shooting', req_addr, err_addr)
    assert struct.unpack('<I', h.uc.mem_read(err_addr, 4))[0] == 0
    assert trig_set_calls == []
    assert len(sent) == 1 and struct.unpack('<BBHII', sent[0][1]) == (5, 0, 0x4173, 89, 0)

    # 5. bridge_exit_still disables precapture cleanly even if 0x5CA holds uninitialized 0xFF
    sent.clear()
    trig_set_calls.clear()
    mode_val[0] = 2
    h.uc.mem_write(h.SCRATCH + 0x104, struct.pack('<I', 0xFF))
    obj = h.SCRATCH + 0x300
    h.uc.mem_write(obj + 0x14, struct.pack('<I', 99))
    sp0 = h.STACK + 0x18000
    h.call('bridge_exit_still', obj, 0, stop_at=h.native_addrs['exit_resume'])
    assert h.uc.reg_read(UC_ARM64_REG_SP) == sp0 - 0x850
    assert h.uc.reg_read(UC_ARM64_REG_X0) == obj
    assert trig_set_calls == []
    assert len(sent) == 1 and struct.unpack('<BBHII', sent[0][1]) == (5, 0, 0x4173, 99, 0)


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
            'event_done_native': 0x00B22CFE,
            'event_exit': 0x004B54AA,
            'event_resume': 0x004B51D8,
            'capture_done_orig': 0x00B15EA4,
            'capture_done_job': 0x00B15EB2,
            'pool_alloc_native': 0x005F267C,
            'pool_alloc_resume': 0x00B098A0,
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
    # Finding 26 end-to-end probe: AP bridge_setting(trig=0) -> CP cp_setting -> disable apply
    # must write G+0xF1 = 0x10 (never stale 0x40).
    ap_h = APHarness(compile_precapture()['ap'])
    ap_sent = []
    def _ap_send(hh):
        pkt = bytes(hh.uc.mem_read(hh.uc.reg_read(UC_ARM64_REG_X1), hh.uc.reg_read(UC_ARM64_REG_X2)))
        ap_sent.append(pkt)
        hh.ret()
    ap_h.hooks[ap_h.native_addrs['send']] = _ap_send
    ap_h.uc.mem_write(ap_h.SCRATCH + 0x200, struct.pack('<3I', 3, 14, 0))
    ap_h.call('bridge_setting', ap_h.SCRATCH + 0x200, ap_h.SCRATCH + 0x220)
    assert len(ap_sent) == 1
    h.uc.mem_write(pkt_addr, ap_sent[0])
    assert h.run(h.syms['cp_setting'], regs={UC_ARM_REG_R0: pkt_addr}) == 1
    assert struct.unpack('<2I', h.uc.mem_read(0x0288001C, 8)) == (0x10, 500)
    # Apply a disable shooting transaction (0x4173 enabled=0) via cp_fastoff -> cp_event_entry
    h.uc.mem_write(0x02880030, struct.pack('<I', 1))   # active_enabled = 1 (bypasses fastoff)
    h.uc.mem_write(0x01A533A4 + 0xF1, b'\x11')
    enq_ev = []
    def _on_enq(hh):
        enq_ev.append(bytes(hh.uc.mem_read(hh.uc.reg_read(UC_ARM_REG_R2), hh.uc.reg_read(UC_ARM_REG_R3))))
        hh.ret(0)
    h.hooks[h.native_addrs['enqueue']] = _on_enq
    h.hooks[h.native_addrs['idle']] = lambda hh: hh.ret(0)
    h.uc.mem_write(h.SCRATCH + 0x140, struct.pack('<BBHII', 5, 0, 0x4173, 44, 0))
    assert h.run(h.syms['cp_fastoff'], regs={UC_ARM_REG_R0: h.SCRATCH + 0x140}) == 1
    assert len(enq_ev) == 1
    # Feed enqueued CAPCON event (ev[1..7]) into cp_event_entry -> applies disable cleanly
    ev_ptr = h.SCRATCH + 0x180
    capcon_ptr = h.SCRATCH + 0x1C0
    h.uc.mem_write(ev_ptr, enq_ev[0][4:])
    h.uc.mem_write(capcon_ptr, struct.pack('<4I', 0, h.SCRATCH + 0x300, 0, h.SCRATCH + 0x340))
    h.run(h.veneers['cp_event_entry'],
          regs={UC_ARM_REG_R4: ev_ptr, UC_ARM_REG_R5: capcon_ptr},
          stop_at=h.native_addrs['event_resume'])
    assert h.uc.mem_read(0x01A533A4 + 0xF1, 1) == b'\x10', 'Disable path must write G+0xF1=0x10, never 0x40'
    # Complete applied transaction so subsequent fastoff test sees IDLE/active_enabled=0
    h.hooks[h.native_addrs['event_done_native']] = lambda hh: hh.ret(0)
    h.run(h.veneers['cp_event_done'], regs={UC_ARM_REG_R4: ev_ptr})
    sent.clear()
    h.hooks[h.native_addrs['enqueue']] = lambda hh: hh.ret(0)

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

    # 5. pair_mark -> pair_fallback -> pair_stop_bypass across ALL 3 active trigger modes:
    #    0x11 (half-press), 0x21 (AF-ON), 0x41 (both valid).
    #    Redirect both normal_stop and bypass_stop to STOP so zero-filled bytes cannot slide between them.
    rec_owner = h.SCRATCH + 0x600
    rec_table = h.SCRATCH + 0x900
    h.uc.mem_write(rec_owner + 0x288, struct.pack('<I', 0))
    h.uc.mem_write(rec_table + (3 << 4) + 0x14, b'\x00')
    fallback_hits = []
    h.hooks[h.native_addrs['normal_stop']] = lambda hh: (fallback_hits.append('normal'), hh.uc.reg_write(UC_ARM_REG_PC, hh.STOP | 1))
    h.hooks[h.native_addrs['bypass_stop']] = lambda hh: (fallback_hits.append('bypass'), hh.uc.reg_write(UC_ARM_REG_PC, hh.STOP | 1))
    for g_f1_byte in (b'\x11', b'\x21', b'\x41'):
        h.uc.mem_write(0x01A533A4 + 0xF1, g_f1_byte)
        h.run(h.veneers['pair_mark'], regs={UC_ARM_REG_R4: rec_owner, UC_ARM_REG_R1: 3}, stop_at=h.native_addrs['emit'])
        fallback_hits.clear()
        h.run(h.veneers['pair_fallback'],
              regs={UC_ARM_REG_R6: 0, UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R5: 3, UC_ARM_REG_R4: rec_table},
              stop_at=h.STOP)
        assert fallback_hits == ['bypass'], f'Expected bypass for G+0xF1={g_f1_byte.hex()}, got {fallback_hits}'
        h.run(h.veneers['pair_stop_bypass'], regs={UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R1: 3}, stop_at=h.native_addrs['emit'])
        fallback_hits.clear()
        h.run(h.veneers['pair_fallback'],
              regs={UC_ARM_REG_R6: 0, UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R5: 3, UC_ARM_REG_R4: rec_table},
              stop_at=h.STOP)
        assert fallback_hits == ['normal']
    # Disabled/invalid G+0xF1 (e.g. 0x20 disabled AF-ON) must NOT arm bypass
    h.uc.mem_write(0x01A533A4 + 0xF1, b'\x20')
    h.run(h.veneers['pair_mark'], regs={UC_ARM_REG_R4: rec_owner, UC_ARM_REG_R1: 3}, stop_at=h.native_addrs['emit'])
    fallback_hits.clear()
    h.run(h.veneers['pair_fallback'],
          regs={UC_ARM_REG_R6: 0, UC_ARM_REG_R10: rec_owner, UC_ARM_REG_R5: 3, UC_ARM_REG_R4: rec_table},
          stop_at=h.STOP)
    assert fallback_hits == ['normal']


def _setup_vdf_harness(compiled_cp, *, install_stock_continuation=False):
    """Map official 2.01 VDF device object (0x010F5480) and vtable (0x00D28098 -> 0x006E53B1)."""
    h = CPHarness(compiled_cp)
    dev_addr = 0x010F5480
    vtbl_addr = 0x00D28098
    fn_addr = 0x006E53B0  # Thumb entry is 0x006E53B1
    for pg in (_align_down(dev_addr), _align_down(vtbl_addr), _align_down(fn_addr)):
        try:
            h.uc.mem_map(pg, 0x1000)
        except Exception:
            pass
    h.uc.mem_write(dev_addr, struct.pack('<I', vtbl_addr))
    h.uc.mem_write(dev_addr + 4, b'\x00')
    h.uc.mem_write(vtbl_addr + 0x1C, struct.pack('<I', fn_addr | 1))

    vdf_calls = []
    job_calls = []
    job_stages = []

    def on_vdf_finish(hh):
        this_ptr = hh.uc.reg_read(UC_ARM_REG_R0)
        vdf_calls.append(this_ptr)
        # Mirror stock 0x006E53BA/0x006E541C: mov r4, r0; ...; strb r6, [r4, #4]
        if this_ptr == dev_addr:
            hh.uc.mem_write(this_ptr + 4, b'\x01')
        hh.ret()

    if install_stock_continuation:
        # Exact official 2.01 Thumb-2 continuation at 0x00B15EA4..0x00B15EB2:
        # sub sp,#24; mov r4,r0; bl 0x006E4FFA; ldr r1,[r0]; ldr r1,[r1,#28]; blx r1
        stock_cont = bytes.fromhex('86b00446cff7a7f00168c9698847')
        # Epilogue at 0x00B15EB2: movs r0,#0; add sp,#24; pop {r4,r6,r7,pc}
        job_epilogue = bytes.fromhex('002006b0d0bd')
        h.uc.mem_write(0x00B15EA4, stock_cont + job_epilogue)

        def on_job_entry(hh):
            handle_r4 = hh.uc.reg_read(UC_ARM_REG_R4)
            job_calls.append(handle_r4)
            job_stages.append(struct.unpack('<I', hh.uc.mem_read(handle_r4 + 0x20, 4))[0])

        h.hooks[h.native_addrs['capture_done_job']] = on_job_entry
        h.job_stages = job_stages

    h.hooks[h.native_addrs['dev_get']] = lambda hh: hh.ret(dev_addr)
    h.hooks[fn_addr] = on_vdf_finish
    h.hooks[h.native_addrs['pool_alloc_native']] = lambda hh: hh.ret()
    # Enable VDF gate=0 and VDF state=3
    h.uc.mem_write(0x01A53417, b'\x00')
    h.uc.mem_write(0x01A3AB08, struct.pack('<I', 3))
    if install_stock_continuation:
        return h, dev_addr, vdf_calls, job_calls
    return h, dev_addr, vdf_calls


def _write_precache_handle(h, handle_va, frame_va, *, stage=4, tag=0x12345678):
    """Populate a precache frame handle and frame struct in Unicorn memory."""
    h.uc.mem_write(handle_va, struct.pack('<I', frame_va))
    h.uc.mem_write(handle_va + 0x20, struct.pack('<I', stage))
    h.uc.mem_write(frame_va + 0x208, struct.pack('<I', tag))
    h.uc.mem_write(frame_va + 0x210, struct.pack('<I', 1))      # CapMode 1 (continuous)
    h.uc.mem_write(frame_va + 0x9ED, b'\x00')                    # Hi+ record, not read
    h.uc.mem_write(frame_va + 0xBB4, struct.pack('<I', 0))      # Hi+ record, not read
    h.uc.mem_write(frame_va + 0x5C10, struct.pack('<I', 0))     # field_5c10
    h.uc.mem_write(frame_va + 0x6078, struct.pack('<I', 1))     # Hi+ record, not read
    h.uc.mem_write(frame_va + 0x617C, struct.pack('<I', 0))     # field_617c
    h.uc.mem_write(frame_va + 0x66E8, struct.pack('<I', 2))     # capture_type = 2


def test_cp_vdf_virtual_call_preserves_this_pointer_and_stage6_pairs():
    """Finding 1: VDF virtual call must pass dev (0x010F5480) in r0 and write state at 0x010F5484."""
    compiled = compile_precapture()
    h, dev_addr, vdf_calls = _setup_vdf_harness(compiled['cp'])

    handle_va = 0x01A31F4C + 5 * 68
    frame_va = h.SCRATCH + 0x1000
    _write_precache_handle(h, handle_va, frame_va, stage=4, tag=0xAABBCCDD)

    # Stage 4: early VDF finish executes once with r0 == 0x010F5480
    rc = h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_va})
    assert rc == 0
    assert vdf_calls == [dev_addr], f'Expected VDF this=0x{dev_addr:08x}, got {[hex(x) for x in vdf_calls]}'
    assert h.uc.mem_read(dev_addr + 4, 1) == b'\x01'

    # Stage 6: claims token and jumps to job resume (0x00B15EB2) without calling VDF again
    h.uc.mem_write(handle_va + 0x20, struct.pack('<I', 6))
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_va},
          stop_at=h.native_addrs['capture_done_job'])
    assert len(vdf_calls) == 1


def test_cp_ipc_completion_and_reserve_fail_preserve_reply_and_next_txn_under_preemption():
    """Finding 2: Releasing IDLE must not corrupt reply (seq, route) or wipe next QUEUED txn B."""
    compiled = compile_precapture()

    for scenario in ('event_done', 'reserve_fail'):
        h = CPHarness(compiled['cp'])
        sent = []
        injected = [False]

        def on_send(hh):
            pkt = bytes(hh.uc.mem_read(hh.uc.reg_read(UC_ARM_REG_R0), hh.uc.reg_read(UC_ARM_REG_R1)))
            sent.append((struct.unpack('<3I', pkt), hh.uc.reg_read(UC_ARM_REG_R2)))
            hh.ret()

        # Simulate concurrent IPC receiver starting txn B (seq=42, route=8, pending=QUEUED)
        # immediately AFTER txn A's IDLE (0) store into ctx.pending (0x02880008) commits.
        arm_inject = [False]

        def on_pending_write(uc, access, addr, size, value, _):
            if addr == 0x02880008 and value == 0 and not injected[0]:
                arm_inject[0] = True

        def on_step_inject(uc, addr, size, _):
            if arm_inject[0] and not injected[0]:
                arm_inject[0] = False
                assert struct.unpack('<I', uc.mem_read(0x02880008, 4))[0] == 0
                injected[0] = True
                # Write txn B context: pending=1(QUEUED), gen=2, seq=42, route=8, pid=0x4173
                uc.mem_write(0x02880008, struct.pack('<5I', 1, 2, 42, 8, 0x4173))

        h.uc.hook_add(UC_HOOK_MEM_WRITE, on_pending_write, begin=0x02880008, end=0x0288000B)
        h.uc.hook_add(UC_HOOK_CODE, on_step_inject)
        h.hooks[h.native_addrs['send']] = on_send
        h.hooks[h.native_addrs['event_done_native']] = lambda hh: hh.ret(0)
        h.hooks[h.native_addrs['idle']] = lambda hh: hh.ret(1)     # busy
        h.hooks[h.native_addrs['reserve']] = lambda hh: hh.ret(1)  # reserve fails

        # Pre-populate txn A: seq=41, route=7, pid=0x4173, gen=1
        pending_a = 2 if scenario == 'event_done' else 1  # APPLIED vs QUEUED
        h.uc.mem_write(0x02880008, struct.pack('<5I', pending_a, 1, 41, 7, 0x4173))

        ev_addr = h.SCRATCH + 0x100
        h.uc.mem_write(ev_addr, struct.pack('<5I', 0x8206, 41, 0x50434252, 1, 0))

        if scenario == 'event_done':
            h.run(h.veneers['cp_event_done'], regs={UC_ARM_REG_R4: ev_addr})
            expected_status = 0xF000
        else:
            capcon_addr = h.SCRATCH + 0x200
            h.uc.mem_write(capcon_addr, struct.pack('<4I', 0, h.SCRATCH + 0x300, 0, h.SCRATCH + 0x340))
            h.run(h.veneers['cp_event_entry'],
                  regs={UC_ARM_REG_R4: ev_addr, UC_ARM_REG_R5: capcon_addr},
                  stop_at=h.native_addrs['event_exit'])
            expected_status = 0xF001

        assert injected[0], f'{scenario}: preemption hook did not trigger on IDLE release'
        assert len(sent) == 1
        words, route = sent[0]
        assert (words[1], route, words[2]) == (41, 7, expected_status), (
            f'{scenario}: expected A reply (seq=41, route=7, status={hex(expected_status)}), '
            f'got ({words[1]}, {route}, {hex(words[2])})'
        )
        pending_after = struct.unpack('<I', h.uc.mem_read(0x02880008, 4))[0]
        assert pending_after == 1, f'{scenario}: txn B pending was wiped to {pending_after}, expected QUEUED (1)'


def test_cp_vdf_token_lifecycle_all_six_scenarios():
    """Finding 3: Check all 6 VDF token scenarios (non-pool, occupied slot, realloc, dup stage 4/6)."""
    compiled = compile_precapture()
    h, dev_addr, vdf_calls = _setup_vdf_harness(compiled['cp'])
    frame_a = h.SCRATCH + 0x1000
    frame_b = h.SCRATCH + 0x8000
    # Ensure frame_b + 0x66EC fits in SCRATCH
    h.uc.mem_map(h.SCRATCH + 0x10000, 0x10000)

    # 1. Non-pool handle (misaligned / out of 500-slot range): must NOT run early VDF, falls back to native
    bad_handle = 0x01A31F4C + 4
    _write_precache_handle(h, bad_handle, frame_a, stage=4, tag=0x1111)
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: bad_handle},
          stop_at=h.native_addrs['capture_done_orig'])
    assert vdf_calls == [], 'Non-pool handle must not trigger early VDF'

    # 2. Valid Stage 4 -> Duplicate Stage 4 -> Stage 6: VDF must run exactly once
    handle_0 = 0x01A31F4C + 10 * 68
    _write_precache_handle(h, handle_0, frame_a, stage=4, tag=0x2222)
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0}) == 0
    assert vdf_calls == [dev_addr]
    # Duplicate Stage 4 on same (frame, tag): must NOT call VDF again, returns 0 early
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0}) == 0
    assert len(vdf_calls) == 1, 'Duplicate stage 4 must not re-run VDF finish'
    # Stage 6 claims token and skips VDF
    h.uc.mem_write(handle_0 + 0x20, struct.pack('<I', 6))
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0},
          stop_at=h.native_addrs['capture_done_job'])
    assert len(vdf_calls) == 1

    # 3. Duplicate Stage 6 on CONSUMED slot returns early (no double VDF/job),
    # while a different frame on the same slot still falls back to native path
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0}) == 0
    _write_precache_handle(h, handle_0, frame_b, stage=6, tag=0x9999)
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0},
          stop_at=h.native_addrs['capture_done_orig'])

    # 4. Occupied token slot (different frame): must NOT overwrite old token and must NOT run early VDF
    vdf_calls.clear()
    handle_1 = 0x01A31F4C + 11 * 68
    _write_precache_handle(h, handle_1, frame_a, stage=4, tag=0x3333)
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1}) == 0
    assert len(vdf_calls) == 1
    # Different frame_b arrives on same slot while frame_a's token is still occupied
    _write_precache_handle(h, handle_1, frame_b, stage=4, tag=0x4444)
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1},
          stop_at=h.native_addrs['capture_done_orig'])
    assert len(vdf_calls) == 1, 'Occupied slot conflict must not run early VDF'
    # Old token for frame_a must still be intact (not overwritten by frame_b)
    _write_precache_handle(h, handle_1, frame_a, stage=6, tag=0x3333)
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1},
          stop_at=h.native_addrs['capture_done_job'])

    # 5. Handle reallocation (cp_pool_allocate_clear): clears old token so new frame cannot claim it
    vdf_calls.clear()
    handle_2 = 0x01A31F4C + 12 * 68
    _write_precache_handle(h, handle_2, frame_a, stage=4, tag=0x5555)
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_2}) == 0
    assert len(vdf_calls) == 1
    h.run(h.veneers['cp_pool_allocate_clear'],
          regs={UC_ARM_REG_R6: 0x01A31F40, UC_ARM_REG_R5: handle_2},
          stop_at=h.native_addrs['pool_alloc_resume'])
    h.uc.mem_write(handle_2 + 0x20, struct.pack('<I', 6))
    h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_2},
          stop_at=h.native_addrs['capture_done_orig'])

    # 6. Uncommitted (RESERVED) token during in-flight VDF finish must NOT be claimable by stage 6
    slot_13_va = 0x02880040 + 13 * 8
    handle_3 = 0x01A31F4C + 13 * 68
    _write_precache_handle(h, handle_3, frame_a, stage=6, tag=0x6666)
    # Write RESERVED state (owner | 1, tag) directly as if Stage 4 is still inside finish(dev)
    h.uc.mem_write(slot_13_va, struct.pack('<2I', frame_a | 1, 0x6666))
    rc = h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_3})
    assert rc == 0
    # Token must transition RESERVED -> HANDOFF (owner | 2, tag), NOT trigger fallback VDF or premature job
    assert struct.unpack('<2I', h.uc.mem_read(slot_13_va, 8)) == (frame_a | 2, 0x6666)


def test_cp_vdf_stock_continuation_prevents_double_finish_and_premature_job():
    """Finding 7: Execute real official 0x00B15EA4..0x00B15EB2 continuation across all failure paths."""
    compiled = compile_precapture()
    h, dev_addr, vdf_calls, job_calls = _setup_vdf_harness(compiled['cp'], install_stock_continuation=True)
    h.uc.mem_map(h.SCRATCH + 0x10000, 0x10000)
    frame_a = h.SCRATCH + 0x1000

    # Case 1: Normal Stage 4 -> Stage 6 -> Duplicate Stage 6 (must execute finish once & job once)
    handle_0 = 0x01A31F4C + 20 * 68
    _write_precache_handle(h, handle_0, frame_a, stage=4, tag=0xAAAA)
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0}) == 0
    assert vdf_calls == [dev_addr] and job_calls == []

    h.uc.mem_write(handle_0 + 0x20, struct.pack('<I', 6))
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0}) == 0
    assert vdf_calls == [dev_addr] and job_calls == [handle_0] and h.job_stages == [6]

    # Duplicate Stage 6 must NOT fall back into 0x00B15EA4..0x00B15EB0 or enqueue a second job
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_0}) == 0
    assert len(vdf_calls) == 1, f'Duplicate Stage 6 re-ran VDF finish: total={len(vdf_calls)}'
    assert len(job_calls) == 1, f'Duplicate Stage 6 enqueued duplicate job: total={len(job_calls)}'

    # Case 2: Stage 4 completes, VDF gate flips to 1, then duplicate Stage 4 arrives
    vdf_calls.clear()
    job_calls.clear()
    handle_1 = 0x01A31F4C + 21 * 68
    _write_precache_handle(h, handle_1, frame_a, stage=4, tag=0xBBBB)
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1}) == 0
    assert len(vdf_calls) == 1 and job_calls == []
    h.uc.mem_write(0x01A53417, b'\x01')  # VDF gate changes after Stage 4 already ran
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1}) == 0
    assert len(vdf_calls) == 1, f'Gate-changed duplicate Stage 4 re-ran VDF: total={len(vdf_calls)}'
    assert job_calls == []
    h.uc.mem_write(0x01A53417, b'\x00')

    # Case 3: Stage 6 arrives while Stage 4 is inside finish(dev) (RESERVED -> HANDOFF -> commit runs job)
    vdf_calls.clear()
    job_calls.clear()
    handle_2 = 0x01A31F4C + 22 * 68
    slot_22_va = 0x02880040 + 22 * 8
    _write_precache_handle(h, handle_2, frame_a, stage=4, tag=0xCCCC)
    orig_vdf_hook = h.hooks[0x006E53B0]

    def on_vdf_with_concurrent_stage6(hh):
        # While Stage 4 is mid-finish, slot must be RESERVED (owner | 1)
        assert struct.unpack('<2I', hh.uc.mem_read(slot_22_va, 8)) == (frame_a | 1, 0xCCCC)
        # Simulate another core executing Stage 6 (transitions RESERVED -> HANDOFF, no VDF, no job yet)
        hh.uc.mem_write(slot_22_va, struct.pack('<2I', frame_a | 2, 0xCCCC))
        orig_vdf_hook(hh)

    h.hooks[0x006E53B0] = on_vdf_with_concurrent_stage6
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_2}) == 0
    h.hooks[0x006E53B0] = orig_vdf_hook
    # Stage 4 saw HANDOFF on commit -> published job right AFTER finish(dev) completed!
    assert vdf_calls == [dev_addr]
    assert job_calls == [handle_2]
    assert struct.unpack('<2I', h.uc.mem_read(slot_22_va, 8)) == (frame_a | 3, 0xCCCC)

    # Case 4: Stage 6 directly observing RESERVED must not run VDF or job prematurely
    vdf_calls.clear()
    job_calls.clear()
    handle_3 = 0x01A31F4C + 23 * 68
    slot_23_va = 0x02880040 + 23 * 8
    _write_precache_handle(h, handle_3, frame_a, stage=6, tag=0xDDDD)
    h.uc.mem_write(slot_23_va, struct.pack('<2I', frame_a | 1, 0xDDDD))
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_3}) == 0
    assert vdf_calls == [], f'Stage 6 during RESERVED must not run VDF: {vdf_calls}'
    assert job_calls == [], f'Stage 6 during RESERVED must not publish job prematurely: {job_calls}'
    assert struct.unpack('<2I', h.uc.mem_read(slot_23_va, 8)) == (frame_a | 2, 0xDDDD)


def test_cp_vdf_dual_context_preemption_before_and_after_reserve():
    """Finding 11: Real dual-stack/dual-context Unicorn preemption before & after pc_token_reserve."""
    compiled = compile_precapture()
    vtbl_slot_va = 0x00D28098 + 0x1C

    def new_dual_harness():
        h, dev_addr, vdf_calls, job_calls = _setup_vdf_harness(compiled['cp'], install_stock_continuation=True)
        h.uc.mem_map(h.SCRATCH + 0x10000, 0x10000)
        stack_s4 = h.STACK + 0xE000
        stack_s6 = h.STACK + 0x6000

        def run_stage6(handle_va):
            h.uc.mem_write(handle_va + 0x20, struct.pack('<I', 6))
            h.uc.reg_write(UC_ARM_REG_R0, handle_va)
            h.uc.reg_write(UC_ARM_REG_SP, stack_s6)
            h.uc.reg_write(UC_ARM_REG_LR, h.STOP | 1)
            h.uc.emu_start(h.veneers['cp_capture_done_token'] | 1, h.STOP, count=10000)
            assert (h.uc.reg_read(UC_ARM_REG_PC) & ~1) == h.STOP
            assert h.uc.reg_read(UC_ARM_REG_SP) == stack_s6

        def start_stage4(handle_va):
            h.uc.reg_write(UC_ARM_REG_R0, handle_va)
            h.uc.reg_write(UC_ARM_REG_SP, stack_s4)
            h.uc.reg_write(UC_ARM_REG_LR, h.STOP | 1)
            h.uc.emu_start(h.veneers['cp_capture_done_token'] | 1, h.STOP, count=10000)

        def resume_stage4(saved_ctx):
            h.uc.context_restore(saved_ctx)
            pc = h.uc.reg_read(UC_ARM_REG_PC)
            thumb_bit = 1 if (h.uc.reg_read(UC_ARM_REG_CPSR) & 0x20) else 0
            h.uc.emu_start(pc | thumb_bit, h.STOP, count=10000)
            assert (h.uc.reg_read(UC_ARM_REG_PC) & ~1) == h.STOP
            assert h.uc.reg_read(UC_ARM_REG_SP) == stack_s4
            assert h.uc.reg_read(UC_ARM_REG_R0) == 0

        return h, dev_addr, vdf_calls, job_calls, start_stage4, resume_stage4, run_stage6

    # 1. Preempt Stage 4 at native_cp_device_state_getter (BEFORE pc_token_reserve)
    h, _, vdf_calls, job_calls, start_s4, resume_s4, run_s6 = new_dual_harness()
    frame_a = h.SCRATCH + 0x1000
    handle_0 = 0x01A31F4C + 40 * 68
    slot_0 = 0x02880040 + 40 * 8
    _write_precache_handle(h, handle_0, frame_a, stage=4, tag=0x1010)
    orig_dev_get = h.hooks[h.native_addrs['dev_get']]
    paused_1 = [False]

    def pause_at_dev_get(hh):
        if not paused_1[0]:
            paused_1[0] = True
            hh.uc.emu_stop()
            return
        orig_dev_get(hh)

    h.hooks[h.native_addrs['dev_get']] = pause_at_dev_get
    start_s4(handle_0)
    assert paused_1[0]
    assert struct.unpack('<2I', h.uc.mem_read(slot_0, 8)) == (0, 0)
    s4_ctx = h.uc.context_save()
    h.hooks[h.native_addrs['dev_get']] = orig_dev_get
    run_s6(handle_0)
    assert len(vdf_calls) == 1 and len(job_calls) == 1
    assert struct.unpack('<2I', h.uc.mem_read(slot_0, 8)) == (frame_a | 3, 0x1010)
    resume_s4(s4_ctx)
    run_s6(handle_0)
    assert len(vdf_calls) == 1, f'Pre-reserve (getter) preemption ran VDF {len(vdf_calls)} times'
    assert len(job_calls) == 1, f'Pre-reserve (getter) preemption ran job {len(job_calls)} times'
    assert struct.unpack('<2I', h.uc.mem_read(slot_0, 8)) == (frame_a | 3, 0x1010)

    # 2. Preempt Stage 4 right after reading vtbl+0x1C (immediately BEFORE pc_token_reserve)
    h, _, vdf_calls, job_calls, start_s4, resume_s4, run_s6 = new_dual_harness()
    handle_1 = 0x01A31F4C + 41 * 68
    slot_1 = 0x02880040 + 41 * 8
    _write_precache_handle(h, handle_1, frame_a, stage=4, tag=0x2020)
    saw_vtbl = [False]
    paused_2 = [False]

    def on_vtbl_read(uc, access, addr, size, value, _):
        if addr == vtbl_slot_va:
            saw_vtbl[0] = True

    def on_code_pause(uc, addr, size, _):
        if saw_vtbl[0] and not paused_2[0]:
            cpsr = uc.reg_read(UC_ARM_REG_CPSR)
            it_state = ((cpsr >> 10) & 0x3F) | (((cpsr >> 25) & 0x3) << 6)
            if it_state == 0:
                paused_2[0] = True
                uc.emu_stop()

    hk_v = h.uc.hook_add(UC_HOOK_MEM_READ, on_vtbl_read, begin=vtbl_slot_va, end=vtbl_slot_va + 3)
    hk_c = h.uc.hook_add(UC_HOOK_CODE, on_code_pause)
    start_s4(handle_1)
    h.uc.hook_del(hk_v)
    h.uc.hook_del(hk_c)
    assert paused_2[0]
    assert struct.unpack('<2I', h.uc.mem_read(slot_1, 8)) == (0, 0)
    s4_ctx = h.uc.context_save()
    run_s6(handle_1)
    assert len(vdf_calls) == 1 and len(job_calls) == 1
    resume_s4(s4_ctx)
    run_s6(handle_1)
    assert len(vdf_calls) == 1, f'Pre-reserve (post-vtbl) preemption ran VDF {len(vdf_calls)} times'
    assert len(job_calls) == 1, f'Pre-reserve (post-vtbl) preemption ran job {len(job_calls)} times'
    assert struct.unpack('<2I', h.uc.mem_read(slot_1, 8)) == (frame_a | 3, 0x2020)

    # 3. Preempt Stage 4 inside finish(dev) (AFTER RESERVED) with real Stage 6 execution
    h, _, vdf_calls, job_calls, start_s4, resume_s4, run_s6 = new_dual_harness()
    handle_2 = 0x01A31F4C + 42 * 68
    slot_2 = 0x02880040 + 42 * 8
    _write_precache_handle(h, handle_2, frame_a, stage=4, tag=0x3030)
    orig_vdf = h.hooks[0x006E53B0]
    paused_3 = [False]

    def pause_at_vdf(hh):
        if not paused_3[0]:
            paused_3[0] = True
            hh.uc.emu_stop()
            return
        orig_vdf(hh)

    h.hooks[0x006E53B0] = pause_at_vdf
    start_s4(handle_2)
    assert paused_3[0]
    assert struct.unpack('<2I', h.uc.mem_read(slot_2, 8)) == (frame_a | 1, 0x3030)
    s4_ctx = h.uc.context_save()
    h.hooks[0x006E53B0] = orig_vdf
    run_s6(handle_2)
    assert vdf_calls == [] and job_calls == []
    assert struct.unpack('<2I', h.uc.mem_read(slot_2, 8)) == (frame_a | 2, 0x3030)
    resume_s4(s4_ctx)
    run_s6(handle_2)
    assert len(vdf_calls) == 1 and len(job_calls) == 1
    assert struct.unpack('<2I', h.uc.mem_read(slot_2, 8)) == (frame_a | 3, 0x3030)

    # 4. Ordinary non-precache frame (capture_type != 2): Stage 6 preserves stock native path
    #    and leaves token slot EMPTY (0).
    h, _, vdf_calls, job_calls, _, _, _ = new_dual_harness()
    handle_3 = 0x01A31F4C + 43 * 68
    slot_3 = 0x02880040 + 43 * 8
    _write_precache_handle(h, handle_3, frame_a, stage=6, tag=0x4040)
    h.uc.mem_write(frame_a + 0x66E8, struct.pack('<I', 1))  # ordinary capture_type=1
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_3}) == 0
    assert len(vdf_calls) == 1 and len(job_calls) == 1
    assert struct.unpack('<2I', h.uc.mem_read(slot_3, 8)) == (0, 0)


def test_cp_vdf_preempt_after_initial_token_read_and_gate_fallback():
    """Finding 14: Stage 4 preempted right after initial token read must not bypass CAS into native VDF."""
    compiled = compile_precapture()
    h, dev_addr, vdf_calls, job_calls = _setup_vdf_harness(compiled['cp'], install_stock_continuation=True)
    h.uc.mem_map(h.SCRATCH + 0x10000, 0x10000)
    stack_s4 = h.STACK + 0xE000
    stack_s6 = h.STACK + 0x6000
    frame_a = h.SCRATCH + 0x1000
    handle_0 = 0x01A31F4C + 50 * 68
    slot_0 = 0x02880040 + 50 * 8
    _write_precache_handle(h, handle_0, frame_a, stage=4, tag=0x5050)

    saw_slot_read = [False]
    paused = [False]

    def on_slot_read(uc, access, addr, size, value, _):
        if not paused[0]:
            saw_slot_read[0] = True

    def on_code_pause(uc, addr, size, _):
        if saw_slot_read[0] and not paused[0]:
            cpsr = uc.reg_read(UC_ARM_REG_CPSR)
            it_state = ((cpsr >> 10) & 0x3F) | (((cpsr >> 25) & 0x3) << 6)
            if it_state == 0:
                paused[0] = True
                uc.emu_stop()

    hk_s = h.uc.hook_add(UC_HOOK_MEM_READ, on_slot_read, begin=slot_0, end=slot_0 + 7)
    hk_c = h.uc.hook_add(UC_HOOK_CODE, on_code_pause)
    h.uc.reg_write(UC_ARM_REG_R0, handle_0)
    h.uc.reg_write(UC_ARM_REG_SP, stack_s4)
    h.uc.reg_write(UC_ARM_REG_LR, h.STOP | 1)
    h.uc.emu_start(h.veneers['cp_capture_done_token'] | 1, h.STOP, count=10000)
    h.uc.hook_del(hk_s)
    h.uc.hook_del(hk_c)
    assert paused[0]
    s4_ctx = h.uc.context_save()

    # Preempting Stage 6 sets stage=6 and claims EMPTY -> CONSUMED + runs native finish & job
    h.uc.mem_write(handle_0 + 0x20, struct.pack('<I', 6))
    h.uc.reg_write(UC_ARM_REG_R0, handle_0)
    h.uc.reg_write(UC_ARM_REG_SP, stack_s6)
    h.uc.reg_write(UC_ARM_REG_LR, h.STOP | 1)
    h.uc.emu_start(h.veneers['cp_capture_done_token'] | 1, h.STOP, count=10000)
    assert len(vdf_calls) == 1 and len(job_calls) == 1

    # Resume Stage 4 -> MUST NOT bypass CAS into 0x00B15EA4 (must stay finish=1, job=1)
    h.uc.context_restore(s4_ctx)
    pc = h.uc.reg_read(UC_ARM_REG_PC)
    thumb_bit = 1 if (h.uc.reg_read(UC_ARM_REG_CPSR) & 0x20) else 0
    h.uc.emu_start(pc | thumb_bit, h.STOP, count=10000)
    assert (h.uc.reg_read(UC_ARM_REG_PC) & ~1) == h.STOP
    assert len(vdf_calls) == 1, f'after-owned-read preemption ran VDF {len(vdf_calls)} times'
    assert len(job_calls) == 1, f'after-owned-read preemption ran job {len(job_calls)} times'
    assert struct.unpack('<2I', h.uc.mem_read(slot_0, 8)) == (frame_a | 3, 0x5050)

    # Finding 17: Gate-closed Stage 4 fallback must preserve upstream semantics:
    # Stage 4 leaves slot EMPTY@epoch and runs native path (job@stage=4), then Stage 6
    # ALSO runs its own native completion (job@stage=6) -> finish=2, job=2, job@stage=[4, 6].
    vdf_calls.clear()
    job_calls.clear()
    h.job_stages.clear()
    handle_1 = 0x01A31F4C + 52 * 68
    slot_1 = 0x02880040 + 52 * 8
    _write_precache_handle(h, handle_1, frame_a, stage=4, tag=0x5252)
    h.uc.mem_write(0x01A53417, b'\x01')  # close VDF gate -> forces Stage 4 fallback path
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1}) == 0
    assert len(vdf_calls) == 1 and len(job_calls) == 1 and h.job_stages == [4]
    assert struct.unpack('<2I', h.uc.mem_read(slot_1, 8)) == (0, 0)  # slot stays EMPTY@epoch
    h.uc.mem_write(handle_1 + 0x20, struct.pack('<I', 6))
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_1}) == 0
    assert len(vdf_calls) == 2 and len(job_calls) == 2 and h.job_stages == [4, 6]
    assert struct.unpack('<2I', h.uc.mem_read(slot_1, 8)) == (frame_a | 3, 0x5252)


def test_cp_vdf_handle_reallocation_before_cas_never_pollutes_new_frame():
    """Finding 15: Handle reallocation right before token CAS must not plant old A into B's slot."""
    compiled = compile_precapture()
    h, dev_addr, vdf_calls, job_calls = _setup_vdf_harness(compiled['cp'], install_stock_continuation=True)
    h.uc.mem_map(h.SCRATCH + 0x10000, 0x10000)
    stack_s4 = h.STACK + 0xE000
    stack_alloc = h.STACK + 0x6000
    frame_a = h.SCRATCH + 0x1000
    frame_b = h.SCRATCH + 0x8000
    handle_va = 0x01A31F4C + 51 * 68
    slot_va = 0x02880040 + 51 * 8
    vtbl_slot_va = 0x00D28098 + 0x1C

    _write_precache_handle(h, handle_va, frame_a, stage=4, tag=0x13)
    saw_vtbl = [False]
    paused = [False]

    def on_vtbl_read(uc, access, addr, size, value, _):
        if addr == vtbl_slot_va:
            saw_vtbl[0] = True

    def on_code_pause(uc, addr, size, _):
        if saw_vtbl[0] and not paused[0]:
            cpsr = uc.reg_read(UC_ARM_REG_CPSR)
            it_state = ((cpsr >> 10) & 0x3F) | (((cpsr >> 25) & 0x3) << 6)
            if it_state == 0:
                paused[0] = True
                uc.emu_stop()

    hk_v = h.uc.hook_add(UC_HOOK_MEM_READ, on_vtbl_read, begin=vtbl_slot_va, end=vtbl_slot_va + 3)
    hk_c = h.uc.hook_add(UC_HOOK_CODE, on_code_pause)
    h.uc.reg_write(UC_ARM_REG_R0, handle_va)
    h.uc.reg_write(UC_ARM_REG_SP, stack_s4)
    h.uc.reg_write(UC_ARM_REG_LR, h.STOP | 1)
    h.uc.emu_start(h.veneers['cp_capture_done_token'] | 1, h.STOP, count=10000)
    h.uc.hook_del(hk_v)
    h.uc.hook_del(hk_c)
    assert paused[0]
    s4_ctx = h.uc.context_save()

    # Reallocate handle A -> B via real cp_pool_allocate_clear while Stage 4(A) is paused right before CAS
    h.uc.reg_write(UC_ARM_REG_R6, 0x01A31F40)
    h.uc.reg_write(UC_ARM_REG_R5, handle_va)
    h.uc.reg_write(UC_ARM_REG_SP, stack_alloc)
    h.uc.reg_write(UC_ARM_REG_LR, h.STOP | 1)
    h.uc.emu_start(h.veneers['cp_pool_allocate_clear'] | 1, h.native_addrs['pool_alloc_resume'], count=10000)
    assert (h.uc.reg_read(UC_ARM_REG_PC) & ~1) == h.native_addrs['pool_alloc_resume']
    _write_precache_handle(h, handle_va, frame_b, stage=4, tag=0x14)

    # Resume stale Stage 4(A): must NOT run VDF, must NOT publish B's job, must NOT pollute B's slot
    h.uc.context_restore(s4_ctx)
    pc = h.uc.reg_read(UC_ARM_REG_PC)
    thumb_bit = 1 if (h.uc.reg_read(UC_ARM_REG_CPSR) & 0x20) else 0
    h.uc.emu_start(pc | thumb_bit, h.STOP, count=10000)
    assert (h.uc.reg_read(UC_ARM_REG_PC) & ~1) == h.STOP
    assert vdf_calls == [], f'Stale Stage 4(A) ran VDF after reallocation: {vdf_calls}'
    assert job_calls == [], f'Stale Stage 4(A) published job on recycled handle B: {job_calls}'
    slot_low, slot_high = struct.unpack('<2I', h.uc.mem_read(slot_va, 8))
    assert slot_low == 0, f'Stale Stage 4(A) polluted Frame B slot: ({hex(slot_low)}, {hex(slot_high)})'

    # Frame B's own Stage 4 -> Stage 6 lifecycle must work cleanly afterward
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_va}) == 0
    assert vdf_calls == [dev_addr] and job_calls == []
    h.uc.mem_write(handle_va + 0x20, struct.pack('<I', 6))
    assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_va}) == 0
    assert vdf_calls == [dev_addr] and job_calls == [handle_va]


def _write_route_frame(h, handle_va, frame_va, *, stage, tag, cap_mode=1, field_617c=0x08, committed=False):
    """Hi/Mid-like frame: fields differ from the Hi+ record (bb4/9ed/6078/617C bit 3)."""
    _write_precache_handle(h, handle_va, frame_va, stage=stage, tag=tag)
    h.uc.mem_write(frame_va + 0x210, struct.pack('<I', cap_mode))
    h.uc.mem_write(frame_va + 0xBB4, struct.pack('<I', 4))
    h.uc.mem_write(frame_va + 0x9ED, b'\x01')
    h.uc.mem_write(frame_va + 0x6078, struct.pack('<I', 0))
    h.uc.mem_write(frame_va + 0x617C, struct.pack('<I', field_617c))
    h.uc.mem_write(frame_va + 0x66EC, struct.pack('<I', 5 if committed else 0xFFFFFFFF))


def test_cp_native_route_gives_hi_and_mid_frames_one_finish_and_one_job():
    """E2: CapMode-1 type-2 frames take the early path whether or not they are committed.

    A committed Hi frame must not run the native finish + job at both Stage 4 and Stage 6
    (the full-press hard hang on 3.13). Frames whose stage-6 route has no VDF stay native.
    """
    compiled = compile_precapture()
    h, dev_addr, vdf_calls, job_calls = _setup_vdf_harness(compiled['cp'], install_stock_continuation=True)
    h.uc.mem_map(h.SCRATCH + 0x10000, 0x10000)
    frame = h.SCRATCH + 0x1000

    def reset():
        vdf_calls.clear()
        job_calls.clear()
        h.job_stages.clear()

    # 1. Buffered and committed CapMode-1 frames: one finish at Stage 4, one job at Stage 6.
    for slot, committed in ((40, False), (41, True)):
        reset()
        handle = 0x01A31F4C + slot * 68
        _write_route_frame(h, handle, frame, stage=4, tag=0x4040 + slot, committed=committed)
        assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle}) == 0
        assert vdf_calls == [dev_addr] and job_calls == [], f'committed={committed}'
        h.uc.mem_write(handle + 0x20, struct.pack('<I', 6))
        assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle}) == 0
        assert vdf_calls == [dev_addr] and job_calls == [handle] and h.job_stages == [6], f'committed={committed}'

    # 2. Lo CapMode 0x1A and classifier route 7 ((617C & 7) != 0): native finish + job at Stage 4.
    for slot, kwargs in ((42, dict(cap_mode=0x1A)), (43, dict(field_617c=0x04))):
        reset()
        handle = 0x01A31F4C + slot * 68
        _write_route_frame(h, handle, frame, stage=4, tag=0x4040 + slot, **kwargs)
        assert h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle}) == 0
        assert vdf_calls == [dev_addr] and job_calls == [handle] and h.job_stages == [4], kwargs

    # 3. Lamp filter follows the same route condition.
    resumed = []
    h.hooks[h.native_addrs['lamp_resume']] = lambda hh: (resumed.append(1), hh.uc.reg_write(UC_ARM_REG_PC, hh.STOP | 1))
    handle = 0x01A31F4C + 44 * 68
    for kwargs, expect_resume in ((dict(committed=True), []), (dict(cap_mode=0x1A), [1])):
        resumed.clear()
        _write_route_frame(h, handle, frame, stage=4, tag=0x4242, **kwargs)
        h.run(h.veneers['precache_exposure_filter'], regs={UC_ARM_REG_R0: handle}, stop_at=h.STOP)
        assert resumed == expect_resume, f'{kwargs}: stock resume {resumed}'


def test_cp_frame_null_and_alignment_guards_before_dereference():
    """Finding 8 & 12: Patch code must never dereference null or non-4-byte-aligned frame pointers."""
    compiled = compile_precapture()
    h, dev_addr, vdf_calls = _setup_vdf_harness(compiled['cp'])
    handle_va = 0x01A31F4C + 30 * 68
    bad_reads = []

    def on_bad_read(uc, access, addr, size, value, _):
        bad_reads.append(addr)

    hk_low = h.uc.hook_add(UC_HOOK_MEM_READ, on_bad_read, begin=0x0, end=0xFFFF)
    hk_scr = h.uc.hook_add(UC_HOOK_MEM_READ, on_bad_read, begin=h.SCRATCH, end=h.SCRATCH + 0xFFFF)
    try:
        for bad_frame in (0, h.SCRATCH + 1, h.SCRATCH + 2, h.SCRATCH + 3):
            bad_reads.clear()
            # Stage 4: must not read bad_frame+0x66e8 or bad_frame+0x208; falls through safely
            h.uc.mem_write(handle_va, struct.pack('<I', bad_frame))
            h.uc.mem_write(handle_va + 0x20, struct.pack('<I', 4))
            h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_va},
                  stop_at=h.native_addrs['capture_done_orig'])
            assert vdf_calls == []
            assert bad_reads == [], f'Stage 4 dereferenced bad frame {hex(bad_frame)}: {bad_reads}'

            # Stage 6: must not read bad_frame+0x208 or bad_frame+0x66e8; falls through safely
            h.uc.mem_write(handle_va + 0x20, struct.pack('<I', 6))
            h.run(h.veneers['cp_capture_done_token'], regs={UC_ARM_REG_R0: handle_va},
                  stop_at=h.native_addrs['capture_done_orig'])
            assert bad_reads == [], f'Stage 6 dereferenced bad frame {hex(bad_frame)}: {bad_reads}'

            # Lamp filter: patch code itself must not read bad_frame before handing back to native
            h.uc.mem_write(handle_va + 0x20, struct.pack('<I', 4))
            h.run(h.veneers['precache_exposure_filter'], regs={UC_ARM_REG_R0: handle_va},
                  stop_at=h.native_addrs['lamp_resume'])
            assert bad_reads == [], f'Lamp filter dereferenced bad frame {hex(bad_frame)}: {bad_reads}'
    finally:
        h.uc.hook_del(hk_low)
        h.uc.hook_del(hk_scr)


def test_cp_capmode_fold_routes_lo_precapture_through_capmode_1():
    """Capture-start fold for precapture requests (hook 0x0047511C).

    Lo (CapMode 0x1A) becomes CapMode 1, and in CapMode 1 the Hi/Mid speed codes (0/1)
    become 2, the code path Lo proved smooth on hardware. The hook hands the folded
    CapMode back in r0, writes both request fields, and leaves other requests untouched.
    """
    compiled = compile_precapture()
    h = CPHarness(compiled['cp'])
    resume = 0x00475120
    h.uc.mem_map(_align_down(resume), 0x1000)
    ctx = h.SCRATCH + 0x2000
    cases = (
        # cap, speed, D8F -> cap, speed
        (0x1A, 2, 1, 0x01, 2),   # Lo + precapture -> CapMode 1
        (0x1A, 2, 0, 0x1A, 2),   # Lo without precapture -> native
        (0x01, 0, 1, 0x01, 2),   # Hi + precapture -> speed code 2
        (0x01, 1, 1, 0x01, 2),   # Mid + precapture -> speed code 2
        (0x01, 3, 1, 0x01, 3),   # Hi+ unchanged
        (0x01, 0, 0, 0x01, 0),   # Hi without precapture -> native
        (0x21, 0, 1, 0x21, 0),   # Sony folds 0x21 itself right after the hook
        (0x17, 1, 1, 0x17, 1),
    )
    for cap_mode, speed, d8f, expect_cap, expect_speed in cases:
        h.uc.mem_write(ctx + 0x148, struct.pack('<I', speed))
        h.uc.mem_write(ctx + 0x158, struct.pack('<I', cap_mode))
        h.uc.mem_write(ctx + 0xD8F, bytes([d8f]))
        regs = {UC_ARM_REG_R6: ctx, UC_ARM_REG_R1: 0x1111, UC_ARM_REG_R2: 0x2222, UC_ARM_REG_R3: 0x3333}
        sp0 = h.STACK + 0xE000
        r0 = h.run(h.veneers['cp_capmode_fold'], regs=regs, stop_at=resume)
        got_cap, = struct.unpack('<I', bytes(h.uc.mem_read(ctx + 0x158, 4)))
        got_speed, = struct.unpack('<I', bytes(h.uc.mem_read(ctx + 0x148, 4)))
        assert (r0, got_cap, got_speed) == (expect_cap, expect_cap, expect_speed), \
            f'CapMode {cap_mode:#x} speed {speed} D8F={d8f}'
        assert h.uc.reg_read(UC_ARM_REG_SP) == sp0
        assert [h.uc.reg_read(r) for r in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R6)] == \
            [0x1111, 0x2222, 0x3333, ctx]


def test_cp_lo_interval_fills_capmode1_speed2_row():
    """Speed-2 branches of the CapMode-1 interval switches in 0x004A0264.

    The user's speed lives in CAM+0x128 (the fold only rewrites the request copy). For
    Hi/Mid the hooks jump to Sony's own Hi/Mid branches; for Lo the first switch returns
    Sony's Lo table 0x0110F5E8[r6][r5] (or 333 ms) and the second keeps its native Lo case.
    """
    compiled = compile_precapture()
    h = CPHarness(compiled['cp'])
    for va in (0x004A0306, 0x0110F000, 0x01AC5000, 0x0165A000):
        h.uc.mem_map(_align_down(va), 0x1000)
    h.uc.mem_write(_align_down(0x004A0306), b'\xff\xde' * 0x800)   # udf: a wrong path faults
    native_ms = 0x01AC56DE
    h.uc.mem_write(native_ms, struct.pack('<H', 320))
    h.uc.mem_write(0x0110F5E8, struct.pack('<II', native_ms, 0))      # row 0: col 0 set, col 1 empty
    cam_speed = 0x0165A720 + 0x128

    def run(hook, user_speed, stop, row=0, col=0):
        h.uc.mem_write(cam_speed, struct.pack('<I', user_speed))
        sp0 = h.STACK + 0xE000
        regs = {UC_ARM_REG_R6: row, UC_ARM_REG_R5: col, UC_ARM_REG_R1: 0x1111, UC_ARM_REG_R2: 0x2222, UC_ARM_REG_R3: 0x3333}
        r0 = h.run(h.veneers[hook], regs=regs, stop_at=stop)
        assert h.uc.reg_read(UC_ARM_REG_SP) == sp0
        assert [h.uc.reg_read(r) for r in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R5, UC_ARM_REG_R6)] == \
            [0x1111, 0x2222, 0x3333, col, row]
        return r0

    # First switch (0x004A0370): Hi/Mid -> Sony's case 0/1 code; Lo -> Lo row value at 0x004A0306.
    run('cp_lo_interval', 0, 0x004A0382)
    run('cp_lo_interval', 1, 0x004A03CC)
    for row, col, expect in ((0, 0, 320), (0, 1, 333), (2, 1, 333), (3, 0, 333)):
        assert run('cp_lo_interval', 2, 0x004A0306, row, col) == expect, f'row {row} col {col}'
    # Second switch (0x004A0392): Hi/Mid -> Sony's case 0/1 code; Lo -> native case 2 continues.
    run('cp_lo_interval_alt', 0, 0x004A039A)
    run('cp_lo_interval_alt', 1, 0x004A0420)
    assert run('cp_lo_interval_alt', 2, 0x004A043A) == 0x0000F5E8
