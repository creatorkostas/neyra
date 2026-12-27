"""Pick the version for an automatic release, or stamp one into the source tree.

`set_version.py next` prints the version for HEAD; `set_version.py X.Y.Z` writes it.
"""
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def next_version(project, released, at_head=()):
    """Reuse HEAD's release tag, else the project version if newer, else bump the last patch."""
    def parse(tags):
        return [tuple(map(int, tag[1:].split("."))) for tag in tags
                if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]

    version = tuple(map(int, project.split(".")))
    if parse(at_head):
        version = max(parse(at_head))
    elif parse(released) and version <= (latest := max(parse(released))):
        version = (*latest[:2], latest[2] + 1)
    return ".".join(map(str, version))


def stamp(version, root=ROOT):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"not an X.Y.Z version: {version!r}")
    for name, pattern in (
        ("pyproject.toml", r'(?m)^(version = ")[^"]+'),
        ("neyra/version.py", r'(?m)^(__version__ = ")[^"]+'),
        ("uv.lock", r'(?m)^(name = "neyra"\r?\nversion = ")[^"]+'),
    ):
        path = root / name
        text, count = re.subn(pattern, rf"\g<1>{version}", path.read_bytes().decode(), count=1)
        if not count:
            raise ValueError(f"no version found in {name}")
        path.write_bytes(text.encode())


def git_tags(*args):
    return subprocess.run(["git", "tag", *args], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.split()


if __name__ == "__main__":
    if sys.argv[1:] == ["next"]:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        print(next_version(project["project"]["version"], git_tags(), git_tags("--points-at", "HEAD")))
    else:
        stamp(sys.argv[1])
