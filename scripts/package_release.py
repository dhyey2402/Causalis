"""Build an installable Windows-ready ZIP snapshot containing source, citywide data, built UI, launcher, and tests."""
import argparse
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("api", "data", "docs", "frontend", "model", "ops", "runtime", "scripts", "tests", "dist")
ROOT_FILES = (
    "README.md",
    "launch.py",
    "Start_Pilot.bat",
    "START_HERE.txt",
    "Launch_Causalis_AI.bat",
    ".env.example",
    "compose.yaml",
    ".dockerignore",
    ".gitignore",
    "requirements.txt",
    "requirements-postgres.txt",
    "requirements-test.txt",
)
SKIP = {"node_modules", "__pycache__", ".next", "out", ".git", ".pytest_cache", ".causalis", ".openai", ".delivery", "release"}
SKIP_FILES = set()


def build(target: Path, pdf: Path | None = None) -> None:
    target = Path(target).resolve()
    if not (ROOT / "dist" / "index.html").is_file():
        raise SystemExit("Build and assemble the web application first (npm --prefix frontend run build && python scripts/prepare_web.py).")
    release_dir = (ROOT / "release").resolve()
    if target.is_relative_to(ROOT) and not target.is_relative_to(release_dir):
        raise SystemExit("Choose an output ZIP path outside the project tree or inside release/.")

    files: list[tuple[str, Path]] = []
    for name in ROOT_FILES:
        p = ROOT / name
        if p.is_file():
            files.append((name, p))
    for folder in SOURCE_DIRS:
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(ROOT)
            if any(part in SKIP for part in rel.parts) or path.name in SKIP_FILES:
                continue
            if path.suffix in (".pyc", ".pyo", ".tsbuildinfo"):
                continue
            if path.is_file() and not path.is_symlink():
                files.append((rel.as_posix(), path))
    if pdf and pdf.is_file():
        files.append(("docs/Causalis_Validation_Report.pdf", pdf))

    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".partial")
    sums = []
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as out:
        for name, path in sorted(files):
            data = path.read_bytes()
            out.writestr("Causalis_AI/" + name, data)
            sums.append(hashlib.sha256(data).hexdigest() + "  " + name)
        out.writestr("Causalis_AI/CHECKSUMS.sha256", "\n".join(sums) + "\n")
    with zipfile.ZipFile(temp) as out:
        corrupted = out.testzip()
        if corrupted:
            raise ValueError("Corrupt output member " + corrupted)
    temp.replace(target)
    print(f"{len(files)} files, {target.stat().st_size:,} bytes: {target}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target", type=Path)
    p.add_argument("--pdf", type=Path)
    args = p.parse_args()
    build(args.target, args.pdf)
