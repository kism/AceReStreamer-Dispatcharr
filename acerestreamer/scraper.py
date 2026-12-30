"""AceStream scrapers, ported from acere.services.scraper.

Sync requests + lxml instead of httpx + bs4 + pydantic, since Dispatcharr only ships the former.
"""

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import lxml.html
import requests

from . import name_processor as names

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = 30
ACE_API_TIMEOUT = 10

TITLE_FILTER_KEYS = ("always_exclude_words", "always_include_words", "exclude_words", "include_words")
DEFAULT_CATEGORY_MAPPING: dict[str, list[str]] = {
    "sports": [
        "football",
        "soccer",
        "basketball",
        "nba",
        "sport",
        "tennis",
        "moto",
        "f1",
        "hockey",
        "cricket",
        "rugby",
        "golf",
    ],
    "movies": ["movie", "cinema", "film"],
    "news": ["news"],
    "kids": ["kids", "children"],
    "music": ["music", "concert", "radio"],
}

_TVG_ID_REGEX = re.compile(r'tvg-id="([^"]+)"')
_TVG_LOGO_REGEX = re.compile(r'tvg-logo="([^"]+)"')
_GROUP_TITLE_REGEX = re.compile(r'group-title="([^"]+)"')
_LAST_FOUND_REGEX = re.compile(r'x-last-found="(\d+)"')
_COUNTRY_CODE_REGEX = re.compile(r"\s*\[\w{2}\]\s*$")
_COUNTRY_CODE_ALT_REGEX = [
    re.compile(r"\.(\w{2})\s*$"),  # Matches .uk
    re.compile(r"^(\w{2})[ :]"),  # Matches "UK " or "UK: "
]


@dataclass
class FoundAceStream:
    """A scraped AceStream, needs at least one of content_id or infohash."""

    title: str
    tvg_id: str
    sites_found_on: list[str]
    last_scraped_time: datetime
    content_id: str = ""
    infohash: str | None = None
    tvg_logo: str | None = None
    group_title: str = ""

    def __post_init__(self) -> None:
        if not self.content_id and not self.infohash:
            msg = f"Either content_id or infohash must be provided: {self.title}"
            raise ValueError(msg)
        for ace_id in (self.content_id, self.infohash):
            if ace_id and not names.check_valid_content_id_or_infohash(ace_id):
                msg = f"Invalid AceStream id: {ace_id}"
                raise ValueError(msg)
        if not self.title:
            msg = "Title cannot be empty"
            raise ValueError(msg)


# region Config
SOURCE_TYPES = ("iptv_m3u8", "api", "html")  # Keys in an AceReStreamer config, settings tables are <key>_sources
# Rows from the remote settings have this as "remote", which has no column so Dispatcharr keeps it but does not show it
REMOTE_MARKER = "🌐"
REMOTE_URL_PREFIX = f"{REMOTE_MARKER} "


def sync_remote_rows(settings: dict[str, Any], remote: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Build the settings tables with a row for each remote source, keeping the user's own rows and enabled toggles."""
    remote = remote.get("scraper", remote)
    tables = {}
    for key in SOURCE_TYPES:
        rows = settings.get(f"{key}_sources") or []
        disabled = _disabled_remote_urls(rows)
        tables[f"{key}_sources"] = [
            *(_site_to_row(site, enabled=site["url"] not in disabled) for site in remote.get(key) or []),
            # Dispatcharr leaves the toggle out of new rows and shows it as off, so fill in the default
            *({"enabled": True} | row for row in rows if row.get("remote") != REMOTE_MARKER),
        ]
    return tables


def merge_settings(settings: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
    """Add the user's own sources to an AceReStreamer config (or {}), leaving out any that are disabled.

    Remote sources come from the config rather than their rows, which can't hold every filter.
    """
    remote = remote.get("scraper", remote)
    sources = {}
    for key in SOURCE_TYPES:
        rows = settings.get(f"{key}_sources") or []
        disabled = _disabled_remote_urls(rows)
        sources[key] = [
            *(site for site in remote.get(key) or [] if site["url"] not in disabled),
            *(
                _row_to_site(row)
                for row in rows
                if (row.get("url") or "").strip() and row.get("enabled", True) and row.get("remote") != REMOTE_MARKER
            ),
        ]
    return remote | sources


def _disabled_remote_urls(rows: list[dict[str, Any]]) -> set[str]:
    return {
        (row.get("url") or "").removeprefix(REMOTE_URL_PREFIX)
        for row in rows
        if row.get("remote") == REMOTE_MARKER and not row.get("enabled", True)
    }


def _site_to_row(site: dict[str, Any], *, enabled: bool) -> dict[str, Any]:
    """Convert a site config to a settings table row, for display."""
    title_filter = site.get("title_filter") or {}
    html_filter = site.get("html_filter") or {}
    regexes = title_filter.get("regex_postprocessing") or []
    return {
        "remote": REMOTE_MARKER,
        "enabled": enabled,
        "url": f"{REMOTE_URL_PREFIX}{site['url']}",
        "target_class": html_filter.get("target_class") or "",
        "check_sibling": bool(html_filter.get("check_sibling")),
        "include_words": ", ".join(title_filter.get("include_words") or []),
        "exclude_words": ", ".join(
            [*(title_filter.get("always_exclude_words") or []), *(title_filter.get("exclude_words") or [])]
        ),
        "remove_regex": regexes if isinstance(regexes, str) else "|".join(r for r in regexes if r),
    }


def _row_to_site(row: dict[str, Any]) -> dict[str, Any]:
    """Convert a settings table row, where any column can be missing, to an AceReStreamer site config."""
    return {
        "url": row["url"].strip(),
        "title_filter": {
            "include_words": _split_words(row.get("include_words")),
            "exclude_words": _split_words(row.get("exclude_words")),
            "regex_postprocessing": row.get("remove_regex"),
        },
        "html_filter": {
            "target_class": (row.get("target_class") or "").strip(),
            "check_sibling": row.get("check_sibling"),
        },
    }


def _split_words(value: str | None) -> list[str]:
    return [word.strip() for word in (value or "").split(",") if word.strip()]


def load_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalise an AceReStreamer `scraper` config, or a config export that wraps one under "scraper"."""
    cfg = raw.get("scraper", raw)
    sites = [
        *(_load_site(s, "html") for s in cfg.get("html", [])),
        *(_load_site(s, "iptv") for s in cfg.get("iptv_m3u8", [])),
        *(_load_site(s, "api") for s in cfg.get("api", [])),
    ]
    return {
        "sites": sites,
        "content_id_infohash_name_overrides": cfg.get("content_id_infohash_name_overrides") or {},
        "category_mapping": cfg.get("category_mapping") or DEFAULT_CATEGORY_MAPPING,
    }


def _load_site(site: dict[str, Any], site_type: str) -> dict[str, Any]:
    url: str = site["url"]
    if not url.startswith(("http://", "https://")):
        msg = f"URL must start with http:// or https://: {url}"
        raise ValueError(msg)
    if site_type == "api":
        url = url.removesuffix("/")

    title_filter = site.get("title_filter") or {}
    regexes = title_filter.get("regex_postprocessing") or []
    if isinstance(regexes, str):
        regexes = [regexes]
    for regex in regexes:
        try:
            re.compile(regex)
        except re.error as e:
            msg = f"Invalid title regex for {url}: {e}"
            raise ValueError(msg) from e
    html_filter = site.get("html_filter") or {}

    return {
        "type": site_type,
        "name": names.slugify(site.get("name")) or names.slugify(unquote(url)),
        "url": url,
        "title_filter": {key: list(title_filter.get(key) or []) for key in TITLE_FILTER_KEYS}
        | {"regex_postprocessing": list(dict.fromkeys(r for r in regexes if r))},
        "html_filter": {
            "target_class": html_filter.get("target_class") or "",
            "check_sibling": bool(html_filter.get("check_sibling")),
        },
    }


# region Fetch
def _get(url: str) -> requests.Response | None:
    try:
        response = requests.get(url, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as e:
        logger.error("Failed to fetch %s: %s", url, e)
        return None
    return response


# region HTML
def parse_html(text: str, site: dict[str, Any], cfg: dict[str, Any]) -> list[FoundAceStream]:
    """Find ace links in an HTML page, picking each one's title from nearby tags."""
    if not text.strip():
        return []

    doc = lxml.html.document_fromstring(text)
    target_class: str = site["html_filter"]["target_class"]
    candidates: dict[str, list[str]] = {}  # ace uri -> candidate titles

    for link in doc.iter("a"):
        href = (link.get("href") or "").strip()
        if not names.is_ace_uri(href) or href in candidates:
            continue

        titles: list[str] = []
        element = link
        # Walk up from the link, checking each ancestor (and optionally its previous sibling) for the target class
        while element is not None:
            titles += _check_candidate(target_class, element)
            if site["html_filter"]["check_sibling"]:
                sibling = element.getprevious()
                while sibling is not None and not isinstance(sibling.tag, str):  # Skip comments
                    sibling = sibling.getprevious()
                if sibling is not None:
                    titles += _check_candidate(target_class, sibling)
            element = element.getparent()

        titles = names.candidates_regex_cleanup(titles, site["title_filter"]["regex_postprocessing"])
        candidates[href] = sorted(set(titles))

    return _process_html_candidates(candidates, site, cfg)


def _check_candidate(target_class: str, element: lxml.html.HtmlElement) -> list[str]:
    """Element text if it has the target class; target "" matches elements without a class."""
    classes = (element.get("class") or "").split() or [""]
    if target_class in classes:
        return [names.cleanup_candidate_title(element.text_content())]
    return []


def _process_html_candidates(  # noqa: C901 Kept as ported from AceReStreamer
    candidates: dict[str, list[str]], site: dict[str, Any], cfg: dict[str, Any]
) -> list[FoundAceStream]:
    all_titles = Counter(title for titles in candidates.values() for title in titles)
    max_count = max(all_titles.values(), default=0)
    max_count_common_on_all = max_count == len(candidates)
    has_target_class = site["html_filter"]["target_class"] != ""

    def select_best_title(titles: list[str], content_id: str) -> str:
        """Prefer titles unique to this link, then (with a target class) the least shared ones."""
        lowest_duplicate_count = min((all_titles[t] for t in titles), default=0)
        best_strength = 0
        picked: list[str] = []
        for title in titles:
            count = all_titles[title]
            if count == 1:  # Unique title, most trustworthy
                strength = 3
            elif has_target_class and count == lowest_duplicate_count:
                strength = 2
            elif (count != max_count and not max_count_common_on_all) or len(candidates) == 1:
                strength = 1
            else:
                continue
            if strength > best_strength:
                picked, best_strength = [], strength
            if strength >= best_strength:
                picked.append(names.trim_title(title))
        return " / ".join(picked) or content_id

    found: list[FoundAceStream] = []
    now = datetime.now(tz=UTC)
    for uri, titles in candidates.items():
        content_id = names.extract_content_id_from_url(uri)
        if not content_id:
            logger.warning("No valid content id in %s, skipping", uri)
            continue

        title = names.get_title_override(content_id, cfg) or select_best_title(titles, content_id)
        if not names.check_title_allowed(title, site["title_filter"]):
            continue

        found.append(
            FoundAceStream(
                title=title,
                content_id=content_id,
                tvg_id=names.get_tvg_id_from_title(title),
                group_title=names.populate_group_title("", title, cfg["category_mapping"]),
                sites_found_on=[site["name"]],
                last_scraped_time=now,
            )
        )

    return found


# region IPTV
def parse_m3u(content: str, site: dict[str, Any], cfg: dict[str, Any]) -> list[FoundAceStream]:
    """Parse M3U content and extract AceStream entries."""
    found: list[FoundAceStream] = []

    for section in _split_m3u_sections(content.splitlines()):
        extinf_line = section[0]
        metadata: dict[str, str] = {}
        ace_url = None
        for line in section[1:]:
            if line.startswith("#EXTTV:"):
                metadata["exttv"] = line[7:].strip()
            elif line.startswith("#EXTLOGO:"):
                metadata["extlogo"] = line[9:].strip()
            elif names.is_ace_uri(line):
                ace_url = line
                break

        if ace_url:
            stream = _stream_from_extinf(extinf_line, ace_url, site, cfg, metadata)
            if stream is not None:
                found.append(stream)

    return found


def _split_m3u_sections(lines: list[str]) -> list[list[str]]:
    """Split lines into sections, each starting with #EXTINF."""
    sections: list[list[str]] = []
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line == "#EXTM3U":
            continue
        if line.startswith("#EXTINF:"):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
    return sections


def _stream_from_extinf(
    line: str, ace_url: str, site: dict[str, Any], cfg: dict[str, Any], metadata: dict[str, str]
) -> FoundAceStream | None:
    attributes, sep, title = line.partition(",")
    if not sep:
        logger.warning("Malformed EXTINF line: %s", line)
        return None

    content_id = names.extract_content_id_from_url(ace_url)
    infohash = names.extract_infohash_from_url(ace_url)
    if not content_id and not infohash:
        return None

    title = _add_country_code(line, title.strip(), metadata)
    title = names.get_title_override(content_id or infohash, cfg) or names.cleanup_candidate_title(title)
    if not names.check_title_allowed(title, site["title_filter"]):
        return None

    group_match = _GROUP_TITLE_REGEX.search(line)
    group_title = group_match.group(1).strip() if group_match else ""
    last_found_match = _LAST_FOUND_REGEX.search(line)
    last_found = (
        datetime.fromtimestamp(int(last_found_match.group(1)), tz=UTC) if last_found_match else datetime.now(tz=UTC)
    )

    return FoundAceStream(
        title=title,
        content_id=content_id,
        infohash=infohash,
        tvg_id=names.get_tvg_id_from_title(title),  # Our own tvg-id logic, from the [CC] in the title
        tvg_logo=_extract_logo_url(attributes, metadata),
        group_title=names.populate_group_title(group_title, title, cfg["category_mapping"]),
        sites_found_on=[site["name"]],
        last_scraped_time=last_found,
    )


def _extract_logo_url(attributes: str, metadata: dict[str, str]) -> str | None:
    """Logo URL from #EXTLOGO, falling back to tvg-logo. Passed through as-is, not downloaded."""
    match = _TVG_LOGO_REGEX.search(attributes)
    for candidate in (metadata.get("extlogo"), match.group(1) if match else None):
        if candidate and candidate.startswith(("http://", "https://")):
            return candidate
    return None


def _add_country_code(line: str, title: str, metadata: dict[str, str]) -> str:
    """Append a [CC] country code to the title, from #EXTTV or the source's tvg-id, if it lacks one."""
    if "exttv" in metadata:
        parts = [part.strip() for part in metadata["exttv"].split(";")]
        if len(parts) >= 3 and parts[2]:  # noqa: PLR2004 #EXTTV:group;country;tvg-id
            country = parts[1].upper()
            if country and not title.endswith(f"[{country}]"):
                title = f"{title} [{country}]"
            return title

    match = _TVG_ID_REGEX.search(line)
    if not match or _COUNTRY_CODE_REGEX.match(title):
        return title

    source_tvg_id = match.group(1).strip()
    for regex in _COUNTRY_CODE_ALT_REGEX:
        found = regex.findall(source_tvg_id)
        if found:
            country = found[0].upper()
            if not title.endswith(f"[{country}]"):
                title = f"{title} [{country}]"
            break
    return title


# region API
def parse_api(items: list[dict[str, Any]], site: dict[str, Any], cfg: dict[str, Any]) -> list[FoundAceStream]:
    """Parse an infohash API response: [{infohash, name, availability, availability_updated_at, categories}]."""
    found: list[FoundAceStream] = []
    for item in items:
        try:
            infohash = str(item["infohash"]).lower()
            title = names.get_title_override(infohash, cfg) or names.cleanup_candidate_title(str(item["name"]))
            if not names.check_title_allowed(title, site["title_filter"]):
                continue

            categories = item.get("categories") or []
            # We call it fresh if availability is 100%
            last_scraped_epoch = (
                item["availability_updated_at"] if item["availability"] < 1 else datetime.now(tz=UTC).timestamp()
            )
            found.append(
                FoundAceStream(
                    title=title,
                    infohash=infohash,
                    tvg_id=names.get_tvg_id_from_title(title),
                    group_title=names.populate_group_title(
                        categories[0] if categories else "", title, cfg["category_mapping"]
                    ),
                    sites_found_on=[site["name"]],
                    last_scraped_time=datetime.fromtimestamp(last_scraped_epoch, tz=UTC),
                )
            )
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("Skipping invalid API item from %s: %s (%s)", site["name"], item, e)
    return found


# region Main
def scrape_site(site: dict[str, Any], cfg: dict[str, Any]) -> list[FoundAceStream]:
    """Fetch and parse one source."""
    response = _get(site["url"])
    if response is None:
        return []
    if site["type"] == "html":
        streams = parse_html(response.text, site, cfg)
    elif site["type"] == "iptv":
        streams = parse_m3u(response.content.decode("utf-8", errors="replace"), site, cfg)
    else:
        streams = parse_api(response.json(), site, cfg)
    logger.info("Found %d streams on %s", len(streams), site["name"])
    return streams


def scrape_all(cfg: dict[str, Any], ace_address: str, infohash_cache_path: Path) -> list[FoundAceStream]:
    """Scrape every source, resolve infohashes to content ids, dedupe and mark alternates."""
    found: list[FoundAceStream] = []
    # ponytail: sources are scraped one at a time, use a thread pool if a run takes too long
    for site in cfg["sites"]:
        try:
            found += scrape_site(site, cfg)
        except Exception:
            logger.exception("Error scraping %s", site["name"])

    resolve_infohashes(found, ace_address, infohash_cache_path)
    streams = list(create_unique_stream_list(found).values())
    mark_alternate_streams(streams)
    return streams


def resolve_infohashes(streams: list[FoundAceStream], ace_address: str, cache_path: Path) -> None:
    """Fill in content_id for infohash-only streams, via a JSON cache then the AceStream engine API."""
    cache: dict[str, str] = json.loads(cache_path.read_text()) if cache_path.is_file() else {}
    for stream in streams:
        if stream.content_id or not stream.infohash:
            continue
        if stream.infohash not in cache:
            content_id = get_content_id_from_infohash(stream.infohash, ace_address)
            if not content_id:
                continue  # Not cached, so the next scrape retries it
            cache[stream.infohash] = content_id
        stream.content_id = cache[stream.infohash]
    cache_path.write_text(json.dumps(cache, indent=1))


def get_content_id_from_infohash(infohash: str, ace_address: str) -> str:
    """Ask the AceStream engine for the content id of an infohash, "" on failure."""
    url = f"{ace_address.rstrip('/')}/server/api?api_version=3&method=get_content_id&infohash={infohash}"
    try:
        response = requests.get(url, timeout=ACE_API_TIMEOUT)
        response.raise_for_status()
        content_id = str(response.json().get("result", {}).get("content_id") or "")
    except (requests.RequestException, ValueError, AttributeError) as e:
        logger.error("Failed to get content id for infohash %s: %s", infohash, e)
        return ""
    return content_id if names.check_valid_content_id_or_infohash(content_id) else ""


def create_unique_stream_list(streams: list[FoundAceStream]) -> dict[str, FoundAceStream]:
    """Merge streams by content_id, dropping any without one."""
    found: dict[str, FoundAceStream] = {}
    for stream in streams:
        if not stream.content_id:
            continue
        existing = found.setdefault(stream.content_id, stream)
        if existing is stream:
            continue

        existing.sites_found_on.extend(stream.sites_found_on)
        existing.tvg_logo = existing.tvg_logo or stream.tvg_logo
        existing.infohash = existing.infohash or stream.infohash
        # Prefer titles with brackets for country code
        if existing.title != stream.title and not any(char in existing.title for char in "[]"):
            existing.title = stream.title
    return found


def mark_alternate_streams(streams: list[FoundAceStream]) -> None:
    """Suffix streams sharing a title with ' #1', ' #2', ... (ordered by content_id, so stable between scrapes)."""
    by_title: dict[str, list[FoundAceStream]] = {}
    for stream in streams:
        by_title.setdefault(stream.title, []).append(stream)
    for same_title in by_title.values():
        if len(same_title) > 1:
            for n, stream in enumerate(sorted(same_title, key=lambda s: s.content_id), start=1):
                stream.title += f" #{n}"


# region M3U output
def ace_pid(content_id: str) -> int:
    """Stable per-stream engine player id; the engine stops a playback when its pid is reused for another stream."""
    # ponytail: 28-bit hash of the id, collisions are possible but vanishingly rare at playlist sizes
    return int(content_id[:7], 16)


def build_m3u(streams: list[FoundAceStream], ace_address: str, *, transcode_audio: bool) -> str:
    """Build the M3U Dispatcharr imports, with URLs pointing straight at the AceStream engine."""
    ace = ace_address.rstrip("/")

    def attr(value: str) -> str:
        return value.replace('"', "'")

    lines = ["#EXTM3U"]
    for stream in sorted(streams, key=lambda s: (s.title, s.content_id)):
        attrs = [
            f'tvg-logo="{attr(stream.tvg_logo)}"' if stream.tvg_logo else "",
            f'tvg-id="{attr(stream.tvg_id)}"',
            f'group-title="{attr(stream.group_title)}"',
            f'x-last-found="{int(stream.last_scraped_time.timestamp())}"',
        ]
        lines.append(f"#EXTINF:-1 {' '.join(a for a in attrs if a)},{stream.title}")
        lines.append(
            f"{ace}/ace/getstream?id={stream.content_id}"
            f"&transcode_ac3={str(transcode_audio).lower()}&pid={ace_pid(stream.content_id)}"
        )
    return "\n".join(lines) + "\n"
