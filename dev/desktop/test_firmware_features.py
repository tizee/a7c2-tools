"""Feature dependencies and byte ownership are checked before image editing."""
import pytest
from desktopapp import firmwarefeatures,firmwarelocal


@pytest.mark.parametrize('args',[
    dict(voice_cleanup=False),dict(ssh=True,custom_looks=False),
    dict(preset_pack='pack',custom_looks=False),dict(looks=[{}],custom_looks=False)])
def test_unsupported_dependency_never_creates_a_candidate(tmp_path,args):
    out=tmp_path/'build'
    with pytest.raises(ValueError):firmwarelocal.build(dict(sony_firmware='unused',workspace=str(out),**args),tmp_path)
    assert not out.exists()


def test_precapture_options_and_sound_coexistence(tmp_path):
    dummy = tmp_path / 'clip.wav'
    dummy.write_bytes(b'RIFF')
    # Standalone precapture, looks+precapture, and default/electronic/mechanical/both sound all coexist.
    assert firmwarefeatures.options(dict(precapture=True, custom_looks=False))['precapture'] is True
    assert firmwarefeatures.options(dict(precapture=True, custom_looks=True, vertical=True, ssh=True))['precapture'] is True
    default_snd = firmwarefeatures.options(dict(precapture=True, sound=True, custom_looks=True))
    assert default_snd['precapture'] is True and default_snd['sound'] is True
    for sel in ('mechanical', 'electronic', 'both'):
        opt = firmwarefeatures.options(dict(precapture=True, sound=True, custom_sound=dict(source=str(dummy), selection=sel)))
        assert opt['precapture'] is True and opt['sound'] is True


@pytest.mark.parametrize('vertical',[False,True])
@pytest.mark.parametrize('sound',[False,True])
@pytest.mark.parametrize('custom',[False,True])
def test_independent_selections_and_mandatory_voice_cleanup(vertical,sound,custom):
    result=firmwarefeatures.options(dict(vertical=vertical,sound=sound,custom_looks=custom,ssh=custom))
    assert result['vertical']==vertical and result['sound']==sound and result['custom_looks']==custom
    assert result['voice_cleanup'] and not result['precapture']


def test_overlapping_features_fail_without_partly_applying_the_second():
    plan=firmwarefeatures.Composition({'cpapp-b.bin':bytes(40)})
    plan.apply('look',{'cpapp-b.bin':b'\1'+bytes(39)})
    # A nearby unchanged byte is not owned merely because difference spans coalesce it.
    plan.apply('sound',{'cpapp-b.bin':b'\1\2'+bytes(38)})
    before=dict(plan.current)
    with pytest.raises(ValueError,match='look'):
        plan.apply('other',{'cpapp-b.bin':b'\3\2\4'+bytes(37)})
    assert plan.current==before and len(plan.rows)==2


def test_gui_precapture_option_and_sound_coexistence(tmp_path):
    from unittest.mock import patch
    from PySide6 import QtWidgets as W
    from desktopapp import window

    W.QApplication.instance() or W.QApplication([])
    with patch.object(window,'load_settings',return_value={}):
        view=window.Window()
    try:
        # Default: precapture checkbox is present, enabled, and checked with its note shown.
        assert hasattr(view,'local_precapture') and view.local_precapture.isEnabled()
        assert view.local_precapture.isChecked()
        assert not view.local_precapture_note.isHidden()
        assert view.firmware_args()['precapture'] is True
        view.local_precapture.setChecked(False)
        assert view.local_precapture_note.isHidden()
        assert view.firmware_args()['precapture'] is False

        # Enabling precapture keeps default/electronic/mechanical sound enabled and passes options().
        view.local_precapture.setChecked(True)
        assert view.firmware_args()['precapture'] is True
        assert not view.local_precapture_note.isHidden()
        assert view.local_sound.isChecked()
        assert view.local_default_sound.isEnabled() and view.firmware_sound_electronic.isEnabled()
        assert firmwarefeatures.options(view.firmware_args())['precapture'] is True

        # Custom electronic + mechanical sound with precapture produces valid selection='both'.
        wav=tmp_path/'shutter.wav'
        wav.write_bytes(b'RIFF')
        view.local_custom_sound.setChecked(True)
        view.firmware_sound_electronic.setChecked(True)
        view.firmware_sound_mechanical.setChecked(True)
        view.fields['firmware_sound_source'].setText(str(wav))
        args=view.firmware_args()
        assert args['precapture'] is True and args['sound'] is True and args['custom_sound']['selection']=='both'
        assert firmwarefeatures.options(args)['precapture'] is True

        # Unchecking precapture hides the experimental note cleanly.
        view.local_precapture.setChecked(False)
        assert view.firmware_args()['precapture'] is False
        assert view.local_precapture_note.isHidden()
    finally:
        view.close()


def test_precapture_zig_prefers_bundled_ziglang_deterministically(monkeypatch):
    """Finding 21 & 23: find_zig_command() prefers bundled ziglang over PATH zig for reproducible output."""
    import shutil
    from precapture import build_native

    monkeypatch.delenv('A7C2_ZIG', raising=False)
    # Even if PATH contains another zig, default resolution picks bundled ziglang first.
    monkeypatch.setattr(shutil, 'which', lambda _name: '/opt/fake/zig')
    cmd = build_native.find_zig_command()
    assert cmd and 'ziglang' in ' '.join(cmd)
    # Explicit A7C2_ZIG / --zig still overrides bundled ziglang when requested.
    monkeypatch.setattr(shutil, 'which', lambda name: cmd[0] if name == 'custom-zig' else None)
    assert build_native.find_zig_command('custom-zig') == [cmd[0]]


def test_precapture_sound_mute_guard_checks_full_20_byte_window():
    """Finding 22: verify_sound_mute_guard() checks full 0x39354E..0x393562 including movw #0x66e8."""
    import precapture as pc_mod

    off = pc_mod.CP_PREBUFFER_MUTE_GUARD_OFFSET
    guard = pc_mod.CP_PREBUFFER_MUTE_GUARD_BYTES
    assert off == 0x39354E and len(guard) == 20
    cp = bytearray(off + len(guard) + 16)
    cp[off:off + len(guard)] = guard
    pc_mod.verify_sound_mute_guard(cp)
    # Tampering the opening movw r0,#0x66e8 (byte 0 at 0x39354E) must fail loudly.
    cp[off] ^= 0x01
    with pytest.raises(ValueError, match='mute guard'):
        pc_mod.verify_sound_mute_guard(cp)
    # Truncated CP must fail loudly.
    with pytest.raises(ValueError, match='truncated'):
        pc_mod.verify_sound_mute_guard(bytes(16))
