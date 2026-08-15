"""Scrape the paginated catalogue at Books to Scrape.

The module keeps network access, HTML parsing, validation, and output writing in
separate functions so the important behaviour can be tested without live HTTP.
"""

from __future__ import annotations

import argparse
import logging
import math
import re
import time
from numbers import Integral, Real
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import urldefrag, urljoin, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://books.toscrape.com/"
DEFAULT_RAW_DIR = Path("data/raw")
DEFAULT_OUTPUT_DIR = Path("data/processed")
DEFAULT_LOG_FILE = Path("logs/scraper.log")
DEFAULT_TIMEOUT = 20.0
DEFAULT_DELAY = 0.2
USER_AGENT = (
    "Codveda-Data-Collection-Project/1.0 "
    "(educational scraper; +https://books.toscrape.com/)"
)

OUTPUT_COLUMNS = [
    "title",
    "price_gbp",
    "rating",
    "availability",
    "in_stock",
    "product_url",
    "image_url",
    "source_page",
]
RATING_VALUES = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}
PRICE_PATTERN = re.compile(r"\d+(?:\.\d+)?")
LOGGER = logging.getLogger(__name__)


class ScraperError(RuntimeError):
    """Base exception for an incomplete or invalid scrape."""


class PageFetchError(ScraperError):
    """Raised when a catalogue page cannot be downloaded safely."""


class PaginationError(ScraperError):
    """Raised when pagination loops or returns an unusable page."""


def build_session() -> requests.Session:
    """Create a session with a descriptive user agent and bounded retries."""
    retry_policy = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry_policy)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html"})
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def fetch_page(
    session: requests.Session,
    url: str,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    """Download one HTML page and convert request failures to a clear error."""
    try:
        response = session.get(url, timeout=timeout)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise PageFetchError(f"Could not fetch {url}: {exc}") from exc

    content_type = response.headers.get("Content-Type", "").lower()
    if content_type and "html" not in content_type:
        raise PageFetchError(
            f"Expected an HTML response from {url}, received {content_type!r}."
        )

    apparent_encoding = getattr(response, "apparent_encoding", None)
    if apparent_encoding:
        response.encoding = apparent_encoding
    return response.text


def _required_element(card: Tag, selector: str, description: str) -> Tag:
    element = card.select_one(selector)
    if element is None:
        raise ValueError(f"missing {description}")
    return element


def _parse_price(price_text: str) -> float:
    match = PRICE_PATTERN.search(price_text.replace(",", ""))
    if match is None:
        raise ValueError(f"invalid price {price_text!r}")
    price = float(match.group())
    if not math.isfinite(price) or price <= 0:
        raise ValueError(f"price must be positive, received {price!r}")
    return round(price, 2)


def _parse_rating(rating_element: Tag) -> int:
    for css_class in rating_element.get("class", []):
        if css_class in RATING_VALUES:
            return RATING_VALUES[css_class]
    raise ValueError("missing or unknown star rating")


def _parse_book_card(card: Tag, page_url: str, source_page: int) -> dict[str, Any]:
    link = _required_element(card, "h3 a", "title link")
    title = str(link.get("title", "")).strip()
    href = str(link.get("href", "")).strip()
    if not title or not href:
        raise ValueError("blank title or product link")

    price_element = _required_element(card, ".price_color", "price")
    rating_element = _required_element(card, "p.star-rating", "rating")
    availability_element = _required_element(
        card, ".availability", "availability"
    )
    image = _required_element(card, ".image_container img", "cover image")
    image_src = str(image.get("src", "")).strip()
    if not image_src:
        raise ValueError("blank cover image link")

    availability = " ".join(availability_element.stripped_strings)
    if not availability:
        raise ValueError("blank availability")

    return {
        "title": title,
        "price_gbp": _parse_price(price_element.get_text(" ", strip=True)),
        "rating": _parse_rating(rating_element),
        "availability": availability,
        "in_stock": availability.casefold().startswith("in stock"),
        "product_url": urljoin(page_url, href),
        "image_url": urljoin(page_url, image_src),
        "source_page": source_page,
    }


def parse_catalogue_page(
    html: str,
    page_url: str,
    source_page: int,
) -> tuple[list[dict[str, Any]], str | None]:
    """Parse all valid cards and the next-page URL from one catalogue page."""
    soup = BeautifulSoup(html, "html.parser")
    records: list[dict[str, Any]] = []

    for position, card in enumerate(soup.select("article.product_pod"), start=1):
        try:
            records.append(_parse_book_card(card, page_url, source_page))
        except ValueError as exc:
            LOGGER.warning(
                "Skipping malformed book card %d on page %d: %s",
                position,
                source_page,
                exc,
            )

    next_link = soup.select_one("li.next a[href]")
    next_url = None
    if next_link is not None:
        next_href = str(next_link.get("href", "")).strip()
        if next_href:
            next_url = urljoin(page_url, next_href)

    return records, next_url


def _is_web_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def validation_errors(record: dict[str, Any]) -> list[str]:
    """Return human-readable validation failures for a parsed record."""
    errors: list[str] = []
    title = record.get("title")
    price = record.get("price_gbp")
    rating = record.get("rating")
    availability = record.get("availability")
    in_stock = record.get("in_stock")
    source_page = record.get("source_page")

    if not isinstance(title, str) or not title.strip():
        errors.append("title is blank")
    if (
        isinstance(price, bool)
        or not isinstance(price, Real)
        or not math.isfinite(float(price))
        or float(price) <= 0
    ):
        errors.append("price_gbp is not a positive number")
    if isinstance(rating, bool) or not isinstance(rating, Integral) or not 1 <= rating <= 5:
        errors.append("rating is outside 1-5")
    if not isinstance(availability, str) or not availability.strip():
        errors.append("availability is blank")
    if not isinstance(in_stock, bool):
        errors.append("in_stock is not boolean")
    if not _is_web_url(record.get("product_url")):
        errors.append("product_url is invalid")
    if not _is_web_url(record.get("image_url")):
        errors.append("image_url is invalid")
    if (
        isinstance(source_page, bool)
        or not isinstance(source_page, Integral)
        or source_page < 1
    ):
        errors.append("source_page is invalid")
    return errors


def prepare_dataframe(records: Iterable[dict[str, Any]]) -> pd.DataFrame:
    """Validate records, remove duplicate product URLs, and return a DataFrame."""
    valid_records: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for index, record in enumerate(records, start=1):
        errors = validation_errors(record)
        if errors:
            LOGGER.warning(
                "Dropping invalid record %d: %s", index, "; ".join(errors)
            )
            continue

        normalized_url = urldefrag(record["product_url"])[0].rstrip("/")
        if normalized_url in seen_urls:
            LOGGER.warning("Dropping duplicate product URL: %s", normalized_url)
            continue
        seen_urls.add(normalized_url)
        valid_records.append({column: record[column] for column in OUTPUT_COLUMNS})

    dataframe = pd.DataFrame(valid_records, columns=OUTPUT_COLUMNS)
    if dataframe.empty:
        return dataframe

    dataframe = dataframe.astype(
        {
            "title": "string",
            "price_gbp": "float64",
            "rating": "int64",
            "availability": "string",
            "in_stock": "bool",
            "product_url": "string",
            "image_url": "string",
            "source_page": "int64",
        }
    )
    return dataframe.reset_index(drop=True)


def save_outputs(dataframe: pd.DataFrame, output_dir: Path) -> tuple[Path, Path]:
    """Save a validated DataFrame as UTF-8 CSV and record-oriented JSON."""
    if list(dataframe.columns) != OUTPUT_COLUMNS:
        raise ValueError(f"Unexpected output schema: {list(dataframe.columns)!r}")
    if dataframe.empty:
        raise ValueError("Refusing to write an empty dataset.")
    normalized_urls = dataframe["product_url"].map(
        lambda value: urldefrag(str(value))[0].rstrip("/")
    )
    if normalized_urls.duplicated().any():
        raise ValueError("Refusing to write duplicate product URLs.")

    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "books.csv"
    json_path = output_dir / "books.json"
    csv_temp = output_dir / ".books.csv.tmp"
    json_temp = output_dir / ".books.json.tmp"

    dataframe.to_csv(csv_temp, index=False, encoding="utf-8")
    dataframe.to_json(
        json_temp,
        orient="records",
        indent=2,
        force_ascii=False,
    )
    csv_temp.replace(csv_path)
    json_temp.replace(json_path)
    return csv_path, json_path


def scrape_catalogue(
    *,
    start_url: str = BASE_URL,
    raw_dir: Path = DEFAULT_RAW_DIR,
    max_pages: int | None = None,
    delay: float = DEFAULT_DELAY,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Follow next links, preserve raw pages, and return a clean dataset."""
    if max_pages is not None and max_pages < 1:
        raise ValueError("max_pages must be at least 1")
    if not math.isfinite(delay) or delay < 0:
        raise ValueError("delay must be a finite, non-negative number")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite, positive number")
    if not _is_web_url(start_url):
        raise ValueError("start_url must be an HTTP or HTTPS URL")

    raw_dir.mkdir(parents=True, exist_ok=True)
    active_session = session or build_session()
    owns_session = session is None
    current_url: str | None = start_url
    visited_urls: set[str] = set()
    all_records: list[dict[str, Any]] = []
    page_number = 0

    try:
        while current_url is not None:
            normalized_page_url = urldefrag(current_url)[0]
            if normalized_page_url in visited_urls:
                raise PaginationError(
                    f"Pagination loop detected at {normalized_page_url}."
                )
            visited_urls.add(normalized_page_url)
            page_number += 1

            LOGGER.info("Fetching catalogue page %d: %s", page_number, current_url)
            html = fetch_page(active_session, current_url, timeout=timeout)
            raw_path = raw_dir / f"catalogue_page_{page_number:03d}.html"
            raw_path.write_text(html, encoding="utf-8")

            page_records, next_url = parse_catalogue_page(
                html, current_url, page_number
            )
            if not page_records:
                raise PaginationError(
                    f"No valid book records were found on page {page_number}."
                )
            all_records.extend(page_records)
            LOGGER.info(
                "Parsed %d books from page %d (%d collected so far).",
                len(page_records),
                page_number,
                len(all_records),
            )

            if max_pages is not None and page_number >= max_pages:
                LOGGER.info("Reached the configured page limit (%d).", max_pages)
                break
            current_url = next_url
            if current_url is not None and delay:
                time.sleep(delay)
    finally:
        if owns_session:
            active_session.close()

    dataframe = prepare_dataframe(all_records)
    if dataframe.empty:
        raise ScraperError("The scrape completed without any valid records.")
    LOGGER.info(
        "Validated %d unique books across %d page(s).",
        len(dataframe),
        page_number,
    )
    return dataframe


def configure_logging(level: str, log_file: Path) -> None:
    """Log progress to both the terminal and a local file."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logging.basicConfig(
        level=getattr(logging, level.upper()),
        handlers=[stream_handler, file_handler],
        force=True,
    )


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _positive_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be finite and greater than 0")
    return parsed


def _non_negative_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be finite and non-negative")
    return parsed


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape the paginated Books to Scrape catalogue."
    )
    parser.add_argument("--start-url", default=BASE_URL)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--log-file", type=Path, default=DEFAULT_LOG_FILE)
    parser.add_argument(
        "--max-pages",
        type=_positive_int,
        default=None,
        help="Optional page limit for a quick demonstration run.",
    )
    parser.add_argument("--delay", type=_non_negative_float, default=DEFAULT_DELAY)
    parser.add_argument("--timeout", type=_positive_float, default=DEFAULT_TIMEOUT)
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    configure_logging(args.log_level, args.log_file)

    try:
        dataframe = scrape_catalogue(
            start_url=args.start_url,
            raw_dir=args.raw_dir,
            max_pages=args.max_pages,
            delay=args.delay,
            timeout=args.timeout,
        )
        csv_path, json_path = save_outputs(dataframe, args.output_dir)
    except (ScraperError, OSError, ValueError) as exc:
        LOGGER.error("Scrape failed: %s", exc)
        return 1

    LOGGER.info("Saved CSV output to %s", csv_path)
    LOGGER.info("Saved JSON output to %s", json_path)
    print(
        f"Success: collected {len(dataframe)} unique books "
        f"from {dataframe['source_page'].nunique()} page(s)."
    )
    print(f"CSV:  {csv_path}")
    print(f"JSON: {json_path}")
    return 0
