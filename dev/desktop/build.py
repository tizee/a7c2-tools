"""Build on the native host; Windows output paths remain unchanged."""
import argparse
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from profilepack import files as profile_files, default_files, install_files

ROOT = Path(__file__).resolve().parents[2]


def make_dmg(output):
    output=Path(output).resolve()
    app=output/'A7C2Tools.app'
    if not app.is_dir():raise FileNotFoundError(app)
    target=output/('A7C2Tools-macOS-'+platform.machine()+'.dmg')
    # Temporary staging prevents files from older builds leaking into the DMG.
    with tempfile.TemporaryDirectory(prefix='a7c2-dmg-',dir=output) as temporary:
        staging=Path(temporary)
        shutil.copytree(app,staging/app.name,symlinks=True)
        (staging/'Applications').symlink_to('/Applications',target_is_directory=True)
        subprocess.run(['codesign','--verify','--deep','--strict',str(app)],check=True)
        subprocess.run(['hdiutil','create','-ov','-format','UDZO','-volname',
                        'A7C II Tools','-srcfolder',str(staging),str(target)],check=True)
    subprocess.run(['hdiutil','verify',str(target)],check=True)
    return target


def make_windows_zip(output):
    output=Path(output).resolve()
    bundle=output/'A7C2Tools'
    target=output/'A7C2Tools-Windows-x64.zip'
    library=install_files()
    profiles=output/'A7C2Tools/Profiles'
    if profiles.exists():
        profiles.resolve().relative_to(bundle)
        shutil.rmtree(profiles)
    for relative,source in library.items():
        dest=output/'A7C2Tools/Profiles'/relative
        dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,dest)
    shutil.copyfile(ROOT/'README.md',output/'A7C2Tools/README.md')
    shutil.copyfile(ROOT/'LICENSE',output/'A7C2Tools/LICENSE')
    (bundle/'_internal').mkdir(exist_ok=True)
    shutil.copyfile(ROOT/'README.md',bundle/'_internal'/'README.md')
    version={}
    exec((ROOT/'src/desktopapp/__init__.py').read_text(encoding='utf-8'),version)
    (bundle/'VERSION.txt').write_text('A7C II Tools '+version['VERSION']+'\nWindows: default six looks only\n',encoding='utf-8')
    for relative in ('Looks','_internal/desktop-assets/profile-library-v1',
                     '_internal/desktop-assets/creative-look-library-v2'):
        stale=output/'A7C2Tools'/relative
        if stale.exists():
            stale.resolve().relative_to(bundle)
            shutil.rmtree(stale)
    import filecmp
    internal=bundle/'_internal'
    duplicates={path.name for path in internal.glob('*.dll')
                if (internal/'torch/lib'/path.name).is_file()
                and filecmp.cmp(path,internal/'torch/lib'/path.name,shallow=False)}
    # Rebuild a fresh archive; append-updating leaves obsolete large entries behind.
    staging=target.with_name(target.name+'.new')
    with zipfile.ZipFile(staging,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as stream:
        for source in sorted((output/'A7C2Tools').rglob('*')):
            relative=source.relative_to(output/'A7C2Tools')
            # Users may save diagnostic ZIPs beside the executable. Never
            # redistribute those local files in the next development bundle.
            if relative.parts[0] not in ('A7C2Tools.exe','_internal','README.md','LICENSE','VERSION.txt','Looks'):continue
            if relative.parts[:3]==('_internal','desktop-assets','profile-library-v1'):continue
            if relative.parts[:3]==('_internal','desktop-assets','creative-look-library-v2'):continue
            if relative.parts[:3]==('_internal','desktop-assets','presets'):continue
            if len(relative.parts)==2 and relative.parts[0]=='_internal' and relative.name in duplicates:continue
            if relative.parts[0]=='Looks':continue
            if source.is_file():stream.write(source,source.relative_to(output))
        for relative,source in library.items():stream.write(source,'A7C2Tools/Profiles/'+relative)
    staging.replace(target)
    return target


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'dist')
    args=parser.parse_args()
    if sys.platform not in ('win32','darwin'):raise RuntimeError('Build on native Windows or macOS')
    if sys.platform=='darwin' and platform.machine()!='arm64':
        raise RuntimeError('macOS packaging supports Apple Silicon only; Intel builds are not provided')
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    from profilepack import refresh_labels
    refresh_labels(ROOT)
    sys.path[:0]=[str(ROOT/'src'),str(ROOT/'src/looks')]
    from desktopapp.presets import refresh_assets
    refresh_assets(ROOT)
    install_files()
    subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm',
                    '--distpath',str(output),'--workpath',str(ROOT/'build/desktop'),
                    str(ROOT/'dev/desktop/desktop.spec')],cwd=ROOT,check=True)
    if sys.platform == 'darwin':
        from macos_binary import prepare_scipy
        report = prepare_scipy(output/'A7C2Tools.app')
        (output/'macos-binary-self-test.json').write_text(
            json.dumps(report,indent=2)+'\n',encoding='utf-8')
    target=make_dmg(output) if sys.platform=='darwin' else make_windows_zip(output)
    print(json.dumps(dict(artifact=str(target),bytes=target.stat().st_size,camera_io=False)))


if __name__=='__main__':main()
