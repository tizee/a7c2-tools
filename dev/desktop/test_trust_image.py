"""Behavioral tests for AArch64 updater key-pin patching using synthetic ELF fixtures."""
import hashlib
import struct
import pytest
from desktopapp import trust_image


def _bl(pc: int, target: int) -> int:
    return 0x94000000 | (((target - pc) // 4) & 0x03ffffff)


def _cbz_w0(pc: int, target: int) -> int:
    return 0x34000000 | ((((target - pc) // 4) & 0x7ffff) << 5)


def _synthetic_aarch64_elf(
    *,
    e_machine: int = 183,
    reg_setup=(0xaa1303e1, 0xaa1703e0),
    pad_nops: int = 18,
) -> bytes:
    """Build a minimal 64-bit ELF with PT_LOAD, .plt, .rela.plt, .dynsym, .strtab."""
    ehdr_size = 64
    phdr_size = 56
    shdr_size = 64
    base_va = 0x1000

    # PLT: 32-byte header + 3 entries * 16 bytes = 80 bytes at file offset 0x100
    plt_off = 0x100
    plt_va = base_va + plt_off
    plt_size = 32 + 3 * 16
    sha1_plt = plt_va + 32 + 0 * 16
    strncmp_plt = plt_va + 32 + 1 * 16
    munmap_plt = plt_va + 32 + 2 * 16

    # .text at file offset 0x200
    text_off = 0x200
    vk_va = base_va + text_off
    words = []
    # mov x1, x19; mov x0, x23; bl SHA1_Final
    words.extend(reg_setup)
    words.append(_bl(vk_va + 8, sha1_plt))
    # Original lookup region between entry (vk_va + 12) and reject
    for _ in range(pad_nops):
        words.append(0xd503201f)  # nop
    strncmp_pc = vk_va + 4 * len(words)
    words.append(_bl(strncmp_pc, strncmp_plt))
    cbz_pc = vk_va + 4 * len(words)
    reject_va = cbz_pc + 4
    success_va = reject_va + 8
    words.append(_cbz_w0(cbz_pc, success_va))
    # reject path (2 insns)
    words.append(0x52800020)  # mov w0, #1
    words.append(0xd65f03c0)  # ret
    # success path: bl munmap; mov w0, #0; ret
    words.append(_bl(success_va, munmap_plt))
    words.append(0x52800000)  # mov w0, #0
    words.append(0xd65f03c0)  # ret
    vk_bytes = struct.pack(f'<{len(words)}I', *words)

    sig_va = vk_va + len(vk_bytes)
    sig_bytes = struct.pack('<4I', 0xd503201f, 0x52800000, 0xd503201f, 0xd65f03c0)
    text_bytes = vk_bytes + sig_bytes
    load_end = text_off + len(text_bytes)

    # Strings for .shstrtab and .dynstr
    def build_strtab(names):
        buf = bytearray(b'\0')
        offsets = {}
        for name in names:
            offsets[name] = len(buf)
            buf.extend(name.encode('ascii') + b'\0')
        return bytes(buf), offsets

    dyn_names = [
        'SHA1_Final',
        'strncmp',
        'munmap',
        trust_image.VERIFY_KEY,
        trust_image.VERIFY_SIGNATURE,
    ]
    dynstr, dyn_off = build_strtab(dyn_names)
    sh_names = ['', '.text', '.plt', '.rela.plt', '.dynsym', '.dynstr', '.shstrtab']
    shstrtab, sh_off = build_strtab(sh_names[1:])

    # .dynsym: null symbol + 5 symbols (Elf64_Sym = 24 bytes: <IBBHQQ)
    syms = [struct.pack('<IBBHQQ', 0, 0, 0, 0, 0, 0)]
    for name, val, size in (
        ('SHA1_Final', 0, 0),
        ('strncmp', 0, 0),
        ('munmap', 0, 0),
        (trust_image.VERIFY_KEY, vk_va, len(vk_bytes)),
        (trust_image.VERIFY_SIGNATURE, sig_va, len(sig_bytes)),
    ):
        syms.append(struct.pack('<IBBHQQ', dyn_off[name], 0x12, 0, 1 if val else 0, val, size))
    dynsym = b''.join(syms)

    # .rela.plt: 3 Elf64_Rela entries (24 bytes: <QQq), pointing to sym indices 1, 2, 3
    rela_plt = b''.join(
        struct.pack('<QQq', plt_va + 32 + i * 16, ((i + 1) << 32) | 1026, 0)
        for i in range(3)
    )

    image = bytearray(load_end)
    image[text_off:load_end] = text_bytes

    def append_section(data: bytes) -> int:
        pad = (-len(image)) % 8
        image.extend(b'\0' * pad)
        off = len(image)
        image.extend(data)
        return off

    rela_off = append_section(rela_plt)
    dynsym_off = append_section(dynsym)
    dynstr_off = append_section(dynstr)
    shstr_off = append_section(shstrtab)
    pad = (-len(image)) % 8
    image.extend(b'\0' * pad)
    shoff = len(image)

    # Elf64_Phdr (56 bytes: <IIQQQQQQ)
    phdr = struct.pack('<IIQQQQQQ', 1, 5, 0, base_va, base_va, load_end, load_end, 0x1000)

    # Elf64_Shdr (64 bytes: <IIQQQQIIQQ)
    shdrs = [
        struct.pack('<IIQQQQIIQQ', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        struct.pack('<IIQQQQIIQQ', sh_off['.text'], 1, 6, vk_va, text_off, len(text_bytes), 0, 0, 4, 0),
        struct.pack('<IIQQQQIIQQ', sh_off['.plt'], 1, 6, plt_va, plt_off, plt_size, 0, 0, 16, 16),
        struct.pack('<IIQQQQIIQQ', sh_off['.rela.plt'], 4, 2, 0, rela_off, len(rela_plt), 4, 2, 8, 24),
        struct.pack('<IIQQQQIIQQ', sh_off['.dynsym'], 11, 2, 0, dynsym_off, len(dynsym), 5, 1, 8, 24),
        struct.pack('<IIQQQQIIQQ', sh_off['.dynstr'], 3, 2, 0, dynstr_off, len(dynstr), 0, 0, 1, 0),
        struct.pack('<IIQQQQIIQQ', sh_off['.shstrtab'], 3, 0, 0, shstr_off, len(shstrtab), 0, 0, 1, 0),
    ]
    image.extend(b''.join(shdrs))

    # Elf64_Ehdr (64 bytes)
    e_ident = b'\x7fELF\x02\x01\x01' + b'\0' * 9
    ehdr = e_ident + struct.pack(
        '<HHIQQQIHHHHHH',
        3, e_machine, 1, 0, ehdr_size, shoff, 0,
        ehdr_size, phdr_size, 1, shdr_size, len(shdrs), len(shdrs) - 1,
    )
    image[0:ehdr_size] = ehdr
    image[ehdr_size:ehdr_size + phdr_size] = phdr
    return bytes(image)


def test_pin_library_embeds_sha1_pin_and_keeps_verify_signature_untouched():
    raw = _synthetic_aarch64_elf()
    public = b'-----BEGIN PUBLIC KEY-----\nsynthetic-test-key\n-----END PUBLIC KEY-----\n'
    patched, report = trust_image.pin_library(raw, public)
    assert report['public_key_sha1'] == hashlib.sha1(public).hexdigest()
    assert report['original_signature_function_unchanged'] is True
    assert report['bytes'] == 76
    at = report['file_offset']
    assert patched[:at] == raw[:at]
    assert patched[at + 76:] == raw[at + 76:]
    assert patched[at + 56:at + 76] == hashlib.sha1(public).digest()

    # Re-pinning with a new public key must accept already-pinned instructions.
    second_key = b'-----BEGIN PUBLIC KEY-----\nsecond-synthetic-key\n-----END PUBLIC KEY-----\n'
    repatched, report2 = trust_image.pin_library(patched, second_key)
    assert report2['public_key_sha1'] == hashlib.sha1(second_key).hexdigest()
    assert repatched[at + 56:at + 76] == hashlib.sha1(second_key).digest()

    # Tampered installed instruction body must be rejected rather than overwritten.
    tampered = bytearray(patched)
    tampered[at + 8] ^= 1
    with pytest.raises(ValueError, match='instructions differ'):
        trust_image.pin_library(bytes(tampered), second_key)


def test_pin_library_rejects_wrong_architecture_registers_and_small_region():
    public = b'synthetic-public-key'
    with pytest.raises(ValueError, match='AArch64'):
        trust_image.pin_library(_synthetic_aarch64_elf(e_machine=62), public)
    with pytest.raises(ValueError, match='register contract'):
        trust_image.pin_library(_synthetic_aarch64_elf(reg_setup=(0xd503201f, 0xd503201f)), public)
    with pytest.raises(ValueError, match='does not fit'):
        trust_image.pin_library(_synthetic_aarch64_elf(pad_nops=2), public)
