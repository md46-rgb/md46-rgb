"""
Minimal file persistence for 2ndBrain.

- append_log(payload): append-only WAL file
- validate_deploy(path, code): basic static checks (dangerous keywords)
- native_deploy_code(path, code): writes file to disk (atomic)
"""
import json
import re
from pathlib import Path
from typing import Tuple

WAL_PATH = Path("/tmp/2ndbrain_wal.log")
DANGEROUS_PATTERNS = [
    r"\bsubprocess\b",
    r"\bos\.system\b",
    r"\bPopen\b",
    r"\beval\b",
    r"\bexec\b",
    r"import\s+ctypes",
    r"import\s+ffi",
    r"socket\.",
]

class FilePersistence:
    def __init__(self, wal_path: Path = WAL_PATH):
        self.wal_path = wal_path

    def append_log(self, payload: str) -> None:
        try:
            self.wal_path.parent.mkdir(parents=True, exist_ok=True)
            with self.wal_path.open("a", encoding="utf-8") as f:
                f.write(payload + "\n")
        except Exception:
            # Best-effort: do not raise to avoid blocking agent
            pass

    def validate_deploy(self, target_path: str, code: str) -> Tuple[bool, str]:
        """
        Very small static check: reject artifact containing strongly dangerous patterns.
        Returns (is_valid, message).
        """
        low = code.lower()
        for pat in DANGEROUS_PATTERNS:
            if re.search(pat, low):
                return False, f"forbidden pattern matched: {pat}"
        # Optionally: check file size, shebangs etc.
        if len(code.encode("utf-8")) > 400_000:
            return False, "artifact too large"
        return True, "ok"

    def native_deploy_code(self, target_path: str, code: str) -> str:
        """
        Atomically write code into target_path. Returns a message on success.
        """
        p = Path(target_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(code, encoding="utf-8")
        tmp.replace(p)
        return f"wrote:{p}"
