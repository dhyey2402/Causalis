"""Install a checked release over an existing pilot. Run from a fresh extraction."""
from pathlib import Path
import hashlib
import os
import shutil
import sys
import tempfile

source = Path(__file__).resolve().parents[1]
target = Path.cwd().resolve()
manifest = "CHECKSUMS.sha256"

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def copy_atomic(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)

def main():
    if target == source or not all((target / f).is_file() for f in
                                  ("Start_Pilot.bat", "launch.py", "data/city.json")):
        sys.exit("Open PowerShell inside the existing folder containing Start_Pilot.bat.")
    rows = {}
    for line in (source / manifest).read_text(encoding="utf-8").splitlines():
        checksum, name = line.split("  ", 1)
        p = Path(name)
        if p.is_absolute() or any(part.lower() in {".env",".venv",".causalis","node_modules",".."} for part in p.parts):
            sys.exit("Unexpected path in release")
        rows[p] = checksum
    rows[Path(manifest)] = digest(source / manifest)
    changed = []
    for name, checksum in rows.items():
        dst = target / name
        if not dst.resolve().is_relative_to(target) or dst.is_symlink() or digest(source / name) != checksum:
            sys.exit(f"Update check failed for {name}")
        if not dst.is_file() or digest(dst) != checksum:
            changed.append(name)
    if not changed:
        print("Already current.")
        return
    backup = Path(tempfile.mkdtemp(prefix="Causalis-backup-",dir=target.parent))
    print("Backup of replaced files:",backup)
    for name in changed:
        dst = target / name
        if dst.exists():
            copy_atomic(dst, backup / name)
    installed = []
    try:
        for name in changed:
            copy_atomic(source / name, target / name)
            installed.append(name)
            if digest(target / name) != rows[name]:
                raise IOError(f"Copy verification failed for {name}")
    except BaseException:
        for name in reversed(installed):
            if (backup / name).exists():
                copy_atomic(backup / name, target / name)
            else:
                (target / name).unlink(missing_ok=True)
        raise
    print(f"Verified {len(changed)} updated files in {target}")

if __name__ == "__main__":
    main()
