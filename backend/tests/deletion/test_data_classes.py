"""The Data-class list covers the schema (#43): a table added later is either deleted (in the list,
with the trigger that refuses rows of a deleted run) or kept on purpose, never forgotten."""

from sqlalchemy import Engine, text

import app.models  # noqa: F401 - registers every table on Base.metadata
from app.db import Base
from app.deletion.data_classes import (
    COUNT_KEYS,
    DATA_CLASSES,
    KEPT_TABLES,
    PUBLIC_COUNTS,
    RUN_CONTENT,
)


def test_every_table_is_deleted_or_kept_on_purpose() -> None:
    deleted = {data_class.model.__tablename__ for data_class in DATA_CLASSES}
    tables = {table.name for table in Base.metadata.sorted_tables}

    assert deleted.isdisjoint(KEPT_TABLES)
    assert tables == deleted | set(KEPT_TABLES)


def test_every_table_that_points_to_a_run_is_run_content_or_kept() -> None:
    run_content = {data_class.model.__tablename__ for data_class in RUN_CONTENT}
    pointing = {
        table.name
        for table in Base.metadata.sorted_tables
        for key in table.foreign_keys
        if key.column.table.name == "profile_runs" and table.name != "profile_runs"
    }

    assert pointing == run_content | {"llm_usage"}  # LLM usage keeps the run id


def test_every_table_of_run_content_refuses_rows_of_a_deleted_run(engine: Engine) -> None:
    with engine.connect() as connection:
        guarded = set(
            connection.scalars(
                text(
                    "SELECT event_object_table FROM information_schema.triggers "
                    "WHERE action_statement LIKE '%refuse_rows_of_deleted_run%' "
                    "AND event_manipulation = 'INSERT'"
                )
            )
        )

    assert guarded == {data_class.model.__tablename__ for data_class in RUN_CONTENT}


def test_the_public_counts_are_counts_of_the_list() -> None:
    assert set(PUBLIC_COUNTS.values()) <= set(COUNT_KEYS)
    assert list(PUBLIC_COUNTS) == [
        "profiles",
        "source_documents",
        "facts",
        "assessment_statements",
        "buyer_inputs",
        "identity_chats",
    ]
