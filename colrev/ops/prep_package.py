"""Shared helpers for invoking metadata preparation packages."""

from __future__ import annotations

import inspect
import typing

import colrev.record.record
import colrev.record.record_prep

if typing.TYPE_CHECKING:  # pragma: no cover
    import colrev.package_manager.package_base_classes as base_classes


_NO_QUALITY_MODEL = object()


def run_prep_package(
    *,
    endpoint: base_classes.PrepPackageBaseClass,
    record: colrev.record.record_prep.PrepRecord,
    quality_model: typing.Any = _NO_QUALITY_MODEL,
) -> colrev.record.record.Record:
    """Run one prep package in either project or standalone preparation.

    Project operations pass their quality model, while standalone preparation
    omits it. Signature inspection also supports older packages that implement
    the base ``prepare(record)`` interface only.
    """
    prepare_parameters = inspect.signature(endpoint.prepare).parameters
    if quality_model is not _NO_QUALITY_MODEL and (
        len(prepare_parameters) > 1
        or any(
            parameter.kind == inspect.Parameter.VAR_POSITIONAL
            for parameter in prepare_parameters.values()
        )
    ):
        return endpoint.prepare(record, quality_model)  # type: ignore[call-arg]
    return endpoint.prepare(record)
