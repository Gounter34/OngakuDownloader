"""Generate the PyInstaller version resource from the VERSION file."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
parts = [int(part) for part in version.split(".")[:3]]
while len(parts) < 3:
    parts.append(0)
filevers = tuple(parts + [0])
text = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={filevers},
    prodvers={filevers},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040a04b0',
          [
            StringStruct('CompanyName', 'OngakuDownloader'),
            StringStruct('FileDescription', 'OngakuDownloader - Descargador local de playlists'),
            StringStruct('FileVersion', '{version}'),
            StringStruct('InternalName', 'OngakuDownloader'),
            StringStruct('LegalCopyright', 'Uso personal'),
            StringStruct('OriginalFilename', 'OngakuDownloader.exe'),
            StringStruct('ProductName', 'OngakuDownloader'),
            StringStruct('ProductVersion', '{version}')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1034, 1200])])
  ]
)
"""
target = ROOT / "build" / "version_info.txt"
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(text, encoding="utf-8")
print(target)
