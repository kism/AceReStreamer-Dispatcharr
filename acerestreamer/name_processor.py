"""Title/ID helpers, ported from acere.services.scraper.name_processor (no pydantic, config passed in)."""

import logging
import re
import string
from typing import Any

logger = logging.getLogger(__name__)

STREAM_TITLE_MAX_LENGTH = 50
ACE_ID_LENGTH = 40
ACE_URL_PREFIXES_CONTENT_ID = [
    "acestream://",
    "http://127.0.0.1:6878/ace/getstream?id=",
    "http://127.0.0.1:6878/ace/getstream?content_id=",
    "http://127.0.0.1:6878/ace/manifest.m3u8?id=",
    "http://127.0.0.1:6878/ace/manifest.m3u8?content_id=",
    "plugin://script.module.horus?action=play&id=",  # Horus Kodi plugin
]
ACE_URL_PREFIXES_INFOHASH = [
    "http://127.0.0.1:6878/ace/getstream?infohash=",
    "http://acestream:6878/ace/getstream?infohash=",
    "http://127.0.0.1:6878/ace/manifest.m3u8?infohash=",
    "http://acestream:6878/ace/manifest.m3u8?infohash=",
]

_HEX_DIGITS = frozenset(string.hexdigits)
_ACE_ID_PATTERN = re.compile(r"\b[0-9a-fA-F]{40}\b")
_COUNTRY_CODE_PATTERN = re.compile(r"\[([A-Z]{2})\]")
_NON_ALPHANUMERIC_PATTERN = re.compile(r"[^a-zA-Z0-9-]")
_DOUBLE_SPACE_PATTERN = re.compile(r"\s{2,}")


def slugify(slug_input: str | None) -> str:
    """Convert a string to a slug."""
    if not slug_input:
        return ""
    slug_input = slug_input.replace("+", "plus")
    slug_input = _NON_ALPHANUMERIC_PATTERN.sub(" ", slug_input)
    slug_input = _DOUBLE_SPACE_PATTERN.sub(" ", slug_input)
    return slug_input.strip().replace(" ", "-").lower()


def check_valid_content_id_or_infohash(content_id: str) -> bool:
    """Check if the AceStream content_id or infohash is valid."""
    return len(content_id) == ACE_ID_LENGTH and _HEX_DIGITS.issuperset(content_id)


def cleanup_candidate_title(title: str) -> str:
    """Cleanup the candidate title."""
    title = title.strip()
    for prefix in ACE_URL_PREFIXES_CONTENT_ID:
        title = title.removeprefix(prefix)
    title = title.split("\n")[0]  # Remove any newlines
    title = _ACE_ID_PATTERN.sub("", title)  # Remove any ace 40 digit hex ids from the title
    return title.strip()


def candidates_regex_cleanup(candidate_titles: list[str], regex_list: list[str]) -> list[str]:
    """Cleanup the titles using regexes, dropping any left empty or non-alphanumeric."""
    if not regex_list:
        return candidate_titles

    new_candidate_titles = []
    for title in candidate_titles:
        wip_title = title
        for regex_str in regex_list:
            wip_title = re.sub(regex_str, "", wip_title).strip()
        if any(c.isalnum() for c in wip_title):
            new_candidate_titles.append(wip_title)
    return new_candidate_titles


def _extract_from_url(url: str, prefix_list: list[str]) -> str:
    for prefix in prefix_list:
        if url.startswith(prefix):
            result = url.removeprefix(prefix).lower()
            if check_valid_content_id_or_infohash(result):
                return result
    return ""


def extract_content_id_from_url(url: str) -> str:
    """Extract the AceStream content ID from a URI."""
    return _extract_from_url(url, ACE_URL_PREFIXES_CONTENT_ID)


def extract_infohash_from_url(url: str) -> str | None:
    """Extract the AceStream infohash from a URL."""
    return _extract_from_url(url, ACE_URL_PREFIXES_INFOHASH) or None  # Infohash shouldn't be ""


def is_ace_uri(url: str) -> bool:
    """Check if the URL is one of the known AceStream URL forms."""
    return url.startswith((*ACE_URL_PREFIXES_CONTENT_ID, *ACE_URL_PREFIXES_INFOHASH))


def check_title_allowed(title: str, title_filter: dict[str, list[str]]) -> bool:
    """Check the title against a title filter.

    Evaluated in order: always_exclude_words, always_include_words, exclude_words,
    include_words (if populated, otherwise allow any).
    """
    if not title:
        return False

    title = title.lower()

    def has(key: str) -> bool:
        return any(word.lower() in title for word in title_filter[key])

    if has("always_exclude_words"):
        return False
    if has("always_include_words"):
        return True
    if has("exclude_words"):
        return False
    if title_filter["include_words"]:
        return has("include_words")
    return True


def trim_title(title: str) -> str:
    """Trim the title to a maximum length, only really needs to be used for HTML titles."""
    return title[:STREAM_TITLE_MAX_LENGTH].strip()


def get_title_override(content_id: str | None, cfg: dict[str, Any]) -> str | None:
    """Get a title override for a content ID or infohash, if configured."""
    if content_id is None:
        return None
    return cfg["content_id_infohash_name_overrides"].get(content_id)


def get_tvg_id_from_title(title: str) -> str:
    """Build a TVG ID from a title with a [CC] country code, e.g. 'Foo [UK]' -> 'Foo.uk'."""
    country_code_match = _COUNTRY_CODE_PATTERN.search(title)
    if country_code_match:
        country_code = country_code_match.group(1)
        title_no_cc = title.replace(f"[{country_code}]", "").strip()
        return f"{title_no_cc}.{country_code.lower()}"
    return ""


def populate_group_title(group_title: str, title: str, category_mapping: dict[str, list[str]]) -> str:
    """Map the group title onto a configured category, falling back to 'General'."""
    for category, keywords in category_mapping.items():
        if any(keyword in group_title.lower() for keyword in keywords) or any(
            keyword in title.lower() for keyword in keywords
        ):
            group_title = category
            break

    return group_title.strip().capitalize() or "General"
