"""Provenance of the bundled TAXSIM (``taxsimtest``) executables.

``resources/taxsimtest`` holds one executable per platform. Each one comes
from one of two sources, and each source has its own record next to the
executables:

- ``manifest.json``: executables downloaded from NBER (``taxsim.nber.org``).
- ``BUILD.json``: executables built from the PolicyEngine/taxsim source
  repository, either downloaded from one of its GitHub releases or CI runs,
  or compiled locally with gfortran.

An executable is listed in exactly one of the two files.
``scripts/update_taxsim_binaries.py`` writes both.

This module uses only the standard library, so the update script can load it
by path without importing policyengine-us.
"""

import hashlib
import json
import re
from pathlib import Path

BUILD_INFO_FILE = "BUILD.json"
NBER_MANIFEST_FILE = "manifest.json"
BUILD_INFO_SCHEMA_VERSION = 1
SOURCE_REPO = "PolicyEngine/taxsim"

# Bundled file name -> (PolicyEngine/taxsim CI artifact / release asset name,
# executable format the platform runs).
BUNDLED_BINARIES = {
    "taxsimtest-linux.exe": ("taxsim-linux", "ELF"),
    "taxsimtest-osx.exe": ("taxsim-macos", "Mach-O"),
    "taxsimtest-windows.exe": ("taxsim-windows.exe", "PE"),
}

# Values of a BUILD.json entry's "source".
SOURCE_RELEASE = "policyengine-taxsim-release"  # asset of a GitHub release
SOURCE_RUN = "policyengine-taxsim-run"  # artifact of a GitHub Actions run
SOURCE_LOCAL = "policyengine-taxsim-local"  # compiled here with gfortran
BUILD_SOURCES = (SOURCE_RELEASE, SOURCE_RUN, SOURCE_LOCAL)

# The build stamp as the executable stores it. NBER's executables hold it as
# one quoted literal ("cd2026110817"). Executables compiled from the
# PolicyEngine/taxsim source hold '"cd' // '2026120313' as a NUL-terminated
# constant whose closing quote is a separate literal ("cd2026120313\0), so
# accept either terminator. Older NBER builds used "cdate-2025Aug23".
_EMBEDDED_STAMP = re.compile(rb'"(cdate-[0-9A-Za-z]+|cd\d{10})(?="|\x00)')
_STAMP = re.compile(r"cd\d{10}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")


def sha256_file(path):
    """SHA-256 of a file, as a hex string."""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_build_stamp(path):
    """The build stamp held in a TAXSIM executable, read without running it.

    This is the token the executable prints as the last column of its output
    header (``cd2026120313``; ``2025Dec24`` for an old ``cdate-2025Dec24``
    build). Returns None when the file cannot be read or
    does not hold exactly one distinct stamp.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    stamps = {m.group(1).decode("ascii") for m in _EMBEDDED_STAMP.finditer(data)}
    if len(stamps) != 1:
        return None
    # TaxsimRunner reports "cdate-2025Dec24" as "2025Dec24".
    return stamps.pop().removeprefix("cdate-")


def executable_format(path):
    """(format, architecture) of an executable from its header bytes.

    The format is "ELF", "Mach-O" or "PE"; either value is None when the
    file is not one of those (for example an HTML error page).
    """
    try:
        with open(path, "rb") as stream:
            head = stream.read(4096)
    except OSError:
        return None, None
    if head[:4] == b"\x7fELF":
        machine = int.from_bytes(head[18:20], "little")
        return "ELF", {0x3E: "x86_64", 0xB7: "arm64", 0x03: "i386"}.get(machine)
    if head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        cpu = int.from_bytes(head[4:8], "little")
        return "Mach-O", {0x01000007: "x86_64", 0x0100000C: "arm64"}.get(cpu)
    if head[:4] in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
        return "Mach-O", "universal"
    if head[:2] == b"MZ" and len(head) >= 64:
        offset = int.from_bytes(head[60:64], "little")
        if head[offset : offset + 4] == b"PE\x00\x00":
            machine = int.from_bytes(head[offset + 4 : offset + 6], "little")
            return "PE", {0x8664: "x86_64", 0x14C: "i386", 0xAA64: "arm64"}.get(machine)
    return None, None


def runtime_requirements(path):
    """What an executable needs from the machine it runs on.

    Returns a dict with "libraries": the shared libraries it loads that are
    not part of the operating system (a gfortran runtime that only a
    compiler install provides, for example), and for Mach-O "min_macos": the
    oldest macOS it runs on. Thin 64-bit Mach-O and ELF are read; other
    formats return {"libraries": None}.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return {"libraries": None}
    if data[:4] == b"\xcf\xfa\xed\xfe":  # thin 64-bit Mach-O, little-endian
        libraries, min_macos = [], None
        ncmds = int.from_bytes(data[16:20], "little")
        offset = 32
        for _ in range(ncmds):
            cmd = int.from_bytes(data[offset : offset + 4], "little")
            size = int.from_bytes(data[offset + 4 : offset + 8], "little")
            if cmd in (0xC, 0x80000018, 0x8000001F):  # LC_LOAD_(WEAK_|RE)DYLIB
                start = offset + int.from_bytes(
                    data[offset + 8 : offset + 12], "little"
                )
                name = data[start : offset + size].split(b"\x00")[0].decode()
                if not name.startswith(("/usr/lib/", "/System/")):
                    libraries.append(name)
            elif cmd in (0x32, 0x24):  # LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX
                at = offset + (12 if cmd == 0x32 else 8)
                version = int.from_bytes(data[at : at + 4], "little")
                min_macos = f"{version >> 16}.{(version >> 8) & 0xFF}"
            offset += size
        return {"libraries": libraries, "min_macos": min_macos}
    if data[:4] == b"\x7fELF" and data[4] == 2:  # 64-bit ELF, little-endian
        phoff = int.from_bytes(data[32:40], "little")
        phentsize = int.from_bytes(data[54:56], "little")
        phnum = int.from_bytes(data[56:58], "little")
        headers = [
            data[phoff + i * phentsize : phoff + (i + 1) * phentsize]
            for i in range(phnum)
        ]
        loads, dynamic = [], None
        for header in headers:
            kind = int.from_bytes(header[0:4], "little")
            fields = [int.from_bytes(header[n : n + 8], "little") for n in (8, 16, 32)]
            if kind == 1:  # PT_LOAD: (file offset, address, size)
                loads.append(fields)
            elif kind == 2:  # PT_DYNAMIC
                dynamic = fields
        if dynamic is None:
            return {"libraries": []}  # statically linked
        entries = [
            (
                int.from_bytes(data[n : n + 8], "little"),
                int.from_bytes(data[n + 8 : n + 16], "little"),
            )
            for n in range(dynamic[0], dynamic[0] + dynamic[2], 16)
        ]
        strtab = next(value for tag, value in entries if tag == 5)  # DT_STRTAB
        for file_offset, address, size in loads:
            if address <= strtab < address + size:
                strtab = strtab - address + file_offset
                break
        names = [
            data[strtab + value :].split(b"\x00")[0].decode()
            for tag, value in entries
            if tag == 1  # DT_NEEDED
        ]
        system = ("libc.", "libm.", "libdl.", "libpthread.", "librt.", "ld-linux")
        return {"libraries": [n for n in names if not n.startswith(system)]}
    return {"libraries": None}


def _load_json(path):
    try:
        with open(path) as stream:
            return json.load(stream)
    except FileNotFoundError:
        return None


def load_build_info(directory):
    """The parsed BUILD.json in `directory`, or None when there is none."""
    return _load_json(Path(directory) / BUILD_INFO_FILE)


def validate_build_info(data, directory=None):
    """Problems with a parsed BUILD.json, as a list of messages (empty = valid).

    With `directory`, also check each listed executable that exists there
    against its entry (SHA-256, size, format and embedded build stamp), and
    that no executable is also listed in that directory's manifest.json.
    """
    if not isinstance(data, dict):
        return ["BUILD.json is not a JSON object"]
    errors = []
    if data.get("schema_version") != BUILD_INFO_SCHEMA_VERSION:
        errors.append(
            f"schema_version is {data.get('schema_version')!r}, "
            f"expected {BUILD_INFO_SCHEMA_VERSION}"
        )
    binaries = data.get("binaries")
    if not isinstance(binaries, dict) or not binaries:
        return errors + ["binaries must be a non-empty object"]
    manifest = (
        _load_json(Path(directory) / NBER_MANIFEST_FILE) if directory else None
    ) or {}
    for name, entry in binaries.items():
        where = f"binaries[{name!r}]"
        if name not in BUNDLED_BINARIES:
            errors.append(f"{where}: not a bundled executable name")
            continue
        if not isinstance(entry, dict):
            errors.append(f"{where}: not an object")
            continue
        expected_format = BUNDLED_BINARIES[name][1]
        checks = [
            (entry.get("source") in BUILD_SOURCES, f"source not in {BUILD_SOURCES}"),
            (isinstance(entry.get("repo"), str) and "/" in entry["repo"], "repo"),
            (
                isinstance(entry.get("commit"), str)
                and _COMMIT.fullmatch(entry["commit"]),
                "commit (40 hex digits)",
            ),
            (_STAMP.fullmatch(str(entry.get("build_stamp"))), "build_stamp"),
            (_SHA256.fullmatch(str(entry.get("sha256"))), "sha256 (64 hex digits)"),
            (
                isinstance(entry.get("size_bytes"), int) and entry["size_bytes"] > 0,
                "size_bytes",
            ),
            (entry.get("format") == expected_format, f"format {expected_format}"),
            (entry.get("tag") is None or isinstance(entry["tag"], str), "tag"),
        ]
        if entry.get("source") == SOURCE_RELEASE:
            checks.append((isinstance(entry.get("tag"), str), "tag (release)"))
        if entry.get("source") == SOURCE_RUN:
            checks.append((isinstance(entry.get("run_id"), int), "run_id"))
        errors += [f"{where}: bad or missing {what}" for ok, what in checks if not ok]
        if name in manifest:
            errors.append(f"{where}: also listed in {NBER_MANIFEST_FILE}")
        path = Path(directory) / name if directory else None
        if path is None or not path.exists():
            continue
        if sha256_file(path) != entry.get("sha256"):
            errors.append(f"{where}: sha256 does not match {path}")
        if path.stat().st_size != entry.get("size_bytes"):
            errors.append(f"{where}: size_bytes does not match {path}")
        if executable_format(path)[0] != expected_format:
            errors.append(f"{where}: {path} is not a {expected_format} executable")
        if read_build_stamp(path) != entry.get("build_stamp"):
            errors.append(
                f"{where}: build_stamp {entry.get('build_stamp')!r} is not the "
                f"stamp in {path} ({read_build_stamp(path)!r})"
            )
    return errors


def binary_provenance(binary_path):
    """Where a bundled TAXSIM executable came from, or None when unrecorded.

    Reads BUILD.json, then manifest.json, next to the executable. The result
    always has "source", "build_stamp" and "sha256_matches" (whether the file
    on disk is the one recorded). Source builds add "repo", "tag", "commit"
    and "compiler"; NBER downloads add "url".
    """
    path = Path(binary_path)
    directory = path.parent
    entry = ((load_build_info(directory) or {}).get("binaries") or {}).get(path.name)
    if entry is not None:
        info = {
            key: entry.get(key)
            for key in ("source", "repo", "tag", "commit", "compiler", "build_stamp")
        }
    else:
        entry = (_load_json(directory / NBER_MANIFEST_FILE) or {}).get(path.name)
        if entry is None:
            return None
        info = {"source": "nber", "url": entry.get("url")}
        info["build_stamp"] = entry.get("build")
    try:
        info["sha256_matches"] = sha256_file(path) == entry.get("sha256")
    except OSError:
        info["sha256_matches"] = False
    return info


def describe_binary(binary_path):
    """One line naming a TAXSIM executable's build and where it came from."""
    path = Path(binary_path)
    info = binary_provenance(path)
    stamp = read_build_stamp(path) or (info or {}).get("build_stamp") or "unknown"
    if info is None:
        return f"{stamp} ({path.name}, source not recorded)"
    if info["source"] == "nber":
        origin = "NBER download"
    else:
        ref = info.get("tag") or (info.get("commit") or "")[:12]
        origin = f"{info.get('repo')} {ref}".strip()
    if not info["sha256_matches"]:
        origin += ", file differs from the recorded one"
    return f"{stamp} ({path.name}, {origin})"
