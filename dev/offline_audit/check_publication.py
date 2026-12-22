"""Repository hygiene: local Markdown links, private markers (paths, keys), UTF-8 and Python syntax."""
import ast,base64,hashlib,json,re,zipfile
from pathlib import Path
from urllib.parse import unquote
ROOT=Path(__file__).resolve().parents[2]
def sha(b):return hashlib.sha256(b).hexdigest()
def main():
    # Inspect intentional publication roots only, never local firmware/backups.
    files=[p for p in ROOT.iterdir() if p.is_file() and p.name!='.git' and p.suffix!='.zip']
    for folder in ['src','dev','docs']:
        files.extend(p for p in (ROOT/folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    errors=[];links=0
    for p in files:
        data=p.read_bytes()
        if p.parent in (ROOT/'src/fl23/assets',ROOT/'src/camera_runtime/assets') and p.suffix=='.so':
            # Exact workers already shipped in the historical public ZIP.
            # Retain their tested bytes and manifest; their DWARF contains
            # a project build path, not body backups or credentials. The
            # desktop runtime mirror must stay byte-identical to that copy.
            manifest=json.loads((p.parent/'manifest.json').read_text(encoding='utf-8'))
            if sha(data)!=manifest['files'].get(p.name):errors.append('Native worker fingerprint differs: '+str(p.relative_to(ROOT)))
            if p.parent!=ROOT/'src/fl23/assets' and data!=(ROOT/'src/fl23/assets'/p.name).read_bytes():
                errors.append('Runtime worker differs from the published FL23 worker: '+p.name)
            continue
        if (re.search(rb'[A-Z]:[\\/](?:Users|LeoClaw|a7c2-fl23)[\\/]',data,re.I) or
                re.search(rb'(?<![\w.~])/(?:Users|home)/[A-Za-z0-9._-]+/',data) or
                re.search(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----[\r\n]',data)):
            errors.append('Private marker: '+str(p.relative_to(ROOT)))
        if p.suffix=='.md':
            text=data.decode('utf-8')
            if re.search(r'^#{1,6}(?!#)[^\s#]',text,re.M):errors.append('Malformed heading: '+str(p.relative_to(ROOT)))
            for url in re.findall(r'\]\(([^)\s]+)(?:\s+"[^"]*")?\)',text):
                if url.startswith(('https:','http:','mailto:','#')):continue
                target=(p.parent/unquote(url.split('#')[0])).resolve();links+=1
                if not target.exists():errors.append('Missing link '+url+' in '+str(p.relative_to(ROOT)))
        elif p.suffix=='.py':ast.parse(data.decode('utf-8'),filename=str(p))
    for p in ROOT.glob('*.zip'):errors.append('Download binary belongs in Releases: '+p.name)
    for p in ROOT.glob('*USB*.cmd'):errors.append('Separate repair download remains: '+p.name)
    if not (ROOT/'lut.py').is_file():errors.append('Missing LUT Python entry')
    if {p.name for p in ROOT.glob('*.cmd')}!={'FL23.cmd'}:errors.append('Expected original FL23 CMD only')
    if any(p.suffix.lower() in ['.cmd','.ps1'] or p.name=='gui.py' for p in (ROOT/'src/looks').rglob('*') if p.is_file()):errors.append('Retired LUT launcher or GUI remains')
    docs_md={p.relative_to(ROOT/'docs').as_posix() for p in (ROOT/'docs').rglob('*.md')}
    required_docs={'changelog.md','development.md','lut-formats.md','notices.md','architecture/hardware.md','architecture/precapture.md'}
    if not required_docs.issubset(docs_md):
        errors.append('Missing required docs: '+str(sorted(required_docs-docs_md)))
    if (ROOT/'docs/en').exists() or (ROOT/'docs/zh-CN').exists():
        errors.append('Legacy bilingual docs/en or docs/zh-CN directory remains')
    if (ROOT/'README.zh-CN.md').exists():
        errors.append('Legacy README.zh-CN.md remains; keep single README.md')
    manifest=json.loads((ROOT/'docs/profiles/manifest.json').read_text(encoding='utf-8'))
    if len(manifest['profiles'])!=18:errors.append('Expected all 18 DCP references')
    if errors:raise ValueError('\n'.join(errors))
    print(json.dumps({'public_files_checked':len(files),'local_markdown_links_checked':links,'docs_markdown_count':len(docs_md),'UTF8_and_Python_syntax_verified':True,'DCP_manifest_count':18,'camera_io':False},indent=2))
if __name__=='__main__':main()
