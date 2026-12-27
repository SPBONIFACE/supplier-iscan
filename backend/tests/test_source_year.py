"""The year carried by a source's web address ("Source dated 2022")."""

from datetime import UTC, datetime

import pytest

from app.runs.source_year import source_year

FETCHED = datetime(2026, 12, 27, tzinfo=UTC)
SITE = "https://bericap.example"


@pytest.mark.parametrize(
    ("path", "year"),
    [
        ("/wp-content/uploads/2022/08/Drinktec-2022_EN.pdf", 2022),
        ("/2020/01/11/a-success-story/", 2020),
        ("/news/2019/20210519-investments", 2021),  # the latest
        ("/news/2021-05-19-investments", 2021),
        ("/News/Press-Releases/2026/20260519-investments", None),  # the year of the fetch
        ("/archive/2031/plan", None),  # not a past year
        ("/products/2000", None),  # not a folder
        ("/products/20001234", None),  # not a date
        ("/brochure-2022.pdf", None),  # words of a file name are not read
        ("/about?year=/2019/", None),
        ("/", None),
    ],
)
def test_the_year_is_read_from_the_path_when_it_is_past(path: str, year: int | None) -> None:
    assert source_year(SITE + path, FETCHED) == year


def test_no_address_or_no_date_gives_no_year() -> None:
    assert source_year(None, FETCHED) is None
    assert source_year(SITE + "/2020/a", None) is None
    assert source_year("https://[bad/2020/a", FETCHED) is None
