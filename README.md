# Codveda Data Collection and Web Scraping

A focused Python project for **Codveda Technologies Data Science Internship — Level 1, Task 1**. It collects the complete paginated catalogue from Books to Scrape, validates and de-duplicates the records with pandas, and exports analysis-ready CSV and JSON datasets.

> This repository intentionally covers only Data Collection and Web Scraping. It does not implement Codveda Level 1 Task 2 or Task 3.

## Project overview

The scraper starts at the catalogue home page, extracts structured information from every book card, follows each HTML `next` link until the final page, and keeps the downloaded HTML separate from the processed dataset. Network access, parsing, validation, pagination, and exporting are separated into small functions so they can be tested independently.

## Codveda task objectives

This project demonstrates:

- inspection of a real multi-page HTML catalogue;
- HTTP collection with `requests`;
- HTML parsing with `BeautifulSoup`;
- pagination by following the site's next-page links;
- request timeouts, bounded retries, a descriptive user agent, and logging;
- duplicate removal and record validation;
- dataset organization with `pandas`; and
- CSV and JSON output.

## Website and data source

The source is [Books to Scrape](https://books.toscrape.com/), a public sandbox made specifically for practicing web scraping. The site says "We love being scraped!" and labels itself as a demo web-scraping website, which makes it a safer educational choice than a commercial site with anti-bot controls or unclear access expectations.

The catalogue contains 1,000 fictional books, displayed 20 at a time across 50 pages. Its content is server-rendered HTML, so `requests` and BeautifulSoup are appropriate; JavaScript/browser automation is not relevant for this target.

The scraper uses catalogue cards rather than making an additional request to every product-detail page. This provides a useful eight-column dataset with only 50 HTTP requests.

## Data fields collected

| Field | Type | Description |
| --- | --- | --- |
| `title` | string | Full title from the link's `title` attribute |
| `price_gbp` | float | Listed price in British pounds |
| `rating` | integer | Star rating converted from `One`–`Five` to 1–5 |
| `availability` | string | Normalized availability text |
| `in_stock` | boolean | Machine-friendly stock flag |
| `product_url` | string | Absolute product-detail URL and duplicate key |
| `image_url` | string | Absolute cover-image URL |
| `source_page` | integer | Catalogue page on which the record appeared |

## Project structure

```text
codveda-data-collection-web-scraping/
├── data/
│   ├── raw/                  # Downloaded catalogue HTML (generated, Git-ignored)
│   └── processed/
│       ├── books.csv         # Final tabular dataset
│       └── books.json        # Final record-oriented JSON dataset
├── logs/                     # Runtime log (generated, Git-ignored)
├── src/
│   ├── __init__.py
│   └── scraper.py            # HTTP, parsing, validation, pagination, and output logic
├── tests/
│   ├── fixtures/             # Small deterministic HTML samples
│   └── test_scraper.py
├── .gitignore
├── main.py                   # Simple command-line entry point
├── pytest.ini
├── README.md
└── requirements.txt
```

## Installation

Python 3.10 or newer is recommended.

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### macOS or Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Run the scraper

From the project root, run:

```bash
python main.py
```

That command scrapes all available catalogue pages, writes raw HTML pages to `data/raw/`, writes the cleaned datasets to `data/processed/`, and records progress in `logs/scraper.log`.

For a quick demonstration run limited to three pages:

```bash
python main.py --max-pages 3
```

Useful optional arguments include:

```text
--max-pages N       Stop after N pages
--delay SECONDS     Delay between page requests (default: 0.2)
--timeout SECONDS   Per-request timeout (default: 20)
--raw-dir PATH      Raw HTML destination
--output-dir PATH   CSV/JSON destination
--log-level LEVEL   DEBUG, INFO, WARNING, or ERROR
```

## Pagination approach

The scraper does not assume that the catalogue will always have exactly 50 pages. After parsing a page, it selects `li.next a[href]`, resolves its relative URL with `urljoin`, and follows it. Collection stops when no next link exists or when `--max-pages` is reached.

Every visited URL is tracked. If a page points back to one already visited, the scraper raises a pagination error instead of entering an infinite loop.

## Validation and duplicate handling

Each record must have:

- a non-empty title and availability value;
- a positive numeric price;
- an integer rating from 1 to 5;
- a boolean stock flag;
- valid HTTP(S) product and image URLs; and
- a positive source-page number.

Malformed cards are logged and skipped without losing other valid cards on the page. After parsing, pandas receives only valid records. Duplicate fragment-free product URLs are removed while preserving catalogue order, and the exporter refuses empty or duplicate output.

## Request and error handling

The HTTP session includes a descriptive user agent and retries transient connection/read failures and HTTP 429/5xx responses up to three times with backoff. Every request has a configurable timeout. Non-success responses, unexpected non-HTML content, pages with no valid book cards, pagination loops, and file-writing failures produce a clear log message and a non-zero command exit code.

A short delay is used between catalogue requests. Successfully downloaded source pages are retained under `data/raw/` for traceability, but are ignored by Git to keep the repository lightweight.

## Output files

- `data/processed/books.csv` — UTF-8 CSV with a header row and one book per row.
- `data/processed/books.json` — UTF-8, indented JSON array with one object per book.
- `data/raw/catalogue_page_001.html` through `catalogue_page_050.html` — raw response snapshots.
- `logs/scraper.log` — timestamped execution log.

## Tests

Run the deterministic test suite with:

```bash
python -m pytest
```

The tests use compact local HTML fixtures and mocked HTTP sessions rather than relying on live network access. They cover field extraction, full-title handling, URL resolution, last-page detection, malformed cards, validation, de-duplication, page limits, pagination loops, request failures, retry configuration, raw HTML preservation, and CSV/JSON round trips.

## Verified result

A full run on 15 August 2026 collected **1,000 unique books from 50 catalogue pages** and produced both output formats with the eight expected columns. The automated test suite also passed in full.

## Limitations

- The source intentionally uses fictional catalogue data. Its prices and ratings are randomly assigned and should not be treated as real market information.
- The target demonstrates static HTML pagination, not JavaScript-rendered dynamic content. Browser automation would add unnecessary complexity here.
- Availability currently has little variation, although the parser supports both in-stock and other text values.
- As with any HTML scraper, significant changes to the site's CSS selectors may require parser updates.
- Product-detail-only fields such as UPC, category, description, tax, and review count are outside this focused catalogue scrape; collecting them would require roughly 1,000 extra requests.
