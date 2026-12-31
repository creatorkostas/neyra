"""Inventory and remove only known speech files in Neyra's own Qt cache."""

from dataclasses import dataclass
from pathlib import Path
import stat

from . import cohere, tinyasr, voz
from .speech import VOICE_CATALOG


@dataclass(frozen=True)
class Pack:
    label: str
    files: tuple[Path, ...]
    modes: frozenset[str] = frozenset()
    voice: str = ""


def catalog():
    auto = frozenset(tinyasr.AUTO)
    folder = Path("tinyasr", tinyasr.REVISION, "models")
    for title, name, modes in (
        (
            "TinyASR · English, Spanish, Italian, Portuguese",
            "en-es-it-pt.tzf.gz",
            {"tiny_en", "tiny_es", "tiny_it", "tiny_pt"},
        ),
        ("TinyASR · Greek", "el.tzf.gz", {"tiny_el"}),
        ("TinyLID · Automatic language detection", "tinylid.bin.gz", set()),
    ):
        yield Pack(title, (folder / name,), auto | modes)
    for name, title, module in (("voz", "Voz", voz), ("cohere", "Cohere", cohere)):
        yield Pack(
            title,
            tuple(Path(name, module.REVISION, file) for file in module.FILES),
            frozenset([name]),
        )
    for voice, info in VOICE_CATALOG.items():
        yield Pack(
            "Piper · " + info["label"],
            tuple(
                Path("Neyra", "piper", voice + ext) for ext in (".onnx", ".onnx.json")
            ),
            voice=voice,
        )


def inspect_pack(root, pack):
    """Reject links, Windows junctions and unexpected file types along the path."""
    if not root.is_absolute():
        raise OSError("Neyra’s cache location is unavailable.")
    found = {}
    for relative in pack.files:
        path = root
        try:
            for part in ("", *relative.parts):
                path = path / part
                info = path.lstat()
                if (
                    stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise OSError(f"Cannot manage linked files in {pack.label}.")
            if not stat.S_ISREG(info.st_mode):
                raise OSError(f"Unexpected file in {pack.label}.")
            found[relative] = (info.st_size, info.st_mtime_ns, info.st_ino)
        except FileNotFoundError:
            continue
    return found


def inventory(root, on_error=None):
    items = []
    for pack in catalog():
        try:
            files = inspect_pack(root, pack)
        except OSError as exc:
            if on_error is None:
                raise
            on_error(str(exc))
            continue
        if files:
            items.append((pack, files))
    return items


def remove_pack(root, pack, snapshot):
    if pack not in catalog() or inspect_pack(root, pack) != snapshot:
        raise RuntimeError(
            "The download changed. Review the refreshed list and try again."
        )
    for relative in snapshot:
        (root / relative).unlink()
