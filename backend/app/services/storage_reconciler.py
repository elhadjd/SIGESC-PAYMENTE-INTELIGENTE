"""Storage reconciler — orphan files, abandoned staging, missing paths (Sprint A2.2).

Default mode is dry_run=True (propose actions only).
Destructive deletes require dry_run=False and pass all safety gates.
"""

from __future__ import annotations

import fcntl
import re
import time
import uuid
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.logging import get_logger
from app.models.document import Document
from app.models.enums import DocumentStatus
from app.services.storage import COMPLETE_MARKER, LEASE_SUFFIX, StorageService

logger = get_logger(__name__)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"^\d{4}$")
_MONTH_RE = re.compile(r"^(0[1-9]|1[0-2])$")

_ACTIVE_DOC_STATUSES = {
    DocumentStatus.RECEIVED.value,
    DocumentStatus.QUEUED.value,
    DocumentStatus.PROCESSING.value,
}


class FindingKind(StrEnum):
    ORPHAN_FINAL = "orphan_final"
    ABANDONED_STAGING = "abandoned_staging"
    MISSING_FILE = "missing_file"
    PRESERVED_RECENT = "preserved_recent"
    PRESERVED_ACTIVE = "preserved_active"
    PRESERVED_VALID = "preserved_valid"
    PRESERVED_UNSAFE = "preserved_unsafe"
    EMPTY_DIR = "empty_dir"
    ERROR = "error"


class MissingFileClass(StrEnum):
    TRANSIENT = "transient"
    STORAGE_FAILURE = "storage_failure"
    LOST_DOCUMENT = "lost_document"
    NEEDS_ADMIN = "needs_admin"


class FindingAction(StrEnum):
    WOULD_DELETE = "would_delete"
    DELETED = "deleted"
    REPORT_ONLY = "report_only"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class ReconcileFinding:
    kind: str
    action: str
    reason: str
    tenant_id: str | None = None
    document_id: str | None = None
    relative_path: str | None = None
    classification: str | None = None
    document_status: str | None = None


@dataclass
class ReconcileStats:
    files_scanned: int = 0
    orphan_finals_found: int = 0
    abandoned_staging_found: int = 0
    missing_files_found: int = 0
    preserved_recent_or_active: int = 0
    deleted: int = 0
    empty_dirs_removed: int = 0
    failures: int = 0
    db_query_failures: int = 0


@dataclass
class ReconcileReport:
    dry_run: bool
    grace_seconds: int
    started_at: str
    finished_at: str | None = None
    stats: ReconcileStats = field(default_factory=ReconcileStats)
    findings: list[ReconcileFinding] = field(default_factory=list)

    def to_public_dict(self) -> dict:
        """HTTP-safe payload — no absolute filesystem paths."""
        return {
            "dry_run": self.dry_run,
            "grace_seconds": self.grace_seconds,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "stats": asdict(self.stats),
            "findings": [asdict(f) for f in self.findings],
        }


class ReconcileLockError(RuntimeError):
    pass


class StorageReconciler:
    """Independent reconciler for STORAGE_ROOT ↔ MySQL consistency."""

    def __init__(
        self,
        db: Session,
        storage: StorageService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.storage = storage or StorageService()
        self.settings = settings or get_settings()
        self.root = self.storage.root.resolve()
        self.staging_root = self.storage.staging_root.resolve()
        self.grace_seconds = int(self.settings.storage_reconcile_grace_seconds)

    def run(self, *, dry_run: bool = True, tenant_id: str | None = None) -> ReconcileReport:
        """
        Execute reconciliation.

        dry_run=True (default): identify only.
        tenant_id: optional scope — never walks other tenants when set.
        """
        started = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        report = ReconcileReport(
            dry_run=dry_run,
            grace_seconds=self.grace_seconds,
            started_at=started,
        )
        lock_path = self.root / ".reconcile.lock"
        lock_fh = None
        try:
            lock_fh = self._acquire_lock(lock_path)
            self._reconcile_staging(report, dry_run=dry_run)
            self._reconcile_finals(report, dry_run=dry_run, tenant_filter=tenant_id)
            self._reconcile_missing_files(report, tenant_filter=tenant_id)
        except ReconcileLockError as exc:
            report.stats.failures += 1
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.ERROR.value,
                    action=FindingAction.FAILED.value,
                    reason=str(exc),
                )
            )
        finally:
            if lock_fh is not None:
                self._release_lock(lock_fh, lock_path)
            report.finished_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        return report

    # ── locking ──────────────────────────────────────────────────────────

    def _acquire_lock(self, lock_path: Path):
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+", encoding="utf-8")  # noqa: SIM115
        timeout = float(self.settings.storage_reconcile_lock_timeout_seconds)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fh.seek(0)
                fh.truncate()
                fh.write(f"{time.time()}\n")
                fh.flush()
                return fh
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    fh.close()
                    raise ReconcileLockError(
                        "Another reconciliation is already running"
                    ) from None
                time.sleep(0.05)

    @staticmethod
    def _release_lock(fh, lock_path: Path) -> None:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    # ── helpers ──────────────────────────────────────────────────────────

    def _rel(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self.root))
        except ValueError:
            return path.name

    def _is_uuid(self, value: str) -> bool:
        if not _UUID_RE.match(value):
            return False
        try:
            uuid.UUID(value)
            return True
        except ValueError:
            return False

    def _age_seconds(self, path: Path) -> float | None:
        try:
            return time.time() - path.stat().st_mtime
        except OSError:
            return None

    def _within_grace(self, path: Path) -> bool:
        age = self._age_seconds(path)
        if age is None:
            return True  # unknown → treat as active/unsafe to delete
        return age < self.grace_seconds

    def _safe_to_age(self, *paths: Path) -> bool:
        """True only when every existing path is older than grace."""
        ages: list[float] = []
        for p in paths:
            if not p.exists():
                continue
            age = self._age_seconds(p)
            if age is None:
                return False
            ages.append(age)
        if not ages:
            return False
        return min(ages) >= self.grace_seconds

    def _staging_is_active(self, part: Path, lease: Path) -> bool:
        """
        Activity uses lease first (not mtime alone).

        - Fresh lease → active upload.
        - Expired/missing lease → require part also past grace before delete.
        - Stat failure → preserve.
        """
        if lease.is_file():
            return self._within_grace(lease)
        return self._within_grace(part)

    def _lookup_document(self, tenant_id: str, document_id: str) -> Document | None | object:
        """
        Query by (id, tenant_id) simultaneously.

        Returns Document, None (confirmed absent), or _DB_ERROR sentinel on failure.
        Absence is never inferred from a failed query.
        """
        try:
            return (
                self.db.query(Document)
                .filter(Document.id == document_id, Document.tenant_id == tenant_id)
                .one_or_none()
            )
        except SQLAlchemyError as exc:
            logger.warning(
                "reconcile_db_query_failed error_type=%s",
                type(exc).__name__,
            )
            with suppress(SQLAlchemyError):
                self.db.rollback()
            return _DB_ERROR

    def _delete_path(self, path: Path, report: ReconcileReport, finding: ReconcileFinding) -> None:
        try:
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                # only remove if empty after file deletes
                if not any(path.iterdir()):
                    path.rmdir()
                else:
                    finding.action = FindingAction.SKIPPED.value
                    finding.reason = "directory_not_empty"
                    report.findings.append(finding)
                    return
            finding.action = FindingAction.DELETED.value
            report.stats.deleted += 1
            report.findings.append(finding)
        except OSError as exc:
            report.stats.failures += 1
            finding.action = FindingAction.FAILED.value
            finding.reason = f"unlink_failed:{type(exc).__name__}"
            report.findings.append(finding)
            logger.warning(
                "reconcile_unlink_failed error_type=%s rel=%s",
                type(exc).__name__,
                finding.relative_path,
            )

    # ── staging ──────────────────────────────────────────────────────────

    def _reconcile_staging(self, report: ReconcileReport, *, dry_run: bool) -> None:
        if not self.staging_root.is_dir():
            return
        try:
            entries = list(self.staging_root.iterdir())
        except OSError as exc:
            report.stats.failures += 1
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.ERROR.value,
                    action=FindingAction.FAILED.value,
                    reason=f"staging_list_failed:{type(exc).__name__}",
                    relative_path=".staging",
                )
            )
            return

        for path in entries:
            if not path.name.startswith("up-") or not path.name.endswith(".part"):
                continue
            if path.name.endswith(LEASE_SUFFIX):
                continue
            report.stats.files_scanned += 1
            lease = Path(str(path) + LEASE_SUFFIX)

            if self._staging_is_active(path, lease):
                kind = (
                    FindingKind.PRESERVED_ACTIVE.value
                    if lease.is_file() and self._within_grace(lease)
                    else FindingKind.PRESERVED_RECENT.value
                )
                reason = (
                    "staging_lease_active"
                    if kind == FindingKind.PRESERVED_ACTIVE.value
                    else "staging_within_grace"
                )
                report.stats.preserved_recent_or_active += 1
                report.findings.append(
                    ReconcileFinding(
                        kind=kind,
                        action=FindingAction.SKIPPED.value,
                        reason=reason,
                        relative_path=self._rel(path),
                    )
                )
                continue

            report.stats.abandoned_staging_found += 1
            finding = ReconcileFinding(
                kind=FindingKind.ABANDONED_STAGING.value,
                action=FindingAction.WOULD_DELETE.value,
                reason="abandoned_staging_past_grace",
                relative_path=self._rel(path),
            )
            if dry_run:
                report.findings.append(finding)
                continue
            self._delete_path(path, report, finding)
            if lease.is_file():
                lease_finding = ReconcileFinding(
                    kind=FindingKind.ABANDONED_STAGING.value,
                    action=FindingAction.WOULD_DELETE.value,
                    reason="abandoned_staging_lease",
                    relative_path=self._rel(lease),
                )
                self._delete_path(lease, report, lease_finding)

    # ── final files ──────────────────────────────────────────────────────

    def _iter_tenant_dirs(self, tenant_filter: str | None) -> list[Path]:
        if tenant_filter:
            if not self._is_uuid(tenant_filter):
                return []
            td = self.root / tenant_filter
            return [td] if td.is_dir() else []
        result: list[Path] = []
        try:
            for child in self.root.iterdir():
                if child.name.startswith("."):
                    continue
                if child.is_dir() and self._is_uuid(child.name):
                    result.append(child)
        except OSError:
            return []
        return result

    def _reconcile_finals(
        self, report: ReconcileReport, *, dry_run: bool, tenant_filter: str | None
    ) -> None:
        for tenant_dir in self._iter_tenant_dirs(tenant_filter):
            tenant_id = tenant_dir.name
            # Never leave this tenant directory when filtering
            try:
                years = [p for p in tenant_dir.iterdir() if p.is_dir() and _YEAR_RE.match(p.name)]
            except OSError as exc:
                report.stats.failures += 1
                report.findings.append(
                    ReconcileFinding(
                        kind=FindingKind.ERROR.value,
                        action=FindingAction.FAILED.value,
                        reason=f"tenant_walk_failed:{type(exc).__name__}",
                        tenant_id=tenant_id,
                        relative_path=self._rel(tenant_dir),
                    )
                )
                continue

            for year_dir in years:
                try:
                    months = [
                        p for p in year_dir.iterdir() if p.is_dir() and _MONTH_RE.match(p.name)
                    ]
                except OSError:
                    report.stats.failures += 1
                    continue
                for month_dir in months:
                    try:
                        doc_dirs = [
                            p for p in month_dir.iterdir() if p.is_dir() and self._is_uuid(p.name)
                        ]
                    except OSError:
                        report.stats.failures += 1
                        continue
                    for doc_dir in doc_dirs:
                        self._reconcile_document_dir(
                            report,
                            dry_run=dry_run,
                            tenant_id=tenant_id,
                            doc_dir=doc_dir,
                        )

    def _reconcile_document_dir(
        self,
        report: ReconcileReport,
        *,
        dry_run: bool,
        tenant_id: str,
        doc_dir: Path,
    ) -> None:
        document_id = doc_dir.name
        originals = [
            p
            for p in doc_dir.iterdir()
            if p.is_file() and p.name.startswith("original")
        ] if doc_dir.is_dir() else []
        # count scanned
        report.stats.files_scanned += len(originals) or 1

        doc = self._lookup_document(tenant_id, document_id)
        if doc is _DB_ERROR:
            report.stats.db_query_failures += 1
            report.stats.failures += 1
            report.stats.preserved_recent_or_active += 1
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.PRESERVED_UNSAFE.value,
                    action=FindingAction.SKIPPED.value,
                    reason="db_query_failed_no_delete",
                    tenant_id=tenant_id,
                    document_id=document_id,
                    relative_path=self._rel(doc_dir),
                )
            )
            return

        if isinstance(doc, Document):
            # Valid registration — never delete based on SHA; verify path belongs to tenant
            expected_ok = False
            try:
                stored = Path(doc.stored_path).resolve()
                expected_ok = stored.is_relative_to(doc_dir.resolve()) or stored.parent == doc_dir.resolve()
            except (OSError, ValueError):
                expected_ok = False
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.PRESERVED_VALID.value,
                    action=FindingAction.SKIPPED.value,
                    reason="document_row_exists" + ("" if expected_ok else "_path_mismatch_reported"),
                    tenant_id=tenant_id,
                    document_id=document_id,
                    relative_path=self._rel(doc_dir),
                    document_status=doc.status,
                )
            )
            return

        # No DB row — candidate orphan. Safety gates:
        # 1) grace on dir / originals / complete marker age
        # 2) never delete if anything looks active
        marker = doc_dir / COMPLETE_MARKER
        age_paths = [doc_dir, *originals]
        if marker.is_file():
            age_paths.append(marker)

        if not self._safe_to_age(*age_paths):
            report.stats.preserved_recent_or_active += 1
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.PRESERVED_RECENT.value,
                    action=FindingAction.SKIPPED.value,
                    reason="orphan_candidate_within_grace",
                    tenant_id=tenant_id,
                    document_id=document_id,
                    relative_path=self._rel(doc_dir),
                )
            )
            return

        # Confirmed orphan past grace with no matching (id, tenant) row
        report.stats.orphan_finals_found += 1
        finding = ReconcileFinding(
            kind=FindingKind.ORPHAN_FINAL.value,
            action=FindingAction.WOULD_DELETE.value,
            reason="no_document_row_for_tenant_and_id",
            tenant_id=tenant_id,
            document_id=document_id,
            relative_path=self._rel(doc_dir),
        )
        if dry_run:
            report.findings.append(finding)
            return

        # Delete files then empty dirs bottom-up
        try:
            for f in list(doc_dir.iterdir()):
                if f.is_file():
                    file_finding = ReconcileFinding(
                        kind=FindingKind.ORPHAN_FINAL.value,
                        action=FindingAction.WOULD_DELETE.value,
                        reason="orphan_file",
                        tenant_id=tenant_id,
                        document_id=document_id,
                        relative_path=self._rel(f),
                    )
                    self._delete_path(f, report, file_finding)
            # remove empty document dir only
            if doc_dir.is_dir() and not any(doc_dir.iterdir()):
                empty = ReconcileFinding(
                    kind=FindingKind.EMPTY_DIR.value,
                    action=FindingAction.WOULD_DELETE.value,
                    reason="empty_orphan_dir",
                    tenant_id=tenant_id,
                    document_id=document_id,
                    relative_path=self._rel(doc_dir),
                )
                self._delete_path(doc_dir, report, empty)
                report.stats.empty_dirs_removed += 1
            else:
                report.findings.append(finding)
        except OSError as exc:
            report.stats.failures += 1
            finding.action = FindingAction.FAILED.value
            finding.reason = f"orphan_cleanup_failed:{type(exc).__name__}"
            report.findings.append(finding)

    # ── missing physical files ───────────────────────────────────────────

    def _reconcile_missing_files(
        self, report: ReconcileReport, *, tenant_filter: str | None
    ) -> None:
        try:
            q = self.db.query(Document)
            if tenant_filter:
                q = q.filter(Document.tenant_id == tenant_filter)
            documents = q.all()
        except SQLAlchemyError as exc:
            report.stats.db_query_failures += 1
            report.stats.failures += 1
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.ERROR.value,
                    action=FindingAction.FAILED.value,
                    reason=f"missing_scan_db_failed:{type(exc).__name__}",
                )
            )
            return

        now = datetime.now(UTC).replace(tzinfo=None)
        for doc in documents:
            report.stats.files_scanned += 1
            path = Path(doc.stored_path)
            try:
                exists = path.is_file()
            except OSError:
                report.stats.failures += 1
                report.findings.append(
                    ReconcileFinding(
                        kind=FindingKind.ERROR.value,
                        action=FindingAction.FAILED.value,
                        reason="stat_failed",
                        tenant_id=doc.tenant_id,
                        document_id=doc.id,
                        document_status=doc.status,
                    )
                )
                continue
            if exists:
                continue

            classification = self._classify_missing(doc, now)
            report.stats.missing_files_found += 1
            report.findings.append(
                ReconcileFinding(
                    kind=FindingKind.MISSING_FILE.value,
                    action=FindingAction.REPORT_ONLY.value,
                    reason="stored_path_missing",
                    tenant_id=doc.tenant_id,
                    document_id=doc.id,
                    relative_path=self._rel(path) if path.is_absolute() else str(path),
                    classification=classification.value,
                    document_status=doc.status,
                )
            )

    def _classify_missing(self, doc: Document, now: datetime) -> MissingFileClass:
        updated = doc.updated_at or doc.created_at
        if updated is not None:
            age = (now - updated).total_seconds()
            if age < self.grace_seconds or doc.status in _ACTIVE_DOC_STATUSES:
                return MissingFileClass.TRANSIENT
        if doc.status in _ACTIVE_DOC_STATUSES:
            return MissingFileClass.TRANSIENT
        if doc.status == DocumentStatus.FAILED.value:
            return MissingFileClass.STORAGE_FAILURE
        if doc.status in {
            DocumentStatus.COMPLETED.value,
            DocumentStatus.MANUAL_REVIEW.value,
        }:
            return MissingFileClass.LOST_DOCUMENT
        return MissingFileClass.NEEDS_ADMIN


class _DBErrorSentinel:
    pass


_DB_ERROR = _DBErrorSentinel()
