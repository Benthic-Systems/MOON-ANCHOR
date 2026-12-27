"""Windows 10/11 x64 deployment policy for the frozen application."""
from pathlib import PurePosixPath

# Windows API-set forwarders and UCRT are provided by supported Windows.
# The VC runtime is supplied by the user's official x64 v14 redistributable.
def is_prerequisite(name: str) -> bool:
    name = PurePosixPath(name.replace("\\", "/")).name.lower()
    return (
        (name.startswith("api-ms-win-") and name.endswith(".dll"))
        or name == "ucrtbase.dll"
        or name in {"vcruntime140.dll", "vcruntime140_1.dll"}
    )


def without_prerequisites(entries):
    """Partition PyInstaller TOC entries before collection."""
    kept, external = [], []
    for entry in entries:
        (external if is_prerequisite(entry[0]) else kept).append(entry)
    return kept, external
