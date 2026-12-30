"""Parity checks against AceReStreamer's own scraper tests, using the same fixtures."""

from pathlib import Path
from typing import Any

import pytest

from acerestreamer import scraper
from acerestreamer.name_processor import check_title_allowed

FIXTURES = Path(__file__).parent / "fixtures"

CFG = scraper.load_config(
    {
        "scraper": {
            "html": [
                {
                    "name": "Test Site 1",
                    "url": "http://pytest.internal/site1.html",
                    "html_filter": {"target_class": "column_title", "check_sibling": True},
                },
                {
                    "name": "Test Site 2",
                    "url": "http://pytest.internal/site2.html",
                    "html_filter": {"target_class": "streamtext", "check_sibling": True},
                    "title_filter": {"regex_postprocessing": ["Server \\d+: "]},
                },
                {
                    "name": "Test Site 3",
                    "url": "http://pytest.internal/site3.html",
                    "title_filter": {"exclude_words": ["beelzebub"]},
                },
                {
                    "name": "Test Site 4",
                    "url": "http://pytest.internal/site4.html",
                    "html_filter": {"target_class": "streamtext2", "check_sibling": True},
                    "title_filter": {"regex_postprocessing": "Server \\d+: "},
                },
            ],
            "iptv_m3u8": [
                {"name": "Playlist 1", "url": "http://pytest.internal/playlist1.m3u8"},
                {"name": "Playlist 2", "url": "http://pytest.internal/playlist2.m3u8"},
                {"name": "", "url": "http://pytest.internal/playlist_infohash_1.m3u8"},
            ],
        }
    }
)
SITES = {site["url"].rsplit("/", 1)[1]: site for site in CFG["sites"]}


def _html(name: str) -> list[scraper.FoundAceStream]:
    return scraper.parse_html((FIXTURES / name).read_text(encoding="utf-8"), SITES[name], CFG)


def _m3u(name: str) -> list[scraper.FoundAceStream]:
    return scraper.parse_m3u((FIXTURES / name).read_text(encoding="utf-8"), SITES[name], CFG)


def _common_title_check(streams: list[scraper.FoundAceStream]) -> None:
    assert streams
    for stream in streams:
        assert "000000000000" not in stream.title, stream.title
        assert len(stream.title) != 40, stream.title  # noqa: PLR2004


def test_load_config() -> None:
    assert SITES["site1.html"]["name"] == "test-site-1"
    assert SITES["playlist_infohash_1.m3u8"]["name"] == "http-pytest-internal-playlist-infohash-1-m3u8"
    assert SITES["site4.html"]["title_filter"]["regex_postprocessing"] == ["Server \\d+: "]
    assert scraper.load_config({"html": []})["category_mapping"] == scraper.DEFAULT_CATEGORY_MAPPING
    with pytest.raises(ValueError, match="ftp://x"):
        scraper.load_config({"api": [{"url": "ftp://x"}]})
    with pytest.raises(ValueError, match="regex for http://x"):
        scraper.load_config({"html": [{"url": "http://x", "title_filter": {"regex_postprocessing": "("}}]})


def test_merge_settings() -> None:
    remote = {"scraper": {"api": [{"url": "http://remote"}], "category_mapping": {"a": ["b"]}}}
    settings = {
        "api_sources": [{"url": " http://local ", "include_words": " [UK], ,[US],"}, {}, {"url": None}, {"url": " "}],
        "html_sources": [{"url": "http://x", "target_class": "c", "check_sibling": True, "remove_regex": "a, b"}],
        "iptv_m3u8_sources": None,
    }
    cfg = scraper.load_config(scraper.merge_settings(settings, remote))
    html, remote_api, local_api = cfg["sites"]
    assert html["html_filter"] == {"target_class": "c", "check_sibling": True}
    assert html["title_filter"]["regex_postprocessing"] == ["a, b"]
    assert [remote_api["url"], local_api["url"]] == ["http://remote", "http://local"]
    assert local_api["title_filter"]["include_words"] == ["[UK]", "[US]"]
    assert local_api["title_filter"]["exclude_words"] == []
    assert cfg["category_mapping"] == {"a": ["b"]}
    assert scraper.load_config(scraper.merge_settings({}, {}))["sites"] == []


def test_html_site1() -> None:
    titles = [s.title for s in _html("site1.html")]
    assert "SMPTE SD ECR-1-1978" in titles
    assert "SMPTE RP 219:2002" in titles


def test_html_site2_regex_postprocessing() -> None:
    streams = _html("site2.html")
    _common_title_check(streams)
    assert not any(s.title.startswith("Server ") for s in streams)
    assert any(s.title == "Big Buck Bunny" for s in streams)


def test_html_site3_exclude_and_trim() -> None:
    streams = _html("site3.html")
    _common_title_check(streams)
    assert not any("beelzebub" in s.title for s in streams)
    assert any(s.title == "LONG STREAM NAME IS VERY ABSOLUTELY WAY TOO LONG L" for s in streams)


def test_html_site4() -> None:
    streams = _html("site4.html")
    _common_title_check(streams)
    assert not any(s.title.startswith("Server ") for s in streams)


def test_html_all_unique_titles() -> None:
    titles = {s.title for name in ("site1.html", "site2.html", "site3.html", "site4.html") for s in _html(name)}
    assert len(titles) == 12  # noqa: PLR2004


def test_m3u_playlist1() -> None:
    streams = _m3u("playlist1.m3u8")
    _common_title_check(streams)
    assert len(streams) == 4  # noqa: PLR2004
    assert all("IPTV" in s.title and s.group_title == "General" for s in streams)


def test_m3u_playlist2() -> None:
    streams = _m3u("playlist2.m3u8")
    assert len(streams) == 2  # noqa: PLR2004
    for stream in streams:
        assert "Stream" in stream.tvg_id
        assert stream.group_title == "News"
        assert stream.title.endswith("[US]")  # Country code taken from the source's tvg-id
        assert stream.tvg_logo == f"https://images.example.com/stream{stream.title[7]}.png"


def test_m3u_infohash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    streams = _m3u("playlist_infohash_1.m3u8")
    assert len(streams) == 2  # noqa: PLR2004
    assert all(s.infohash and not s.content_id for s in streams)

    calls: list[str] = []

    def fake_lookup(infohash: str, _ace_address: str) -> str:
        calls.append(infohash)
        return "" if infohash.endswith("2") else "f" * 40

    monkeypatch.setattr(scraper, "get_content_id_from_infohash", fake_lookup)
    cache = tmp_path / "cache.json"
    scraper.resolve_infohashes(streams, "http://ace:6878", cache)
    assert [s.content_id for s in streams] == ["f" * 40, ""]

    # Resolved one comes from the cache, failed one is retried
    streams = _m3u("playlist_infohash_1.m3u8")
    scraper.resolve_infohashes(streams, "http://ace:6878", cache)
    assert calls == ["1" + "0" * 38 + "1", "1" + "0" * 38 + "2", "1" + "0" * 38 + "2"]


def test_api() -> None:
    site = scraper.load_config({"api": [{"name": "api", "url": "http://x/api/"}]})["sites"][0]
    items = [
        {"infohash": "A" * 40, "name": "Football [UK]", "availability": 1, "availability_updated_at": 0},
        {"infohash": "nothex", "name": "Bad", "availability": 1, "availability_updated_at": 0},
        {"name": "Missing infohash"},
    ]
    streams = scraper.parse_api(items, site, CFG)
    assert site["url"] == "http://x/api"
    assert len(streams) == 1
    assert streams[0].infohash == "a" * 40
    assert streams[0].group_title == "Sports"
    assert streams[0].tvg_id == "Football.uk"


def test_check_title_allowed() -> None:
    tf = {
        "always_exclude_words": ["xxx"],
        "always_include_words": ["vip"],
        "exclude_words": ["bad"],
        "include_words": ["good"],
    }
    assert not check_title_allowed("good xxx vip", tf)
    assert check_title_allowed("bad vip", tf)
    assert not check_title_allowed("good bad", tf)
    assert check_title_allowed("Good", tf)
    assert not check_title_allowed("other", tf)
    assert not check_title_allowed("", tf)


def test_unique_alternates_and_m3u() -> None:
    def stream(title: str, content_id: str, logo: str | None = None) -> scraper.FoundAceStream:
        return scraper.FoundAceStream(
            title=title,
            content_id=content_id,
            tvg_id="",
            tvg_logo=logo,
            group_title="Sports",
            sites_found_on=["s"],
            last_scraped_time=scraper.datetime.fromtimestamp(0, tz=scraper.UTC),
        )

    found = [
        stream("Chan", "b" * 40),
        stream("Chan [UK]", "b" * 40, logo="http://logo"),
        stream("Other", "c" * 40),
        stream("Other", "a" * 40),
    ]
    streams = list(scraper.create_unique_stream_list(found).values())
    scraper.mark_alternate_streams(streams)
    assert sorted(s.title for s in streams) == ["Chan [UK]", "Other #1", "Other #2"]
    assert streams[0].sites_found_on == ["s", "s"]
    assert streams[0].tvg_logo == "http://logo"

    m3u = scraper.build_m3u(streams, "http://ace:6878/", transcode_audio=False)
    lines = m3u.splitlines()
    assert lines[0] == "#EXTM3U"
    assert lines[1] == '#EXTINF:-1 tvg-logo="http://logo" tvg-id="" group-title="Sports" x-last-found="0",Chan [UK]'
    assert lines[2] == f"http://ace:6878/ace/getstream?id={'b' * 40}&transcode_ac3=false&pid={0xBBBBBBB}"
    assert lines[3].endswith(",Other #1")
    assert f"id={'a' * 40}" in lines[4]  # #1 is the lowest content id
    assert len({line.rsplit("pid=", 1)[1] for line in lines if "pid=" in line}) == 3  # noqa: PLR2004


def test_plugin_imports_without_django() -> None:
    from acerestreamer import plugin  # noqa: PLC0415

    assert plugin.Plugin().run("nope", {}, {})["status"] == "error"


def test_sync_remote_rows() -> None:
    def urls(settings: dict[str, Any]) -> list[str]:
        return [site["url"] for site in scraper.load_config(scraper.merge_settings(settings, remote))["sites"]]

    title_filter = {"always_exclude_words": ["x"], "exclude_words": ["y"], "include_words": ["[UK]", "[US]"]}
    remote = {"scraper": {"api": [{"url": "http://r1", "title_filter": title_filter}, {"url": "http://r2"}]}}
    own = {"url": "http://own"}

    rows = scraper.sync_remote_rows({"api_sources": [own]}, remote)
    assert rows["html_sources"] == []
    r1, r2, last = rows["api_sources"]
    assert (r1["remote"], r1["url"], r1["enabled"]) == (scraper.REMOTE_MARKER, "🌐 http://r1", True)
    assert (r1["include_words"], r1["exclude_words"]) == ("[UK], [US]", "x, y")
    assert last == own | {"enabled": True}  # New rows are enabled
    assert urls({"api_sources": [own]})[-1] == "http://own"  # Even before that is filled in
    assert scraper.sync_remote_rows(rows, remote) == rows  # Settles, or every scrape would queue another
    assert urls(rows) == ["http://r1", "http://r2", "http://own"]

    # Rows saved before the URL had a prefix
    assert scraper.sync_remote_rows({"api_sources": [r1 | {"url": "http://r1", "enabled": False}, r2]}, remote) == {
        **rows,
        "api_sources": [r1 | {"enabled": False}, r2],
    }

    # The toggle is kept, other edits and deletes are undone
    disabled = r1 | {"enabled": False}
    edited = {"api_sources": [disabled | {"include_words": "edited"}, own | {"enabled": False}]}
    synced = scraper.sync_remote_rows(edited, remote)
    assert synced["api_sources"] == [disabled, r2, own | {"enabled": False}]
    assert urls(synced) == ["http://r2"]

    assert scraper.sync_remote_rows(synced, {})["api_sources"] == [own | {"enabled": False}]  # Remote URL cleared
