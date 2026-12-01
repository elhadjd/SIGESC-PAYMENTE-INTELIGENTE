"""Private document storage — atomic staging + finalize under STORAGE_ROOT."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

import aiofiles  # type: ignore[import-untyped]

from app.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Chunk size for streaming reads/writes (64 KiB)
DEFAULT_CHUNK_SIZE = 64 * 1024


class StorageError(Exception):
    """Operational storage failure (not for client detail leakage)."""


@dataclass
class StagingFile:
    """Server-generated temporary file on the storage filesystem."""

    path: Path
    token: str

    def cleanup(self) -> None:
        """Best-effort removal of the staging file (never raises to callers)."""
        try:
            if self.path.is_file():
                self.path.unlink()
        except OSError as exc:
            logger.warning(
                "staging_cleanup_failed token=%s error_type=%s",
                self.token,
                type(exc).__name__,
            )


class StorageService:
    """Filesystem-backed private storage under STORAGE_ROOT/<tenant>/<yyyy>/<mm>/."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.root = Path(self.settings.storage_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.staging_root = self.root / ".staging"
        self.staging_root.mkdir(parents=True, exist_ok=True)

    def _tenant_dir(self, tenant_id: str, document_id: str) -> Path:
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        path = self.root / tenant_id / f"{now.year:04d}" / f"{now.month:02d}" / document_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def build_path(self, tenant_id: str, document_id: str, extension: str) -> Path:
        return self._tenant_dir(tenant_id, document_id) / f"original{extension}"

    def create_staging(self) -> StagingFile:
        """Create an empty staging file with a random server-side name."""
        token = uuid.uuid4().hex
        path = self.staging_root / f"up-{token}.part"
        path.touch(mode=0o600)
        return StagingFile(path=path, token=token)

    async def write_staging_chunk(self, staging: StagingFile, chunk: bytes) -> None:
        async with aiofiles.open(staging.path, "ab") as fh:
            await fh.write(chunk)

    def write_staging_chunk_sync(self, staging: StagingFile, chunk: bytes) -> None:
        with staging.path.open("ab") as fh:
            fh.write(chunk)

    async def finalize_staging(
        self,
        staging: StagingFile,
        *,
        tenant_id: str,
        document_id: str,
        extension: str,
    ) -> str:
        """
        Atomically move staging into the final document path (same filesystem).

        A partially written staging file is never exposed as the final name.
        """
        dest = self.build_path(tenant_id, document_id, extension)
        # Ensure parent exists (build_path / _tenant_dir already mkdir)
        try:
            # fsync staging before rename for durability on local FS
            with staging.path.open("rb+") as fh:
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(staging.path, dest)
            dest.chmod(0o600)
            with dest.open("rb") as fh:
                os.fsync(fh.fileno())
            # Best-effort fsync of directory
            try:
                dir_fd = os.open(str(dest.parent), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except OSError as exc:
            logger.warning(
                "finalize_failed token=%s error_type=%s",
                staging.token,
                type(exc).__name__,
            )
            raise StorageError("Failed to finalize uploaded file") from exc
        logger.info("Stored document %s (%s)", document_id, dest.name)
        return str(dest)

    def finalize_staging_sync(
        self,
        staging: StagingFile,
        *,
        tenant_id: str,
        document_id: str,
        extension: str,
    ) -> str:
        dest = self.build_path(tenant_id, document_id, extension)
        try:
            with staging.path.open("rb+") as fh:
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(staging.path, dest)
            dest.chmod(0o600)
        except OSError as exc:
            raise StorageError("Failed to finalize uploaded file") from exc
        return str(dest)

    async def save(
        self, tenant_id: str, document_id: str, extension: str, content: bytes
    ) -> str:
        """Compatibility helper: stage bytes then atomic finalize."""
        staging = self.create_staging()
        try:
            await self.write_staging_chunk(staging, content)
            return await self.finalize_staging(
                staging,
                tenant_id=tenant_id,
                document_id=document_id,
                extension=extension,
            )
        except Exception:
            staging.cleanup()
            raise

    def save_sync(
        self, tenant_id: str, document_id: str, extension: str, content: bytes
    ) -> str:
        staging = self.create_staging()
        try:
            self.write_staging_chunk_sync(staging, content)
            return self.finalize_staging_sync(
                staging,
                tenant_id=tenant_id,
                document_id=document_id,
                extension=extension,
            )
        except Exception:
            staging.cleanup()
            raise

    def read(self, stored_path: str) -> bytes:
        path = Path(stored_path)
        if not path.is_file():
            raise FileNotFoundError(stored_path)
        resolved = path.resolve()
        root_resolved = self.root.resolve()
        if hasattr(resolved, "is_relative_to"):
            if not resolved.is_relative_to(root_resolved):
                raise PermissionError("Path outside storage root")
        elif not str(resolved).startswith(str(root_resolved) + os.sep) and resolved != root_resolved:
            raise PermissionError("Path outside storage root")
        return resolved.read_bytes()

    def exists(self, stored_path: str) -> bool:
        return Path(stored_path).is_file()

    def cleanup_path(self, stored_path: str) -> None:
        """Remove a final or staging file; log failures without raising."""
        try:
            path = Path(stored_path)
            if path.is_file():
                path.unlink()
                parent = path.parent
                if (
                    parent.is_dir()
                    and parent != self.root
                    and parent != self.staging_root
                    and not any(parent.iterdir())
                ):
                    parent.rmdir()
        except OSError as exc:
            logger.warning(
                "path_cleanup_failed error_type=%s",
                type(exc).__name__,
            )
