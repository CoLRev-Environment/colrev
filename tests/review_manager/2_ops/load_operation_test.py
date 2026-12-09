"""Tests of the CoLRev load operation."""

from typing import Any
from unittest.mock import Mock

import pytest

import colrev.exceptions as colrev_exceptions
import colrev.review_manager
from colrev.constants import Fields, RecordState


def test_load_drops_empty_fields(
    base_repo_review_manager: colrev.review_manager.ReviewManager,
) -> None:
    """Empty optional fields are omitted from loaded records."""
    load_operation = base_repo_review_manager.get_load_operation()
    source_record: dict[str, Any] = {
        Fields.ID: "empty-keywords",
        Fields.ENTRYTYPE: "article",
        Fields.TITLE: "A record with no keywords",
        "keywords": "",
    }

    load_operation._validate_source_records(  # type: ignore[arg-type]
        [source_record], source=Mock(source_identifier="test source")
    )

    assert "keywords" not in source_record

    source_record[Fields.ORIGIN] = ["test.bib/empty-keywords"]
    source_record[Fields.STATUS] = RecordState.md_retrieved
    records: dict = {}
    load_operation.import_record(record_dict=source_record, records=records)

    assert "keywords" not in records["empty-keywords"]


def test_load_still_rejects_empty_record_id(
    base_repo_review_manager: colrev.review_manager.ReviewManager,
) -> None:
    """An empty ID is removed and rejected as a required structural field."""
    load_operation = base_repo_review_manager.get_load_operation()
    source_record = {
        Fields.ID: "",
        Fields.ENTRYTYPE: "article",
        Fields.TITLE: "A record with an empty ID",
    }

    with pytest.raises(colrev_exceptions.ImportException):
        load_operation._validate_source_records(  # type: ignore[arg-type]
            [source_record], source=Mock(source_identifier="test source")
        )

    assert Fields.ID not in source_record
