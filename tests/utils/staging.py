from grow.bulk_import.staging_partitions import PARTITIONED_STAGING, ensure_partition


def ensure_staging_partitions(run_id: int) -> None:
    """Creates `run_id`'s staging partitions so a test can insert staging rows by ORM (a no-op on SQLite)."""
    for model in PARTITIONED_STAGING:
        ensure_partition(model, run_id)
