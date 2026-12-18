"""Inspect local storage. Only --delete with one explicit UUID removes data.

Stop the server before removing a dataset. SQLite history and uploaded files
are kept indefinitely by default. This tool never traverses directories.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.formats import FORMATS


def review(db: Session, dataset_id: str, *, remove: bool = False) -> dict:
    from backend.database import Blueprint, BlueprintDetails, Dataset, DatasetAnalysis, QualityRun, RunDetails

    identity = str(UUID(dataset_id))
    dataset = db.get(Dataset, identity)
    if dataset is None:
        raise ValueError("Unknown dataset ID.")
    path = Path(dataset.file_path)
    expected = get_settings().get_upload_dir() / (identity + path.suffix)
    if (dataset_id != identity or path.suffix not in FORMATS or path.is_symlink()
            or path != expected or path.resolve() != expected or (path.exists() and not path.is_file())):
        raise ValueError("Unexpected stored path. No change was made.")

    summary = {"dataset_id": identity, "file_bytes": path.stat().st_size if path.exists() else 0}
    for table in (QualityRun, Blueprint):
        summary[table.__tablename__] = db.scalar(
            select(func.count()).select_from(table).where(table.dataset_id == identity))
    if not remove:
        return summary

    # Stage the source next to itself so a failed commit can restore it.
    staged = path.with_suffix(path.suffix + ".pending")
    if staged.exists() or staged.is_symlink():
        raise ValueError("Pending file already exists. Inspect local storage before trying again.")
    had_file = path.is_file()
    if had_file:
        path.rename(staged)
    try:
        db.execute(delete(RunDetails).where(RunDetails.run_id.in_(select(QualityRun.id).where(QualityRun.dataset_id == identity))))
        db.execute(delete(BlueprintDetails).where(BlueprintDetails.blueprint_id.in_(select(Blueprint.id).where(Blueprint.dataset_id == identity))))
        for table in (QualityRun, Blueprint):
            db.execute(delete(table).where(table.dataset_id == identity))
        db.execute(delete(DatasetAnalysis).where(DatasetAnalysis.dataset_id == identity))
        db.delete(dataset)
        db.commit()
    except Exception:
        db.rollback()
        if had_file:
            staged.rename(path)
        raise
    if had_file:
        staged.unlink()
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Use the separate Start Demo storage")
    parser.add_argument("--dataset-id", help="One UUID from the dashboard's saved run settings")
    parser.add_argument("--delete", action="store_true", help="Permanently delete the selected upload and linked history. Saved templates and their notes survive.")
    args = parser.parse_args()
    if args.delete and not args.dataset_id:
        parser.error("--delete requires one --dataset-id")
    if args.demo:
        from backend.demo import use_demo_storage
        use_demo_storage()
    from backend.database import Dataset, SessionLocal, engine
    from sqlalchemy import inspect
    if engine.url.drivername == "sqlite" and not Path(engine.url.database).is_file():
        print("No database exists for this mode yet.")
        return
    if not inspect(engine).has_table("datasets"):
        parser.error("Start the application once to initialize its tables.")
    if args.dataset_id and "file_sha256" not in {c["name"] for c in inspect(engine).get_columns("datasets")}:
        parser.error("Start the application once to upgrade the database before selecting an upload.")
    if args.delete and not all(inspect(engine).has_table(name) for name in ("dataset_analysis", "blueprint_details", "run_details")):
        parser.error("Start the application once to upgrade the database before deleting an upload.")
    with SessionLocal() as db:
        if args.dataset_id:
            try:
                print("Deleted" if args.delete else "Preview", review(db, args.dataset_id, remove=args.delete))
            except ValueError as exc:
                parser.error(str(exc))
        else:
            print("Read-only inventory. For a preview use --dataset-id UUID.")
            for row in db.execute(select(Dataset.id, Dataset.created_at, Dataset.row_count, Dataset.col_count)
                                  .order_by(Dataset.created_at.desc())):
                print(row.id, row.created_at, row.row_count, "rows x", row.col_count, "columns")


if __name__ == "__main__":
    main()
