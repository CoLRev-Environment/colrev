"""Tests for preparation of bibliographies outside CoLRev projects."""

import io
from pathlib import Path
from typing import Any

import bibliography_io
import pytest
from click.testing import CliRunner
from pydantic import BaseModel

import colrev.ops.prep
import colrev.ops.prep_standalone
import colrev.record.record
import colrev.record.record_similarity
import colrev.ui_cli.cli
from colrev.constants import EndpointType, Fields
from colrev.ops.prep_standalone import StandalonePreparationError as StandalonePreparationError
from colrev.ops.prep_standalone import StandalonePrepContext as StandalonePrepContext
from colrev.ops.prep_standalone import prepare_standalone_file as prepare_standalone_file
from colrev.packages.crossref.src.crossref_prep import CrossrefMetadataPrep
from colrev.packages.dblp.src import dblp as dblp_connector
from colrev.packages.dblp.src.dblp_metadata_prep import DBLPMetadataPrep
from colrev.record.record_prep import PrepRecord


class _ConfiguredPrepPackage:
    standalone_supported = True

    class Settings(BaseModel):
        endpoint: str
        suffix: str = ""

    settings_class = Settings

    def __init__(self, *, prep_operation: Any, settings: dict[str, Any]) -> None:
        del prep_operation
        self.settings = settings

    def prepare(self, record: PrepRecord) -> PrepRecord:
        _PACKAGE_ORDER.append(self.settings["endpoint"])
        record.data[Fields.TITLE] += self.settings.get("suffix", "")
        return record


class _AddProvenancePrepPackage:
    standalone_supported = True

    def __init__(self, *, prep_operation: Any, settings: dict[str, Any]) -> None:
        del prep_operation, settings

    def prepare(self, record: PrepRecord) -> PrepRecord:
        record.data[Fields.D_PROV] = {
            Fields.ABSTRACT: {"source": "test-prep", "note": ""}
        }
        record.data[Fields.MD_PROV] = {
            Fields.TITLE: {"source": "test-prep", "note": ""}
        }
        return record


class _PackageManager:
    def __init__(self, endpoints: dict[str, type[Any]]) -> None:
        self.endpoints = endpoints

    def get_package_endpoint_class(
        self, *, package_type: EndpointType, package_identifier: str
    ) -> type[Any]:
        assert package_type == EndpointType.prep
        return self.endpoints[package_identifier]


_PACKAGE_ORDER: list[str] = []


def _write_bibliography(path: Path) -> None:
    bibliography_io.write(
        {
            "Paper2020": {
                Fields.ID: "Paper2020",
                Fields.ENTRYTYPE: "article",
                Fields.TITLE: "Existing title",
                Fields.ABSTRACT: "Keep this abstract",
                Fields.MD_PROV: {
                    Fields.TITLE: {"source": "original-import", "note": ""}
                },
            }
        },
        path=path,
        format="bib",
        mapping_fields={Fields.MD_PROV, Fields.D_PROV},
        list_fields={Fields.ORIGIN},
        primary=True,
    )


def _load_bibliography(path: Path) -> dict:
    return bibliography_io.load_primary(
        path,
        mapping_fields={Fields.MD_PROV, Fields.D_PROV},
        list_fields={Fields.ORIGIN},
    )


def test_standalone_file_uses_order_and_preserves_data(tmp_path: Path) -> None:
    """Selected packages execute in order and records are marked prepared."""
    _PACKAGE_ORDER.clear()
    input_file = tmp_path / "references.bib"
    output_file = tmp_path / "prepared.bib"
    _write_bibliography(input_file)
    manager = _PackageManager(
        {"test.first": _ConfiguredPrepPackage, "test.second": _ConfiguredPrepPackage}
    )
    progress_events: list[tuple[int, int, str, str | None, int]] = []

    def track_progress(
        record_index: int,
        total_records: int,
        record_id: str,
        package_identifier: str | None,
        skipped_records: int,
    ) -> None:
        progress_events.append(
            (
                record_index,
                total_records,
                record_id,
                package_identifier,
                skipped_records,
            )
        )

    prepared_path = prepare_standalone_file(
        input_file=input_file,
        output_file=output_file,
        packages=["test.first", "test.second"],
        package_config={"test.first": {"suffix": " first"}},
        package_manager=manager,  # type: ignore[arg-type]
        progress_callback=track_progress,
    )

    assert prepared_path == output_file
    assert _PACKAGE_ORDER == ["test.first", "test.second"]
    assert progress_events == [
        (1, 1, "Paper2020", "test.first", 0),
        (1, 1, "Paper2020", "test.second", 0),
        (1, 1, "Paper2020", None, 0),
    ]
    assert _load_bibliography(input_file)["Paper2020"][Fields.TITLE] == "Existing title"
    prepared = _load_bibliography(output_file)["Paper2020"]
    assert prepared[Fields.ID] == "Paper2020"
    assert prepared[Fields.TITLE] == "Existing title first"
    assert prepared[Fields.ABSTRACT] == "Keep this abstract"
    assert prepared[Fields.MD_PROV] == {
        Fields.TITLE: {"source": "original-import", "note": ""}
    }
    assert prepared[Fields.STATUS] == "md_prepared"


def test_standalone_file_updates_input_in_place(tmp_path: Path) -> None:
    """The input file is the default output destination."""
    _PACKAGE_ORDER.clear()
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    manager = _PackageManager({"test.only": _ConfiguredPrepPackage})

    prepared_path = prepare_standalone_file(
        input_file=input_file,
        packages=["test.only"],
        package_config={"test.only": {"suffix": " prepared"}},
        package_manager=manager,  # type: ignore[arg-type]
    )

    assert prepared_path == input_file
    prepared = _load_bibliography(input_file)["Paper2020"]
    assert prepared[Fields.ID] == "Paper2020"
    assert prepared[Fields.TITLE] == "Existing title prepared"
    assert prepared[Fields.STATUS] == "md_prepared"


@pytest.mark.parametrize(
    "original_provenance_fields",
    [
        pytest.param(set(), id="none"),
        pytest.param({Fields.D_PROV}, id="data-provenance"),
        pytest.param({Fields.MD_PROV}, id="masterdata-provenance"),
        pytest.param({Fields.D_PROV, Fields.MD_PROV}, id="both"),
    ],
)
def test_standalone_file_drops_new_provenance_fields(
    tmp_path: Path, original_provenance_fields: set[str]
) -> None:
    """Prep packages cannot introduce provenance absent from the input."""
    input_file = tmp_path / "references.bib"
    record_data: dict[str, Any] = {
        Fields.ID: "Paper2020",
        Fields.ENTRYTYPE: "article",
        Fields.TITLE: "Existing title",
    }
    for provenance_field in original_provenance_fields:
        record_data[provenance_field] = {
            "original": {"source": "original-import", "note": ""}
        }
    bibliography_io.write(
        {"Paper2020": record_data},
        path=input_file,
        format="bib",
        mapping_fields={Fields.MD_PROV, Fields.D_PROV},
        list_fields={Fields.ORIGIN},
        primary=True,
    )
    manager = _PackageManager({"test.provenance": _AddProvenancePrepPackage})

    prepare_standalone_file(
        input_file=input_file,
        packages=["test.provenance"],
        package_manager=manager,  # type: ignore[arg-type]
    )

    prepared = _load_bibliography(input_file)["Paper2020"]
    expected_provenance = {
        Fields.D_PROV: {Fields.ABSTRACT: {"source": "test-prep", "note": ""}},
        Fields.MD_PROV: {Fields.TITLE: {"source": "test-prep", "note": ""}},
    }
    for provenance_field, expected_value in expected_provenance.items():
        if provenance_field in original_provenance_fields:
            assert prepared[provenance_field] == expected_value
        else:
            assert provenance_field not in prepared


def test_standalone_file_skips_existing_prepared_records(tmp_path: Path) -> None:
    """Records already marked md_prepared are not sent to packages again."""
    _PACKAGE_ORDER.clear()
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    records = _load_bibliography(input_file)
    records["Paper2020"][Fields.STATUS] = "md_prepared"
    bibliography_io.write(
        records,
        path=input_file,
        format="bib",
        mapping_fields={Fields.MD_PROV, Fields.D_PROV},
        list_fields={Fields.ORIGIN},
        primary=True,
    )
    manager = _PackageManager({"test.only": _ConfiguredPrepPackage})
    progress_events: list[tuple[int, int, str, str | None, int]] = []

    prepare_standalone_file(
        input_file=input_file,
        packages=["test.only"],
        package_manager=manager,  # type: ignore[arg-type]
        progress_callback=lambda *event: progress_events.append(event),
    )

    assert _PACKAGE_ORDER == []
    assert progress_events == [(0, 0, "", None, 1)]
    assert _load_bibliography(input_file)["Paper2020"][Fields.STATUS] == "md_prepared"


def test_standalone_file_processes_only_unprepared_records(
    tmp_path: Path,
) -> None:
    """Reruns skip prepared records and progress counts only pending records."""
    _PACKAGE_ORDER.clear()
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    records = _load_bibliography(input_file)
    records["Paper2020"][Fields.STATUS] = "md_prepared"
    records["Paper2021"] = {
        Fields.ID: "Paper2021",
        Fields.ENTRYTYPE: "article",
        Fields.TITLE: "Another title",
        Fields.ABSTRACT: "Another abstract",
    }
    bibliography_io.write(
        records,
        path=input_file,
        format="bib",
        mapping_fields={Fields.MD_PROV, Fields.D_PROV},
        list_fields={Fields.ORIGIN},
        primary=True,
    )
    manager = _PackageManager({"test.only": _ConfiguredPrepPackage})
    progress_events: list[tuple[int, int, str, str | None, int]] = []

    prepare_standalone_file(
        input_file=input_file,
        packages=["test.only"],
        package_config={"test.only": {"suffix": " prepared"}},
        package_manager=manager,  # type: ignore[arg-type]
        progress_callback=lambda *event: progress_events.append(event),
    )

    prepared = _load_bibliography(input_file)
    assert _PACKAGE_ORDER == ["test.only"]
    assert prepared["Paper2020"][Fields.TITLE] == "Existing title"
    assert prepared["Paper2020"][Fields.STATUS] == "md_prepared"
    assert prepared["Paper2021"][Fields.TITLE] == "Another title prepared"
    assert prepared["Paper2021"][Fields.STATUS] == "md_prepared"
    assert progress_events == [
        (1, 1, "Paper2021", "test.only", 1),
        (1, 1, "Paper2021", None, 1),
    ]


def test_standalone_file_can_disable_status_marking(tmp_path: Path) -> None:
    """The API opt-out preserves missing and existing statuses."""
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    manager = _PackageManager({"test.only": _ConfiguredPrepPackage})

    prepare_standalone_file(
        input_file=input_file,
        packages=["test.only"],
        package_manager=manager,  # type: ignore[arg-type]
        mark_prepared=False,
    )

    prepared = _load_bibliography(input_file)["Paper2020"]
    assert Fields.STATUS not in prepared

    records = _load_bibliography(input_file)
    records["Paper2020"][Fields.STATUS] = "md_needs_manual_preparation"
    bibliography_io.write(
        records,
        path=input_file,
        format="bib",
        mapping_fields={Fields.MD_PROV, Fields.D_PROV},
        list_fields={Fields.ORIGIN},
        primary=True,
    )
    prepare_standalone_file(
        input_file=input_file,
        packages=["test.only"],
        package_manager=manager,  # type: ignore[arg-type]
        mark_prepared=False,
    )
    assert (
        _load_bibliography(input_file)["Paper2020"][Fields.STATUS]
        == "md_needs_manual_preparation"
    )


def test_standalone_file_rejects_project_only_package(tmp_path: Path) -> None:
    """Packages must opt in to standalone execution."""
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    manager = _PackageManager({"test.project_only": type("ProjectPackage", (), {})})

    with pytest.raises(StandalonePreparationError, match="requires a CoLRev project"):
        prepare_standalone_file(
            input_file=input_file,
            packages=["test.project_only"],
            package_manager=manager,  # type: ignore[arg-type]
        )


def test_standalone_file_rejects_unsupported_format(tmp_path: Path) -> None:
    """Unsupported file formats explain the supported format set."""
    input_file = tmp_path / "references.ris"
    input_file.write_text("", encoding="utf-8")

    with pytest.raises(StandalonePreparationError, match="supports BibTeX"):
        prepare_standalone_file(input_file=input_file, packages=[])


def test_standalone_file_reports_invalid_bibtex(tmp_path: Path) -> None:
    """Malformed BibTeX reports a clear input error."""
    input_file = tmp_path / "references.bib"
    input_file.write_text("@article{incomplete", encoding="utf-8")

    with pytest.raises(StandalonePreparationError, match="Could not read BibTeX"):
        prepare_standalone_file(input_file=input_file, packages=[])


def test_standalone_file_rejects_unknown_package_settings(tmp_path: Path) -> None:
    """Package configuration keys are validated rather than ignored."""
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    manager = _PackageManager({"test.only": _ConfiguredPrepPackage})

    with pytest.raises(StandalonePreparationError, match="Unknown setting"):
        prepare_standalone_file(
            input_file=input_file,
            packages=["test.only"],
            package_config={"test.only": {"not_a_setting": "value"}},
            package_manager=manager,  # type: ignore[arg-type]
        )


def test_crossref_standalone_path_does_not_use_project_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crossref metadata can be prepared with its network service mocked."""
    package = CrossrefMetadataPrep(
        prep_operation=StandalonePrepContext(),  # type: ignore[arg-type]
        settings={"endpoint": "colrev.crossref"},
    )
    original_record = PrepRecord(
        {
            Fields.ID: "Paper2020",
            Fields.ENTRYTYPE: "article",
            Fields.TITLE: "A sufficiently long title",
            Fields.DOI: "10.1234/example",
            Fields.ORIGIN: [],
        }
    )
    retrieved_record = PrepRecord(
        {
            Fields.ID: "CrossrefRecord",
            Fields.ENTRYTYPE: "article",
            Fields.TITLE: "A sufficiently long title",
        }
    )
    merged_sources = []
    prep_sources = []
    monkeypatch.setattr(
        "colrev.packages.crossref.src.crossref_search_source.query_doi",
        lambda doi: retrieved_record,
    )
    monkeypatch.setattr(
        colrev.record.record_similarity, "matches", lambda record_a, record_b: True
    )
    monkeypatch.setattr(
        package.crossref_source,
        "_prep_crossref_record",
        lambda **kwargs: prep_sources.append(kwargs["crossref_source"]),
    )
    monkeypatch.setattr(
        colrev.record.record.Record,
        "merge",
        lambda record, merging_record, **kwargs: merged_sources.append(
            kwargs["default_source"]
        ),
    )

    package.prepare(original_record)

    assert merged_sources == ["colrev.crossref"]
    assert prep_sources == ["colrev.crossref"]
    assert not hasattr(package.prep_operation, "review_manager")


def test_dblp_standalone_path_mocks_metadata_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DBLP uses its API but does not save feed records or set workflow state."""
    monkeypatch.setattr(
        "colrev.env.environment_manager.EnvironmentManager.get_name_mail_from_git",
        lambda: ("Test User", "test@example.org"),
    )

    class _MockDBLPAPI:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        def set_url_from_query(self) -> None:
            pass

        def retrieve_records(self) -> list[PrepRecord]:
            return [
                PrepRecord(
                    {
                        Fields.ID: "DBLPRecord",
                        Fields.ENTRYTYPE: "article",
                        Fields.TITLE: "A sufficiently long title",
                        "dblp_key": "journals/test/2020",
                    }
                )
            ]

    monkeypatch.setattr(dblp_connector.dblp_api, "DBLPAPI", _MockDBLPAPI)
    monkeypatch.setattr(
        colrev.record.record_similarity, "matches", lambda record_a, record_b: True
    )
    merged_sources = []
    monkeypatch.setattr(
        colrev.record.record.Record,
        "merge",
        lambda record, merging_record, **kwargs: merged_sources.append(
            kwargs["default_source"]
        ),
    )
    package = DBLPMetadataPrep(
        prep_operation=StandalonePrepContext(),  # type: ignore[arg-type]
        settings={"endpoint": "colrev.dblp"},
    )
    record = PrepRecord(
        {
            Fields.ID: "Paper2020",
            Fields.ENTRYTYPE: "article",
            Fields.TITLE: "A sufficiently long title",
            Fields.ORIGIN: [],
        }
    )

    package.prepare(record)

    assert merged_sources == ["colrev.dblp"]
    assert Fields.STATUS not in record.data
    assert not hasattr(package.prep_operation, "review_manager")


def test_standalone_cli_does_not_initialize_a_review_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """File mode runs directly from a non-project working directory."""
    _PACKAGE_ORDER.clear()
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    manager = _PackageManager({"colrev.crossref": _ConfiguredPrepPackage})
    monkeypatch.setattr(colrev.ops.prep_standalone, "PackageManager", lambda: manager)
    monkeypatch.setattr(
        colrev.ui_cli.cli,
        "get_review_manager",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("file mode must not create a ReviewManager")
        ),
    )
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(
        colrev.ui_cli.cli.prep,
        ["--file", str(input_file)],
    )

    assert result.exit_code == 0, result.output
    assert "Preparing 1/1: Paper2020 [colrev.crossref]" in result.output
    assert "Prepared 1/1: Paper2020" in result.output
    assert "Prepared bibliography written" in result.output
    assert _PACKAGE_ORDER == ["colrev.crossref"]


def test_standalone_tty_progress_clears_line_on_finish() -> None:
    """Interactive progress updates the current line and finishes cleanly."""

    class _TTYStream(io.StringIO):
        def isatty(self) -> bool:
            return True

    stream = _TTYStream()
    progress = colrev.ui_cli.cli._StandalonePrepProgress(stream=stream)

    progress.update(1, 2, "Paper2020", "colrev.crossref", 0)
    progress.update(1, 2, "Paper2020", None, 0)
    progress.finish()

    output = stream.getvalue()
    assert "\rPreparing 1/2: Paper2020 [colrev.crossref]" in output
    assert "\rPrepared 1/2: Paper2020" in output
    assert output.endswith("\n")


def test_standalone_cli_rejects_project_only_options(tmp_path: Path) -> None:
    """Incompatible project operation flags receive a Click usage error."""
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)

    result = CliRunner().invoke(
        colrev.ui_cli.cli.prep,
        ["--file", str(input_file), "--polish"],
    )

    assert result.exit_code != 0
    assert "cannot be combined" in result.output


def test_standalone_cli_can_disable_prepared_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI flag opts out of marking newly prepared records."""
    _PACKAGE_ORDER.clear()
    input_file = tmp_path / "references.bib"
    _write_bibliography(input_file)
    manager = _PackageManager({"test.only": _ConfiguredPrepPackage})
    monkeypatch.setattr(colrev.ops.prep_standalone, "PackageManager", lambda: manager)

    result = CliRunner().invoke(
        colrev.ui_cli.cli.prep,
        [
            "--file",
            str(input_file),
            "--packages",
            "test.only",
            "--no-mark-prepared",
        ],
    )

    assert result.exit_code == 0, result.output
    assert Fields.STATUS not in _load_bibliography(input_file)["Paper2020"]
    assert _PACKAGE_ORDER == ["test.only"]


def test_no_mark_prepared_requires_standalone_file() -> None:
    """The status opt-out cannot alter project-based preparation."""
    result = CliRunner().invoke(
        colrev.ui_cli.cli.prep,
        ["--no-mark-prepared"],
    )

    assert result.exit_code != 0
    assert "require --file" in result.output
