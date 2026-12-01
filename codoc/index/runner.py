"""Bring the code chunk index up to date: one cocoindex run (memoized per file, so cheap when nothing
changed), then a compaction, since Lance is copy-on-write and nothing else prunes old versions."""
from __future__ import annotations

import logging
import os
import shutil
from datetime import timedelta
from pathlib import Path

from codoc.index import reader

# How long a superseded table version is kept. Not zero: a concurrent reader may hold one open
# (lancedb#3086). Not long: passes arrive seconds apart, and an unreclaimed version bloats the table
# (a 2000-chunk rename grew it from 2.9 MB to 24.6 MB). A read takes milliseconds.
_VERSION_RETENTION = timedelta(
    seconds=int(os.environ.get("CODOC_INDEX_RETENTION_S", "60"))
)


def _maintain_table(codoc_path: Path) -> None:
    """Compact fragments and prune old versions, best-effort."""

    async def _opt() -> None:
        tbl = await reader._open_table(codoc_path)
        await tbl.optimize(cleanup_older_than=_VERSION_RETENTION)

    try:
        reader._run(_opt())
    except Exception as exc:  # noqa: BLE001 (upkeep must never fail the pass)
        # But a persistent failure means versions are piling up or the table is corrupt: say so.
        logging.getLogger(__name__).warning(
            "codoc: LanceDB optimize failed at %s (%s); index upkeep skipped "
            "this pass", codoc_path, exc)


def update_index(sourcedir: str | Path, codoc_dir: str | Path = ".codoc") -> None:
    """Index *sourcedir* into ``{codoc_dir}/lancedb``, memo state in ``{codoc_dir}/cocoindex.db``; a killed
    run resumes."""
    codoc_path = Path(codoc_dir).resolve()
    codoc_path.mkdir(parents=True, exist_ok=True)

    if not reader.has_current_table(codoc_path):
        # cocoindex's memo would skip every unchanged file and leave an older codoc's table as it is.
        reader.invalidate_cache(codoc_path)
        shutil.rmtree(reader._lance_path(codoc_path), ignore_errors=True)
        shutil.rmtree(codoc_path / "cocoindex.db", ignore_errors=True)

    from codoc.index.app import make_app      # importing it registers the cocoindex lifespan

    app = make_app(Path(sourcedir).resolve(), codoc_path)
    app.update_blocking()

    _maintain_table(codoc_path)
