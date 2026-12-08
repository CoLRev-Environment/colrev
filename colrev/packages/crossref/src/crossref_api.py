#! /usr/bin/env python
"""Crossref API."""

from __future__ import annotations

import contextlib
import os
import re
import typing
import urllib
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from time import sleep

import requests
import requests_cache
from rapidfuzz import fuzz

import colrev.exceptions as colrev_exceptions
import colrev.record.record_prep
import colrev.utils
from colrev.constants import Colors
from colrev.constants import Fields
from colrev.constants import Filepaths
from colrev.packages.crossref.src import record_transformer

LIMIT = 1000
MAXOFFSET = 10000
CROSSREF_EMAIL_ENV_VAR = "CROSSREF_EMAIL"
_DEFAULT_EMAIL = "my@email.edu"

SESSION = requests_cache.CachedSession(
    str(Filepaths.LOCAL_ENVIRONMENT_DIR / Path("crossref_cache.sqlite")),
    backend="sqlite",
    expire_after=timedelta(days=30),
)


class CrossrefAPIError(Exception):
    """Crossref API Error."""


class MaxOffsetError(CrossrefAPIError):
    """Max Offset Error."""


# pylint: disable=too-few-public-methods
class HTTPRequest:
    """HTTP Request."""

    def __init__(self, *, timeout: int, cache: bool = True) -> None:
        """Initialize the instance."""
        self.rate_limits = {"x-rate-limit-limit": 50, "x-rate-limit-interval": 1}
        self.timeout = timeout
        self.cache = cache

    def _update_rate_limits(self, headers: dict) -> None:

        with contextlib.suppress(ValueError):
            self.rate_limits["x-rate-limit-limit"] = int(
                headers.get("x-rate-limit-limit", 50)
            )

        with contextlib.suppress(ValueError):
            interval_value = int(headers.get("x-rate-limit-interval", "1s")[:-1])

        interval_scope = headers.get("x-rate-limit-interval", "1s")[-1]

        if interval_scope == "m":
            interval_value = interval_value * 60

        if interval_scope == "h":
            interval_value = interval_value * 60 * 60

        self.rate_limits["x-rate-limit-interval"] = interval_value

    def _get_throttling_time(self) -> float:
        """"""
        return (
            self.rate_limits["x-rate-limit-interval"]
            / self.rate_limits["x-rate-limit-limit"]
        )

    # pylint: disable=too-many-arguments
    def retrieve(
        self,
        endpoint: str,
        headers: dict,
        data: typing.Optional[dict] = None,
        only_headers: bool = False,
        skip_throttle: bool = False,
    ) -> requests.Response:
        """Retrieve data from a given endpoint."""
        if only_headers is True:
            return requests.head(endpoint, timeout=2)

        if self.cache:
            result = SESSION.get(
                endpoint, params=data, timeout=self.timeout, headers=headers
            )
        else:
            result = requests.get(
                endpoint, params=data, timeout=self.timeout, headers=headers
            )

        if not skip_throttle:
            self._update_rate_limits(result.headers)
            sleep(self._get_throttling_time())

        return result


class Endpoint:
    """Endpoint."""

    cursor_as_iter_method = False

    def __init__(
        self,
        request_url: str,
        *,
        email: str = "",
        cache: bool = True,
        crossref_plus_token: str = "",
    ) -> None:
        """Initialize the instance."""
        self.httpr = HTTPRequest(timeout=60, cache=cache)

        self.headers = {
            "user-agent": f"colrev/{version('colrev')} "
            + f"(https://github.com/CoLRev-Environment/colrev; mailto:{email})"
        }
        self.crossref_plus_token = crossref_plus_token
        if crossref_plus_token:
            self.headers["Crossref-Plus-API-Token"] = self.crossref_plus_token
        if not request_url.startswith(CrossrefAPI._api_url):
            raise AssertionError(f"Unexpected URL: {request_url}")
        self.request_url = request_url
        self.request_params: typing.Dict[str, str] = {}
        self.timeout = 60

    @property
    def _rate_limits(self) -> dict:
        request_url = str(self.request_url)

        result = self.httpr.retrieve(
            request_url,
            only_headers=True,
            headers=self.headers,
            skip_throttle=True,
        )

        return {
            "x-rate-limit-limit": result.headers.get("x-rate-limit-limit", "undefined"),
            "x-rate-limit-interval": result.headers.get(
                "x-rate-limit-interval", "undefined"
            ),
        }

    def _escaped_pagging(self) -> dict:
        escape_pagging = ["offset", "rows"]
        request_params = dict(self.request_params)

        for item in escape_pagging:
            with contextlib.suppress(KeyError):
                del request_params[item]

        return request_params

    @property
    def version(self) -> str:
        """API version."""
        request_params = dict(self.request_params)
        request_url = str(self.request_url)

        result = self.httpr.retrieve(
            request_url,
            data=request_params,
            headers=self.headers,
        ).json()

        return result["message-version"]

    def get_nr(self) -> int:
        """Retrieve the total number of records resulting from a query."""
        request_params = dict(self.request_params)
        request_url = str(self.request_url)
        request_params["rows"] = "0"

        try:
            result = self.httpr.retrieve(
                request_url,
                data=request_params,
                headers=self.headers,
            ).json()
        except requests.exceptions.RequestException as exc:
            raise colrev_exceptions.ServiceNotAvailableException(
                f"Crossref ({Colors.ORANGE}check https://status.crossref.org/{Colors.END})"
            ) from exc

        return int(result["message"].get("total-results", 0))

    def get_dois(self) -> typing.List[str]:
        """Retrieve the dois resulting from a query."""
        request_params = dict(self.request_params)
        request_url = str(self.request_url)

        try:
            result = self.httpr.retrieve(
                request_url,
                data=request_params,
                headers=self.headers,
            ).json()
        except requests.exceptions.RequestException as exc:
            raise colrev_exceptions.ServiceNotAvailableException(
                f"Crossref ({Colors.ORANGE}check https://status.crossref.org/{Colors.END})"
            ) from exc

        return [item["DOI"] for item in result["message"]["items"]]

    @property
    def url(self) -> str:
        """Retrieve the url that will be used as a HTTP request."""
        request_params = self._escaped_pagging()
        sorted_request_params = sorted(request_params.items())

        req = requests.Request(
            "get", self.request_url, params=sorted_request_params
        ).prepare()

        return req.url

    # pylint: disable=too-many-branches
    # pylint: disable=too-many-return-statements
    def __iter__(self) -> typing.Iterator[dict]:
        """Return an iterator."""
        request_url = str(self.request_url)

        if request_url.startswith("https://api.crossref.org/works/"):
            result = self.httpr.retrieve(
                request_url,
                headers=self.headers,
            )

            if result.status_code == 404:
                return

            result = result.json()

            yield result["message"]

            return

        if self.cursor_as_iter_method is True:
            request_params = dict(self.request_params)
            request_params["cursor"] = "*"
            request_params["rows"] = str(LIMIT)
            while True:

                self.httpr.cache = False
                result = self.httpr.retrieve(
                    request_url,
                    data=request_params,
                    headers=self.headers,
                )
                self.httpr.cache = True

                if result.status_code == 404:
                    return

                result = result.json()

                if len(result["message"]["items"]) == 0:
                    return

                yield from result["message"]["items"]

                request_params["cursor"] = result["message"]["next-cursor"]

        else:
            request_params = dict(self.request_params)
            request_params["offset"] = "0"
            request_params["rows"] = str(LIMIT)
            while True:
                result = self.httpr.retrieve(
                    request_url,
                    data=request_params,
                    headers=self.headers,
                )

                if result.status_code == 404:
                    return

                result = result.json()

                if (
                    "message" not in result
                    or "items" not in result["message"]
                    or len(result["message"]["items"]) == 0
                ):
                    return

                yield from result["message"]["items"]

                request_params["offset"] = str(int(request_params["offset"]) + LIMIT)

                if int(request_params["offset"]) >= MAXOFFSET:
                    msg = "Offset exceded the max offset of %d"
                    raise MaxOffsetError(msg, MAXOFFSET)


class CrossrefAPI:
    """Crossref API."""

    _default_email_warning_shown = False

    ISSN_REGEX = r"^\d{4}-?\d{3}[\dxX]$"
    YEAR_SCOPE_REGEX = r"^\d{4}-\d{4}$"

    # https://github.com/CrossRef/rest-api-doc
    _api_url = "https://api.crossref.org/"

    last_updated: str = ""

    _availability_exception_message = (
        f"Crossref ({Colors.ORANGE}check https://status.crossref.org/{Colors.END})"
    )

    # pylint: disable=too-many-arguments
    def __init__(
        self,
        *,
        url: str,
        email: str = _DEFAULT_EMAIL,
        rerun: bool = False,
        cache: typing.Optional[bool] = None,
    ):
        """Initialize the instance."""
        if not url.startswith(self._api_url):
            raise AssertionError(f"Unexpected URL: {url}")
        self.url = url

        email = os.getenv(CROSSREF_EMAIL_ENV_VAR) or email
        self.email = email
        if email == _DEFAULT_EMAIL and not CrossrefAPI._default_email_warning_shown:
            CrossrefAPI._default_email_warning_shown = True
            print(
                "Warning: Using default email for Crossref API. "
                "Please set a valid email to comply with Crossref's polite usage policy. "
                "Set it with:\n  "
                f'{Colors.ORANGE}export {CROSSREF_EMAIL_ENV_VAR}="your@email.com"'
                f"{Colors.END}"
            )

        self.rerun = rerun
        # default: disable cache in CI; but allow explicit override
        if cache is None:
            self.cache = not colrev.utils.in_ci_environment()
        else:
            self.cache = cache

    def check_availability(self) -> None:
        """Check the availability of the API."""
        try:
            # pylint: disable=duplicate-code
            test_rec = {
                Fields.DOI: "10.17705/1cais.04607",
                Fields.AUTHOR: "Schryen, Guido and Wagner, Gerit and Benlian, Alexander "
                "and Paré, Guy",
                Fields.TITLE: "A Knowledge Development Perspective on Literature Reviews: "
                "Validation of a new Typology in the IS Field",
                Fields.ID: "SchryenEtAl2021",
                Fields.JOURNAL: "Communications of the Association for Information Systems",
                Fields.ENTRYTYPE: "article",
            }

            returned_record = self.crossref_query(
                record_input=colrev.record.record_prep.PrepRecord(test_rec),
                jour_vol_iss_list=False,
            )[0]

            if 0 != len(returned_record.data):
                if returned_record.data[Fields.TITLE] != test_rec[Fields.TITLE]:
                    raise AssertionError("Returned title does not match test record")
                if returned_record.data[Fields.AUTHOR] != test_rec[Fields.AUTHOR]:
                    raise AssertionError("Returned author does not match test record")
            else:
                raise colrev_exceptions.ServiceNotAvailableException(
                    self._availability_exception_message
                )
        except (requests.exceptions.RequestException, IndexError) as exc:
            raise colrev_exceptions.ServiceNotAvailableException(
                self._availability_exception_message
            ) from exc

    def get_url(self) -> str:
        """Get the url for the Crossref API."""
        url = self.url
        if not self.rerun and self.last_updated:
            # see https://api.staging.crossref.org/swagger-ui/
            # index.html#/Journals/get_journals__issn__works
            # "Notes on incremental metadata updates"

            last_updated = self.last_updated.split("T", maxsplit=1)[0]
            url = url + f"?filter=from-index-date:{last_updated}"

        return url

    def get_len_total(self) -> int:
        """Get the total number of records from Crossref based on the parameters."""
        endpoint = Endpoint(self.url, email=self.email, cache=self.cache)
        return endpoint.get_nr()

    def get_number_of_records(self) -> int:
        """Get the number of records from Crossref based on the parameters."""
        endpoint = Endpoint(self.get_url(), email=self.email, cache=self.cache)
        return endpoint.get_nr()

    def get_records(self) -> typing.Iterator[colrev.record.record.Record]:
        """Get records from Crossref based on the parameters."""
        url = self.get_url()

        endpoint = Endpoint(url, email=self.email, cache=self.cache)
        if self.get_number_of_records() > 10000:
            endpoint.cursor_as_iter_method = True

        try:
            for item in endpoint:
                try:
                    yield record_transformer.json_to_record(item=item)
                except colrev_exceptions.RecordNotParsableException:
                    continue
        except requests.exceptions.RequestException as exc:
            raise colrev_exceptions.ServiceNotAvailableException(
                self._availability_exception_message
            ) from exc

    def _get_similarity(
        self, *, record: colrev.record.record.Record, retrieved_record_dict: dict
    ) -> float:
        title_similarity = fuzz.partial_ratio(
            retrieved_record_dict.get(Fields.TITLE, "NA").lower(),
            record.data.get(Fields.TITLE, "").lower(),
        )
        container_similarity = fuzz.partial_ratio(
            colrev.record.record_prep.PrepRecord(retrieved_record_dict)
            .get_container_title()
            .lower(),
            record.get_container_title().lower(),
        )
        weights = [0.6, 0.4]
        similarities = [title_similarity, container_similarity]

        similarity = sum(similarities[g] * weights[g] for g in range(len(similarities)))
        return similarity

    def _create_query_url(
        self, *, record: colrev.record.record.Record, jour_vol_iss_list: bool
    ) -> str:
        if jour_vol_iss_list:
            if not all(
                x in record.data for x in [Fields.JOURNAL, Fields.VOLUME, Fields.NUMBER]
            ):
                raise colrev_exceptions.NotEnoughDataToIdentifyException
            params = {}
            container_title = re.sub(r"[\W]+", " ", record.data[Fields.JOURNAL])
            params["query.container-title"] = container_title.replace("_", " ")

            query_field = ""
            if Fields.VOLUME in record.data:
                query_field = record.data[Fields.VOLUME]
            if Fields.NUMBER in record.data:
                query_field = query_field + "+" + record.data[Fields.NUMBER]
            params["query"] = query_field
            # params["rows"]  = "50"

        else:
            if Fields.TITLE not in record.data:
                raise colrev_exceptions.NotEnoughDataToIdentifyException()

            params = {}
            if not isinstance(record.data.get(Fields.YEAR, ""), str) or not isinstance(
                record.data.get(Fields.TITLE, ""), str
            ):
                print("year or title field not a string")
                print(record.data)
                raise AssertionError

            bibl = ""
            if Fields.TITLE in record.data and record.data[Fields.TITLE] not in [
                "",
                "NA",
                "UNKNOWN",
            ]:
                bibl += record.data[Fields.TITLE]
            if Fields.YEAR in record.data and record.data[Fields.YEAR] not in [
                "",
                "NA",
                "UNKNOWN",
            ]:
                bibl += record.data[Fields.YEAR]

            bibl = re.sub(r"[\W]+", "", bibl.replace(" ", "_"))
            params["query.bibliographic"] = bibl.replace("_", " ").rstrip("+")
            container_title = record.get_container_title()
            if "." not in container_title and container_title not in [
                "NA",
                "",
                "UNKNOWN",
            ]:
                container_title = container_title.replace(" ", "_")
                container_title = re.sub(r"[\W]+", "", container_title)
                params["query.container-title"] = container_title.replace("_", " ")

            author_last_names = [
                x.split(",")[0]
                for x in record.data.get(Fields.AUTHOR, "").split(" and ")
            ]
            author_string = " ".join(author_last_names)
            author_string = re.sub(r"[\W]+", "", author_string.replace(" ", "_"))
            params["query.author"] = author_string.replace("_", " ")
            # params["rows"] = "15"

        url = self._api_url + "works?" + urllib.parse.urlencode(params)
        return url

    def crossref_query(
        self,
        *,
        record_input: colrev.record.record.Record,
        jour_vol_iss_list: bool = False,
        top_n: int = 1,
    ) -> list:
        """Retrieve records from Crossref based on a query."""
        record = record_input.copy_prep_rec()
        endpoint = self._get_crossref_endpoint(
            record=record, jour_vol_iss_list=jour_vol_iss_list
        )
        retrieved_records = self._retrieve_crossref_records(
            endpoint=endpoint,
            record=record,
            jour_vol_iss_list=jour_vol_iss_list,
            top_n=top_n,
        )

        if jour_vol_iss_list:
            self._drop_similarity_scores(records=retrieved_records)
            return retrieved_records

        return self._prepare_top_n_results(candidates=retrieved_records, top_n=top_n)

    def _get_crossref_endpoint(
        self, *, record: colrev.record.record.Record, jour_vol_iss_list: bool
    ) -> Endpoint:
        url = self._create_query_url(record=record, jour_vol_iss_list=jour_vol_iss_list)
        endpoint = Endpoint(url, email=self.email, cache=self.cache)
        endpoint.request_params["rows"] = "50" if jour_vol_iss_list else "15"
        return endpoint

    def _retrieve_crossref_records(
        self,
        *,
        endpoint: Endpoint,
        record: colrev.record.record.Record,
        jour_vol_iss_list: bool,
        top_n: int,
    ) -> list[colrev.record.record.Record]:
        records: list[colrev.record.record.Record] = []

        counter = 0
        while True:
            item = self._get_next_endpoint_item(endpoint=endpoint)
            if item is None:
                break
            retrieved_record = self._parse_record(item=item)
            if retrieved_record is not None:
                self._append_with_similarity(
                    records=records,
                    record=record,
                    retrieved_record=retrieved_record,
                )

            counter += 1
            if self._should_stop_iteration(
                jour_vol_iss_list=jour_vol_iss_list, counter=counter, top_n=top_n
            ):
                break

        return records

    def _get_next_endpoint_item(self, *, endpoint: Endpoint) -> typing.Optional[dict]:
        try:
            return next(iter(endpoint), None)
        except requests.exceptions.RequestException as exc:
            raise colrev_exceptions.ServiceNotAvailableException(
                f"Crossref ({Colors.ORANGE}check https://status.crossref.org/{Colors.END})"
            ) from exc

    def _parse_record(
        self, *, item: dict
    ) -> typing.Optional[colrev.record.record.Record]:
        try:
            return record_transformer.json_to_record(item=item)
        except colrev_exceptions.RecordNotParsableException:
            return None

    def _append_with_similarity(
        self,
        *,
        records: list[colrev.record.record.Record],
        record: colrev.record.record.Record,
        retrieved_record: colrev.record.record.Record,
    ) -> None:
        similarity = self._get_similarity(
            record=record, retrieved_record_dict=retrieved_record.data
        )
        retrieved_record.data["_similarity_score"] = similarity
        records.append(retrieved_record)

    def _should_stop_iteration(
        self, *, jour_vol_iss_list: bool, counter: int, top_n: int
    ) -> bool:
        if jour_vol_iss_list:
            return counter > 200
        return counter > top_n + 10

    def _prepare_top_n_results(
        self, *, candidates: list[colrev.record.record.Record], top_n: int
    ) -> list[colrev.record.record_prep.PrepRecord]:
        best_by_doi: typing.Dict[str, colrev.record.record.Record] = {}
        for rec in candidates:
            key = self._norm_doi(doi=rec.data["doi"])
            if key not in best_by_doi or rec.data.get(
                "_similarity_score", 0.0
            ) > best_by_doi[key].data.get("_similarity_score", 0.0):
                best_by_doi[key] = rec

        deduped = list(best_by_doi.values())
        deduped.sort(key=lambda r: r.data.get("_similarity_score", 0.0), reverse=True)

        result = []
        for rec in deduped[: max(1, top_n)]:
            rec.data.pop("_similarity_score", None)
            result.append(colrev.record.record_prep.PrepRecord(rec.get_data()))
        return result

    def _drop_similarity_scores(
        self, *, records: list[colrev.record.record.Record]
    ) -> None:
        for rec in records:
            rec.data.pop("_similarity_score", None)

    @staticmethod
    def _norm_doi(*, doi: str) -> str:
        doi = doi.strip().lower()
        for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "doi.org/"):
            if doi.startswith(prefix):
                return doi[len(prefix) :]
        return doi


def query_doi(
    *, doi: str, email: str = "my@email.edu"
) -> colrev.record.record_prep.PrepRecord:
    """Get records from Crossref based on a doi query."""
    try:
        endpoint = Endpoint("https://api.crossref.org/works/" + doi, email=email)

        crossref_query_return = next(iter(endpoint))

        if crossref_query_return is None:
            raise colrev_exceptions.RecordNotFoundInPrepSourceException(
                msg="Record not found in crossref (based on doi)"
            )

        retrieved_record = record_transformer.json_to_record(item=crossref_query_return)
        return retrieved_record

    except (requests.exceptions.RequestException, StopIteration) as exc:
        raise colrev_exceptions.RecordNotFoundInPrepSourceException(
            msg="Record not found in crossref (based on doi)"
        ) from exc
