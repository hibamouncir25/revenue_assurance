import json
from pathlib import Path

path = Path('scripts/silver_transform_annual_2026.py')
text = path.read_text(encoding='utf-8')

old_func = """def verify_file(path: Path) -> str | None:
    manifest_path = path.parent / "_manifest.json"
    if not manifest_path.is_file():
        LOG.warning("No manifest next to %s - integrity check skipped", path)
        return None
    expected = json.loads(manifest_path.read_text(encoding="utf-8"))["sha256"]
    if sha256_of(path) != expected:
        raise IOError(f"Checksum mismatch for {path}: Bronze file was modified after ingestion")
    return expected"""

new_func = """def verify_file(path: Path) -> str | None:
    manifest_path = path.parent / "_manifest.json"
    if not manifest_path.is_file():
        LOG.warning("No manifest next to %s - integrity check skipped", path)
        return None
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = data.get("sha256") or data.get("sha256_landed") or data.get("sha256_source") or data.get("checksum")
    if not expected:
        raise ValueError(f"Manifest has no hash key: {manifest_path}")
    if sha256_of(path) != expected:
        raise IOError(f"Checksum mismatch for {path}: Bronze file was modified after ingestion")
    return expected"""

if old_func in text:
    text = text.replace(old_func, new_func)
    path.write_text(text, encoding='utf-8')
    print("Successfully patched verify_file!")
else:
    print("Warning: exact match not found, checking alternative format...")
    # Fallback search if line endings differ
    import re
    text = re.sub(r'def verify_file\(.*?\n(?:\s+.*\n)+?\s+return expected', new_func, text, flags=re.DOTALL)
    path.write_text(text, encoding='utf-8')
    print("Patched via regex fallback!")
