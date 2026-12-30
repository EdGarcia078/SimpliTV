"""Build a separate static directory for a portable release, before server startup."""
import argparse
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New output directory outside app/static")
    parser.add_argument("--esbuild", default="esbuild", help="Path to the esbuild executable")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1] / "app" / "static"
    destination = args.destination.resolve()
    if destination.exists() or destination.is_relative_to(source):
        parser.error("Choose a new directory outside app/static")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / "static"
        shutil.copytree(source, staged)
        scripts = sorted(source.glob("js/*.js"))
        styles = sorted(source.glob("css/*.css"))
        subprocess.run([
            args.esbuild, "--minify", "--legal-comments=inline", "--charset=utf8",
            "--target=es2020", f"--outbase={source}", f"--outdir={staged}",
            *(str(path) for path in scripts + styles if not path.name.endswith(".min.js")),
        ], check=True)
        staged.rename(destination)


if __name__ == "__main__":
    main()
