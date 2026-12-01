"""Private document storage — files are never served from a public directory."""

from __future__ import annotations

from pathlib import Path

import aiofiles  # type: ignore[import-untyped]

from app.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class StorageService:
    """Filesystem-backed private storage under STORAGE_ROOT/<tenant>/<yyyy>/<mm>/."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.root = Path(self.settings.storage_root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _tenant_dir(self, tenant_id: str, document_id: str) -> Path:
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        path = self.root / tenant_id / f"{now.year:04d}" / f"{now.month:02d}" / document_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def build_path(self, tenant_id: str, document_id: str, extension: str) -> Path:
        return self._tenant_dir(tenant_id, document_id) / f"original{extension}"

    async def save(
        self, tenant_id: str, document_id: str, extension: str, content: bytes
    ) -> str:
        path = self.build_path(tenant_id, document_id, extension)
        async with aiofiles.open(path, "wb") as fh:
            await fh.write(content)
        # Restrict permissions
        path.chmod(0o600)
        logger.info("Stored document %s (%d bytes)", document_id, len(content))
        return str(path)

    def save_sync(
        self, tenant_id: str, document_id: str, extension: str, content: bytes
    ) -> str:
        path = self.build_path(tenant_id, document_id, extension)
        path.write_bytes(content)
        path.chmod(0o600)
        return str(path)

    def read(self, stored_path: str) -> bytes:
        path = Path(stored_path)
        if not path.is_file():
            raise FileNotFoundError(stored_path)
        # Path traversal guard: must remain under storage root
        resolved = path.resolve()
        if not str(resolved).startswith(str(self.root.resolve())):
            raise PermissionError("Path outside storage root")
        return resolved.read_bytes()

    def exists(self, stored_path: str) -> bool:
        return Path(stored_path).is_file()
