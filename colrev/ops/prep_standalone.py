"""Prepare bibliographic files without initializing a CoLRev project."""

from __future__ import annotations

import typing
from copy import deepcopy
from pathlib import Path

from bibliography_io import load_primary, write
from bibliography_io.exceptions import BibliographyIOError

import colrev.exceptions as colrev_exceptions
import colrev.record.record
import colrev.record.record_prep
from colrev.constants import EndpointType, Fields, RecordState
from colrev.ops.prep_package import run_prep_package
from colrev.package_manager.package_manager import PackageManager

if typing.TYPE_CHECKING:  # pragma: no cover
    import colrev.package_manager.package_base_classes as base_classes


STANDALONE_DEFAULT_PACKAGES = ("colrev.crossref",)
_MISSING_STANDALONE_STATUS = object()
StandalonePrepProgressCallback = typing.Callable[[int, int, str, str | None, int], None]


class StandalonePreparationError(colrev_exceptions.CoLRevException):
    """An error preparing a standalone bibliographic file."""


# pylint: disable=too-few-public-methods
class StandalonePrepContext:
    """Small package context for file preparation without a review project.

    This intentionally does not expose a ReviewManager. Packages that need
    project settings, a dataset, or other project resources must not opt in to
    standalone preparation.
    """

    standalone = True
    timeout = 30
    max_retries_on_error = 3
    polish = False
    force_mode = False
    verbose_mode = False


def _normalize_standalone_package_selection(
    *, packages: list[str] | None, package_config: dict | None
) -> tuple[list[str], dict]:
    selected_packages = list(
        STANDALONE_DEFAULT_PACKAGES if packages is None else packages
    )
    normalized_packages = [package.strip().lower() for package in selected_packages]
    if any(not package for package in normalized_packages):
        raise StandalonePreparationError("Package names must not be empty.")
    if len(set(normalized_packages)) != len(normalized_packages):
        raise StandalonePreparationError("A prep package was selected more than once.")

    if package_config is None:
        normalized_config = {}
    elif not isinstance(package_config, dict):
        raise StandalonePreparationError("Package configuration must be a JSON object.")
    else:
        normalized_config = {
            package_identifier.strip().lower(): options
            for package_identifier, options in package_config.items()
        }

    unknown_configured_packages = set(normalized_config) - set(normalized_packages)
    if unknown_configured_packages:
        raise StandalonePreparationError(
            "Package configuration provided for unselected package(s): "
            + ", ".join(sorted(unknown_configured_packages))
        )
    return normalized_packages, normalized_config


def _initialize_standalone_prep_packages(
    *,
    packages: list[str],
    package_config: dict,
    prep_context: StandalonePrepContext,
    package_manager: PackageManager,
) -> list[tuple[str, base_classes.PrepPackageBaseClass]]:
    endpoints = []
    for package_identifier in packages:
        try:
            endpoint_class = package_manager.get_package_endpoint_class(
                package_type=EndpointType.prep,
                package_identifier=package_identifier,
            )
        except Exception as exc:  # package discovery exposes several package errors
            raise StandalonePreparationError(
                f"Prep package '{package_identifier}' is unavailable or not installed: {exc}"
            ) from exc

        if not getattr(endpoint_class, "standalone_supported", False):
            raise StandalonePreparationError(
                f"Prep package '{package_identifier}' requires a CoLRev project and "
                "cannot be used with --file."
            )

        package_options = package_config.get(package_identifier, {})
        if not isinstance(package_options, dict):
            raise StandalonePreparationError(
                f"Configuration for '{package_identifier}' must be a JSON object."
            )
        if "endpoint" in package_options:
            raise StandalonePreparationError(
                f"Do not set 'endpoint' in the configuration for '{package_identifier}'."
            )
        settings = {"endpoint": package_identifier, **package_options}
        try:
            settings_class = getattr(endpoint_class, "settings_class", None)
            if settings_class is not None:
                setting_fields = getattr(settings_class, "model_fields", None)
                if setting_fields is None:
                    setting_fields = getattr(settings_class, "__fields__", {})
                unknown_settings = set(package_options) - set(setting_fields)
                if unknown_settings:
                    raise StandalonePreparationError(
                        f"Unknown setting(s) for '{package_identifier}': "
                        + ", ".join(sorted(unknown_settings))
                    )
                settings_class(**settings)
        except StandalonePreparationError:
            raise
        except Exception as exc:
            raise StandalonePreparationError(
                f"Invalid configuration for prep package '{package_identifier}': {exc}"
            ) from exc
        try:
            endpoint = endpoint_class(prep_operation=prep_context, settings=settings)
        except Exception as exc:
            raise StandalonePreparationError(
                f"Could not configure prep package '{package_identifier}': {exc}"
            ) from exc
        endpoints.append((package_identifier, endpoint))
    return endpoints


def _run_standalone_prep_package(
    *,
    package_identifier: str,
    endpoint: base_classes.PrepPackageBaseClass,
    record_id: str,
    record: colrev.record.record_prep.PrepRecord,
) -> colrev.record.record_prep.PrepRecord:
    try:
        result = run_prep_package(endpoint=endpoint, record=record)
    except Exception as exc:
        raise StandalonePreparationError(
            f"Prep package '{package_identifier}' failed for record "
            f"'{record_id}': {exc}"
        ) from exc
    if not isinstance(result, colrev.record.record.Record):
        raise StandalonePreparationError(
            f"Prep package '{package_identifier}' returned an invalid record "
            f"for '{record_id}'."
        )
    return colrev.record.record_prep.PrepRecord(result.data)


def _prepare_standalone_records(
    *,
    records: dict[str, dict],
    endpoints: list[tuple[str, base_classes.PrepPackageBaseClass]],
    progress_callback: StandalonePrepProgressCallback | None = None,
    mark_prepared: bool = True,
    skipped_records: int = 0,
) -> dict[str, dict]:
    prepared_records: dict[str, dict] = {}
    for record_index, (record_id, record_data) in enumerate(records.items(), start=1):
        prepared_record = colrev.record.record_prep.PrepRecord(deepcopy(record_data))
        original_provenance_fields = {
            field
            for field in (Fields.D_PROV, Fields.MD_PROV)
            if field in prepared_record.data
        }
        original_origin = Fields.ORIGIN in prepared_record.data
        if not original_origin:
            # Record.merge() combines origins when a metadata package supplies
            # a source. Keep an empty list available for that operation.
            prepared_record.data[Fields.ORIGIN] = []
        original_status = prepared_record.data.get(
            Fields.STATUS, _MISSING_STANDALONE_STATUS
        )
        if original_status is _MISSING_STANDALONE_STATUS:
            # Some existing merge routines expect a project status. This
            # transient value is removed before serialization.
            prepared_record.data[Fields.STATUS] = RecordState.md_imported
        for package_identifier, endpoint in endpoints:
            if progress_callback is not None:
                progress_callback(
                    record_index,
                    len(records),
                    record_id,
                    package_identifier,
                    skipped_records,
                )
            prepared_record = _run_standalone_prep_package(
                package_identifier=package_identifier,
                endpoint=endpoint,
                record_id=record_id,
                record=prepared_record,
            )

        for provenance_field in (Fields.D_PROV, Fields.MD_PROV):
            if provenance_field not in original_provenance_fields:
                prepared_record.data.pop(provenance_field, None)

        # Standalone files retain their IDs; marking prepared is opt-out.
        prepared_record.data[Fields.ID] = record_id
        if mark_prepared:
            prepared_record.data[Fields.STATUS] = RecordState.md_prepared.name
        elif original_status is not _MISSING_STANDALONE_STATUS:
            prepared_record.data[Fields.STATUS] = original_status
        else:
            prepared_record.data.pop(Fields.STATUS, None)
        if not original_origin and not prepared_record.data.get(Fields.ORIGIN):
            prepared_record.data.pop(Fields.ORIGIN, None)
        prepared_records[record_id] = prepared_record.get_data()
        if progress_callback is not None:
            progress_callback(
                record_index, len(records), record_id, None, skipped_records
            )
    return prepared_records


def _is_standalone_record_prepared(record_data: dict) -> bool:
    status = record_data.get(Fields.STATUS)
    return getattr(status, "name", status) == RecordState.md_prepared.name


def _partition_standalone_records(
    records: dict[str, dict],
) -> tuple[dict[str, dict], dict[str, dict]]:
    records_to_prepare: dict[str, dict] = {}
    skipped_records: dict[str, dict] = {}
    for record_id, record_data in records.items():
        destination = (
            skipped_records
            if _is_standalone_record_prepared(record_data)
            else records_to_prepare
        )
        destination[record_id] = record_data
    return records_to_prepare, skipped_records


def _get_standalone_prep_endpoints(
    *,
    packages: list[str],
    package_config: dict,
    package_manager: PackageManager | None,
    verbose: bool,
) -> list[tuple[str, base_classes.PrepPackageBaseClass]]:
    manager = package_manager or PackageManager()
    prep_context = StandalonePrepContext()
    prep_context.verbose_mode = verbose
    return _initialize_standalone_prep_packages(
        packages=packages,
        package_config=package_config,
        prep_context=prep_context,
        package_manager=manager,
    )


# pylint: disable=too-many-arguments
def prepare_standalone_file(
    *,
    input_file: Path,
    output_file: Path | None = None,
    packages: list[str] | None = None,
    package_config: dict[str, dict] | None = None,
    package_manager: PackageManager | None = None,
    progress_callback: StandalonePrepProgressCallback | None = None,
    mark_prepared: bool = True,
    verbose: bool = False,
) -> Path:
    """Prepare a BibTeX file using installed standalone-compatible packages.

    The input is only replaced after every record has been processed
    successfully. When ``output_file`` is omitted, the input file is updated
    in place. Records already marked ``md_prepared`` are skipped. Unless
    ``mark_prepared`` is false, successfully processed records are marked
    ``md_prepared``. The optional ``progress_callback`` receives record index,
    total, record ID, package ID, and the number of skipped records; a
    ``None`` package ID marks record completion.
    """
    input_file = Path(input_file)
    output_file = input_file if output_file is None else Path(output_file)

    if not input_file.is_file():
        raise StandalonePreparationError(
            f"Input bibliography file does not exist or is not a file: {input_file}"
        )
    if input_file.suffix.lower() not in {".bib", ".bibtex"}:
        raise StandalonePreparationError(
            f"Unsupported input format '{input_file.suffix or '(no extension)'}'. "
            "Standalone preparation currently supports BibTeX files (.bib, .bibtex)."
        )
    if output_file.suffix.lower() not in {".bib", ".bibtex"}:
        raise StandalonePreparationError(
            f"Unsupported output format '{output_file.suffix or '(no extension)'}'. "
            "Standalone preparation writes BibTeX files (.bib, .bibtex)."
        )

    normalized_packages, normalized_package_config = (
        _normalize_standalone_package_selection(
            packages=packages, package_config=package_config
        )
    )

    try:
        records = load_primary(
            input_file,
            mapping_fields={Fields.MD_PROV, Fields.D_PROV},
            list_fields={Fields.ORIGIN},
        )
    except (OSError, UnicodeError, ValueError, TypeError, BibliographyIOError) as exc:
        raise StandalonePreparationError(
            f"Could not read BibTeX bibliography '{input_file}': {exc}"
        ) from exc

    records_to_prepare, skipped_records = _partition_standalone_records(records)

    prepared_records = {}
    if records_to_prepare:
        endpoints = _get_standalone_prep_endpoints(
            packages=normalized_packages,
            package_config=normalized_package_config,
            package_manager=package_manager,
            verbose=verbose,
        )
        prepared_records = _prepare_standalone_records(
            records=records_to_prepare,
            endpoints=endpoints,
            progress_callback=progress_callback,
            mark_prepared=mark_prepared,
            skipped_records=len(skipped_records),
        )
    elif progress_callback is not None:
        progress_callback(0, 0, "", None, len(skipped_records))
    prepared_records.update(skipped_records)

    try:
        write(
            prepared_records,
            path=output_file,
            format="bib",
            mapping_fields={Fields.MD_PROV, Fields.D_PROV},
            list_fields={Fields.ORIGIN},
            primary=True,
        )
    except (OSError, UnicodeError, ValueError, TypeError, BibliographyIOError) as exc:
        raise StandalonePreparationError(
            f"Could not write prepared bibliography '{output_file}': {exc}"
        ) from exc

    return output_file
