"""Build an ASCII-safe installer licence for the MSI and NSIS installer pages.

Order: responsible use & privacy notice, security notice, Apache-2.0 licence, third-party notices (incl. the AGPL-3.0
fire/smoke model). ASCII keeps WiX's default Windows-1252 MSI database and NSIS compatible.
usage: python desktop/make_installer_license.py   (from the repo root)
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGAL = ROOT / "legal"
PARTS = [("NOTICE.txt", None), ("SECURITY.md", "SECURITY"), ("LICENSE.txt", "LICENCE"), ("THIRD_PARTY_NOTICES.txt", None)]


def main() -> None:
    rule = "=" * 78
    chunks = []
    for name, title in PARTS:
        text = (LEGAL / name).read_text(encoding="utf-8").strip()
        text = text.replace("\u00b7", "-").replace("\u2014", "--").replace("\u2192", "->")
        chunks.append((f"{rule}\n{title}\n{rule}\n\n" if title else f"{rule}\n\n") + text)
    out = ROOT / "dist-desktop" / "INSTALLER_LICENSE.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    contents = "\n\n".join(chunks).replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"
    contents.encode("ascii")
    out.write_text(contents, encoding="ascii")
    print("wrote", out, out.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
