"""Build + install the local VS Code extension "claude-autoclear" (no vsce / npm needed).

  python .claude/promptclever/tools/pc_autoclear/build.py            # write .tmp/claude-autoclear.vsix + code --install-extension
  python .claude/promptclever/tools/pc_autoclear/build.py --no-install
After installing: Reload Window once, then check with vscode://local.claude-autoclear/ping (→ .tmp/autoclear.log).
"""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = next((p.parent for p in HERE.parents if p.name == '.claude'), Path.cwd())
OUT = ROOT / '.tmp' / 'claude-autoclear.vsix'

pkg = json.loads((HERE / 'package.json').read_text(encoding='utf-8'))
manifest = f'''<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="{pkg['name']}" Version="{pkg['version']}" Publisher="{pkg['publisher']}" />
    <DisplayName>{pkg['displayName']}</DisplayName>
    <Description xml:space="preserve">{pkg['description']}</Description>
    <Categories>Other</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{pkg['engines']['vscode']}" />
    </Properties>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code" /></Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
  </Assets>
</PackageManifest>
'''
types = '''<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".json" ContentType="application/json" />
  <Default Extension=".js" ContentType="application/javascript" />
  <Default Extension=".vsixmanifest" ContentType="text/xml" />
</Types>
'''
OUT.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('[Content_Types].xml', types)
    z.writestr('extension.vsixmanifest', manifest)
    for name in ('package.json', 'extension.js'):
        z.write(HERE / name, 'extension/' + name)
print(OUT)
if '--no-install' not in sys.argv:
    r = subprocess.run(['code', '--install-extension', str(OUT), '--force'], capture_output=True, text=True,
                       shell=sys.platform == 'win32')  # code.cmd needs a shell on Windows; on POSIX a list + shell drops the args
    print((r.stdout + r.stderr).strip())
