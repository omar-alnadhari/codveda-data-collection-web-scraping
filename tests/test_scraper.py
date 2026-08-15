from __future__ import annotations

import json
import logging
from pathlib import Path

import pandas as pd
import pytest
import requests

from src.scraper import (
    OUTPUT_COLUMNS,
    USER_AGENT,
    PageFetchError,
    PaginationError,
    build_argument_parser,
    build_session,
    fetch_page,
    parse_catalogue_page,
    prepare_dataframe,
    save_outputs,
    scrape_catalogue,
    validation_errors,
)

FIXTURES = Path(__file__).parent / "fixtures"
START_URL = "https://books.toscrape.com/"
PAGE_2_URL = "https://books.toscrape.com/catalogue/page-2.html"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code
        self.headers = {"Content-Type": "text/html; charset=utf-8"}
        self.apparent_encoding = "utf-8"
        self.encoding = "utf-8"

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, pages: dict[str, str | Exception]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, float]] = []
        self.closed = False

    def get(self, url: str, timeout: float) -> FakeResponse:
        self.calls.append((url, timeout))
        result = self.pages[url]
        if isinstance(result, Exception):
            raise result
        return FakeResponse(result)

    def close(self) -> None:
        self.closed = True


def test_parse_catalogue_page_extracts_structured_fields_and_next_url() -> None:
    records, next_url = parse_catalogue_page(
        fixture_text("catalogue_page_1.html"), START_URL, source_page=1
    )

    assert len(records) == 2
    assert next_url == PAGE_2_URL
    assert records[0] == {
        "title": "Alpha & Beyond",
        "price_gbp": 51.77,
        "rating": 3,
        "availability": "In stock",
        "in_stock": True,
        "product_url": "https://books.toscrape.com/catalogue/alpha_1/index.html",
        "image_url": "https://books.toscrape.com/media/cache/alpha.jpg",
        "source_page": 1,
    }
    assert records[1]["title"] == "Café Beta"
    assert records[1]["rating"] == 5


def test_last_page_has_no_next_url_and_resolves_relative_urls() -> None:
    records, next_url = parse_catalogue_page(
        fixture_text("catalogue_page_2.html"), PAGE_2_URL, source_page=2
    )

    assert next_url is None
    assert records[0]["product_url"] == (
        "https://books.toscrape.com/catalogue/alpha_1/index.html"
    )
    assert records[1]["image_url"] == (
        "https://books.toscrape.com/media/cache/gamma.jpg"
    )
    assert records[1]["in_stock"] is False


def test_malformed_cards_are_skipped_without_losing_valid_cards(caplog) -> None:
    caplog.set_level(logging.WARNING)

    records, _ = parse_catalogue_page(
        fixture_text("malformed_cards.html"), START_URL, source_page=1
    )

    assert [record["title"] for record in records] == ["Valid Book"]
    assert "Skipping malformed book card 2" in caplog.text
    assert "Skipping malformed book card 3" in caplog.text


def test_validation_reports_bad_values() -> None:
    bad_record = {
        "title": " ",
        "price_gbp": 0,
        "rating": 7,
        "availability": "",
        "in_stock": "yes",
        "product_url": "not-a-url",
        "image_url": "",
        "source_page": 0,
    }

    assert len(validation_errors(bad_record)) == 8


def test_prepare_dataframe_removes_duplicates_and_invalid_records(caplog) -> None:
    records, _ = parse_catalogue_page(
        fixture_text("catalogue_page_1.html"), START_URL, source_page=1
    )
    duplicate = records[0] | {
        "product_url": records[0]["product_url"] + "#details"
    }
    invalid = records[1] | {"rating": 0}
    caplog.set_level(logging.WARNING)

    dataframe = prepare_dataframe([*records, duplicate, invalid])

    assert list(dataframe.columns) == OUTPUT_COLUMNS
    assert len(dataframe) == 2
    assert dataframe["product_url"].is_unique
    assert dataframe["rating"].dtype == "int64"
    assert dataframe["in_stock"].dtype == "bool"
    assert "Dropping duplicate product URL" in caplog.text
    assert "Dropping invalid record" in caplog.text


def test_scrape_follows_pagination_and_preserves_raw_html(tmp_path: Path) -> None:
    session = FakeSession(
        {
            START_URL: fixture_text("catalogue_page_1.html"),
            PAGE_2_URL: fixture_text("catalogue_page_2.html"),
        }
    )

    dataframe = scrape_catalogue(
        start_url=START_URL,
        raw_dir=tmp_path / "raw",
        delay=0,
        timeout=7,
        session=session,
    )

    assert len(dataframe) == 3
    assert dataframe["source_page"].tolist() == [1, 1, 2]
    assert session.calls == [(START_URL, 7), (PAGE_2_URL, 7)]
    assert not session.closed
    assert (tmp_path / "raw/catalogue_page_001.html").exists()
    assert (tmp_path / "raw/catalogue_page_002.html").exists()


def test_max_pages_stops_after_requested_page(tmp_path: Path) -> None:
    session = FakeSession({START_URL: fixture_text("catalogue_page_1.html")})

    dataframe = scrape_catalogue(
        start_url=START_URL,
        raw_dir=tmp_path,
        max_pages=1,
        delay=0,
        session=session,
    )

    assert len(dataframe) == 2
    assert session.calls == [(START_URL, 20.0)]


def test_repeated_next_url_raises_pagination_error(tmp_path: Path) -> None:
    looping_page_2 = fixture_text("catalogue_page_2.html").replace(
        "</body>", '<ul><li class="next"><a href="../">next</a></li></ul></body>'
    )
    session = FakeSession(
        {
            START_URL: fixture_text("catalogue_page_1.html"),
            PAGE_2_URL: looping_page_2,
        }
    )

    with pytest.raises(PaginationError, match="loop detected"):
        scrape_catalogue(
            start_url=START_URL,
            raw_dir=tmp_path,
            delay=0,
            session=session,
        )


def test_fetch_page_wraps_request_failures() -> None:
    session = FakeSession({START_URL: requests.Timeout("too slow")})

    with pytest.raises(PageFetchError, match="Could not fetch"):
        fetch_page(session, START_URL, timeout=1)


def test_build_session_sets_user_agent_and_retry_adapter() -> None:
    session = build_session()
    try:
        assert session.headers["User-Agent"] == USER_AGENT
        assert session.get_adapter("https://").max_retries.total == 3
    finally:
        session.close()


def test_save_outputs_round_trips_csv_and_json(tmp_path: Path) -> None:
    records, _ = parse_catalogue_page(
        fixture_text("catalogue_page_1.html"), START_URL, source_page=1
    )
    dataframe = prepare_dataframe(records)

    csv_path, json_path = save_outputs(dataframe, tmp_path / "processed")

    csv_data = pd.read_csv(csv_path)
    json_data = json.loads(json_path.read_text(encoding="utf-8"))
    assert list(csv_data.columns) == OUTPUT_COLUMNS
    assert len(csv_data) == len(json_data) == 2
    assert csv_data.loc[1, "title"] == "Café Beta"
    assert json_data[0]["price_gbp"] == 51.77
    assert not list((tmp_path / "processed").glob("*.tmp"))


def test_save_outputs_rejects_canonical_duplicate_urls(tmp_path: Path) -> None:
    records, _ = parse_catalogue_page(
        fixture_text("catalogue_page_1.html"), START_URL, source_page=1
    )
    dataframe = prepare_dataframe(records)
    fragment_duplicate = dataframe.iloc[[0]].copy()
    fragment_duplicate.loc[:, "product_url"] = (
        fragment_duplicate.iloc[0]["product_url"] + "#details"
    )
    dataframe = pd.concat([dataframe, fragment_duplicate], ignore_index=True)

    with pytest.raises(ValueError, match="duplicate product URLs"):
        save_outputs(dataframe, tmp_path)


@pytest.mark.parametrize(
    "arguments",
    [
        ["--delay", "nan"],
        ["--delay", "inf"],
        ["--timeout", "-inf"],
    ],
)
def test_cli_rejects_non_finite_numbers(arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        build_argument_parser().parse_args(arguments)
