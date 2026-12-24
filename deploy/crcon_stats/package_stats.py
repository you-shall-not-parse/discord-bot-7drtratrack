"""Bundle only the public assets, overlay source and CRCON licence for WinSCP."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tarfile

here = Path(__file__).resolve().parent
root = here.parents[1]
upstream = Path(sys.argv[1])
dist = upstream / "rcongui_public/dist"
png = root / "data/Desert Rats Advance with Crusader Tanks.png"
image_url = "/7dr/crusaders.png?v=" + sha256(png.read_bytes()).hexdigest()[:12]
target = root / "7DR-CRCON-Stats.tar.gz"
prefix = "7dr-stats-v124/"
index = (dist / "index.html").read_text(encoding="utf-8")
assert "/7dr/crusaders.png" in index and 'src="/7dr/' in index
assert any("dr-clans" in path.read_text(encoding="utf-8") for path in (dist / "7dr").glob("*.js"))
with tarfile.open(target, "w:gz") as output:
    def add(path, name):
        data = path.read_bytes()
        if name == "dist/index.html":
            data = data.replace(b"/7dr/crusaders.png'", image_url.encode() + b"'")
        if path.suffix in (".sh", ".py"):
            data = data.replace(b"\r\n", b"\n")
        info = tarfile.TarInfo(prefix + name)
        info.size = len(data)
        info.mode = 0o644
        output.addfile(info, BytesIO(data))

    for item in ("install.sh", "prepare.py", "clans.py", "Clans.tsx", "style.css", "README.md"):
        add(here / item, item)
    add(upstream / "LICENSE", "CRCON-LICENSE")
    add(dist / "index.html", "dist/index.html")
    for file in sorted((dist / "7dr").rglob("*")):
        if file.is_file() and file.name != "crusaders.png":
            add(file, "dist/" + file.relative_to(dist).as_posix())
    add(png, "dist/7dr/crusaders.png")
with tarfile.open(target) as check:
    assert image_url.encode() in check.extractfile(prefix + "dist/index.html").read()
    assert check.extractfile(prefix + "dist/7dr/crusaders.png").read() == png.read_bytes()
    assert b"\r" not in check.extractfile(prefix + "install.sh").read()
    print(target, target.stat().st_size, len(check.getnames()))
