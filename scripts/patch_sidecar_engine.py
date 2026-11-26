"""Patch the bundled electro-engine executable with updated Python bytecode.

Replaces services.licensing_service inside the embedded PYZ archive while
preserving all native dependencies, the PyInstaller bootloader, and
all other collected packages.
"""
import marshal
import os
import struct
import zlib
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = ROOT / "src-tauri" / "binaries" / "electro-engine-x86_64-pc-windows-msvc"
EXE_PATH = ENGINE_DIR / "electro-engine-x86_64-pc-windows-msvc.exe"
BACKUP_PATH = ENGINE_DIR / "electro-engine-x86_64-pc-windows-msvc.exe.bak"


def patch_engine():
    print(f"Opening {EXE_PATH}...")
    if not BACKUP_PATH.exists():
        import shutil
        shutil.copyfile(EXE_PATH, BACKUP_PATH)
        print(f"Created backup at {BACKUP_PATH}")

    with open(BACKUP_PATH, "rb") as f:
        exe_bytes = f.read()

    car = CArchiveReader(str(BACKUP_PATH))
    bootloader = exe_bytes[:car._start_offset]

    # Extract PYZ.pyz or use pristine original
    pristine_pyz = ROOT / "build" / "temp" / "test_pyz.pyz"
    if pristine_pyz.exists():
        temp_pyz = pristine_pyz
    else:
        pyz_raw = car.extract("PYZ.pyz")
        temp_pyz = ROOT / "build" / "temp" / "original_pyz.pyz"
        temp_pyz.parent.mkdir(parents=True, exist_ok=True)
        temp_pyz.write_bytes(pyz_raw)

    zar = ZlibArchiveReader(str(temp_pyz))
    print(f"Source PYZ entries count: {len(zar.toc)}")

    # Modules to replace from backend/
    modules_to_replace = {
        "services.licensing_service": ROOT / "backend" / "services" / "licensing_service.py",
        "services.face_tracker": ROOT / "backend" / "services" / "face_tracker.py",
        "services.video_renderer": ROOT / "backend" / "services" / "video_renderer.py",
        "services.highlight_service": ROOT / "backend" / "services" / "highlight_service.py",
        "services.groq_whisper_service": ROOT / "backend" / "services" / "groq_whisper_service.py",
    }
    compiled_modules = {}
    for mod_name, src_path in modules_to_replace.items():
        if src_path.exists():
            code = compile(src_path.read_text(encoding="utf-8"), str(src_path), "exec")
            compiled_modules[mod_name] = marshal.dumps(code)
            print(f"Compiled updated bytecode for {mod_name}")

    # Rebuild PYZ
    new_pyz_path = ROOT / "build" / "temp" / "patched_pyz.pyz"
    pyz_magic = b'PYZ\0'
    bytecode_magic = b'\xa7\r\r\n'  # Python 3.12 magic number (3531)
    # Let's get the exact magic from original PYZ
    with open(temp_pyz, "rb") as f:
        orig_header = f.read(12)
        pyz_magic = orig_header[:4]
        bytecode_magic = orig_header[4:8]

    new_toc = []
    with open(new_pyz_path, "wb") as fp:
        fp.write(b'\0' * 12)  # Header placeholder

        for mod_name, entry_info in zar.toc.items():
            typecode, offset, length = entry_info
            if mod_name in compiled_modules:
                new_code_bytes = compiled_modules[mod_name]
                compressed = zlib.compress(new_code_bytes, 6)
                data_offset = fp.tell()
                fp.write(compressed)
                new_toc.append((mod_name, (typecode, data_offset, len(compressed))))
                print(f"Replaced {mod_name} in PYZ (uncompressed {len(new_code_bytes)} -> {len(compressed)} compressed)")
            elif entry_info[0] == 3 or entry_info[2] == 0:  # NSPKG (typecode 3 or length 0)
                new_toc.append((mod_name, (typecode, fp.tell(), 0)))
            else:
                raw_decompressed = zar.extract(mod_name, raw=True)
                if raw_decompressed is None:
                    new_toc.append((mod_name, (typecode, fp.tell(), 0)))
                else:
                    compressed = zlib.compress(raw_decompressed, 6)
                    data_offset = fp.tell()
                    fp.write(compressed)
                    new_toc.append((mod_name, (typecode, data_offset, len(compressed))))

        toc_offset = fp.tell()
        toc_data = marshal.dumps(new_toc)
        fp.write(toc_data)

        # Write header
        fp.seek(0)
        fp.write(pyz_magic)
        fp.write(bytecode_magic)
        fp.write(struct.pack('!i', toc_offset))

    new_pyz_bytes = new_pyz_path.read_bytes()
    print(f"Patched PYZ size: {len(new_pyz_bytes)} bytes")

    # Now rebuild CArchive
    from PyInstaller.archive.writers import CArchiveWriter
    new_carchive_path = ROOT / "build" / "temp" / "patched_carchive.pkg"

    writer = CArchiveWriter.__new__(CArchiveWriter)
    writer._collected_names = set()

    with open(new_carchive_path, "wb") as fp:
        toc = []
        for opt in getattr(car, "options", []):
            toc_entry = writer._write_blob(fp, b"", opt, 'o')
            toc.append(toc_entry)
            print(f"Preserved option: {opt}")

        for name, entry in car.toc.items():
            offset, dlen, ulen, flag, typ = entry
            if name == "PYZ.pyz":
                # write uncompressed PYZ blob
                toc_entry = writer._write_blob(fp, new_pyz_bytes, name, typ, compress=False)
                toc.append(toc_entry)
            else:
                raw_data = car.extract(name)
                # flag == 1 means original was compressed
                toc_entry = writer._write_blob(fp, raw_data, name, typ, compress=bool(flag))
                toc.append(toc_entry)

        toc_offset = fp.tell()
        toc_data = writer._serialize_toc(toc)
        toc_length = len(toc_data)
        fp.write(toc_data)

        archive_length = toc_offset + toc_length + writer._COOKIE_LENGTH
        pyvers = 312
        pylib_name = "python312.dll"
        cookie_data = struct.pack(
            writer._COOKIE_FORMAT,
            writer._COOKIE_MAGIC_PATTERN,
            archive_length,
            toc_offset,
            toc_length,
            pyvers,
            pylib_name.encode('ascii'),
        )
        fp.write(cookie_data)

    new_carchive_bytes = new_carchive_path.read_bytes()
    print(f"Patched CArchive size: {len(new_carchive_bytes)} bytes")

    # Assemble complete EXE
    final_exe_bytes = bootloader + new_carchive_bytes
    EXE_PATH.write_bytes(final_exe_bytes)
    print(f"Wrote updated {EXE_PATH} ({len(final_exe_bytes)} bytes)")


if __name__ == "__main__":
    patch_engine()
