"""AceReStreamer for Dispatcharr: scrape AceStream sources into a file-based M3U account.

Fields and actions are declared in plugin.json.
"""

import json
import threading
from pathlib import Path
from typing import Any

import requests

from . import scraper

ACCOUNT_NAME = "AceReStreamer"
M3U_FILENAME = "acerestreamer.m3u"
INFOHASH_CACHE_FILENAME = "infohash_content_id_cache.json"
MIN_SCRAPE_INTERVAL_MINUTES = 5


class Plugin:
    name = "AceReStreamer"
    version = "0.1.0"
    description = "Scrapes AceStream links from HTML, IPTV and API sources into an M3U account."
    author = "Kieran Gee"

    def run(self, action: str, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:  # noqa: ARG002
        if action == "scrape_now":
            return scrape_now(context)
        return {"status": "error", "message": f"Unknown action: {action}"}

    def on_leader_acquired(self, context: dict[str, Any]) -> None:
        context["start_service"](lambda stop_event: _schedule_loop(context, stop_event), name="scrape-scheduler")

    def on_leader_lost(self, context: dict[str, Any]) -> None:
        pass  # The scheduler thread is stopped by Dispatcharr via its stop_event


def _schedule_loop(context: dict[str, Any], stop_event: threading.Event) -> None:
    """Queue a scrape, then sleep for the configured interval, until stopped."""
    logger = context["logger"]
    while not stop_event.is_set():
        try:
            context["dispatch_scheduled_task"]("scrape_now", {})
            minutes = float(context["get_settings"]().get("scrape_interval_minutes") or 60)
        except Exception:
            logger.exception("Failed to queue scheduled scrape")
            minutes = 60
        stop_event.wait(max(minutes, MIN_SCRAPE_INTERVAL_MINUTES) * 60)


def load_scraper_config(settings: dict[str, Any]) -> dict[str, Any]:
    """Scraper config from the remote settings URL if set, otherwise the pasted JSON."""
    remote_url = (settings.get("remote_settings_url") or "").strip()
    if remote_url:
        response = requests.get(remote_url, timeout=scraper.HTTP_TIMEOUT)
        response.raise_for_status()
        raw = response.json()
    else:
        raw = json.loads(settings.get("scraper_config") or "{}")
    return scraper.load_config(raw)


def scrape_now(context: dict[str, Any]) -> dict[str, Any]:
    settings: dict[str, Any] = context["settings"]
    report_progress = context["report_progress"]
    data_dir = Path(context["data_dir"])
    data_dir.mkdir(parents=True, exist_ok=True)
    ace_address = settings.get("ace_address") or "http://acestream:6878"

    try:
        cfg = load_scraper_config(settings)
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        return {"status": "error", "message": f"Invalid scraper config: {e}"}
    if not cfg["sites"]:
        return {"status": "error", "message": "No scraper sources configured"}

    report_progress(5, f"Scraping {len(cfg['sites'])} sources")
    streams = scraper.scrape_all(cfg, ace_address, data_dir / INFOHASH_CACHE_FILENAME)
    if not streams:
        # Don't overwrite the playlist with nothing, a flaky source shouldn't wipe every channel
        return {"status": "error", "message": "Scrape found no streams, playlist left unchanged"}

    report_progress(80, f"Writing {len(streams)} streams")
    m3u_path = data_dir / M3U_FILENAME
    tmp_path = m3u_path.with_suffix(".tmp")
    tmp_path.write_text(
        scraper.build_m3u(streams, ace_address, transcode_audio=bool(settings.get("transcode_audio", True))),
        encoding="utf-8",
    )
    tmp_path.replace(m3u_path)

    from apps.m3u.models import M3UAccount  # noqa: PLC0415  # ty: ignore[import-not-found] Only importable inside Dispatcharr

    account, _ = M3UAccount.objects.update_or_create(
        name=ACCOUNT_NAME,
        defaults={
            "file_path": str(m3u_path),
            "max_streams": int(settings.get("max_streams") or 0),
            "account_type": M3UAccount.Types.STADNARD,  # sic, Dispatcharr's spelling
        },
    )
    context["dispatch_internal_task"]("apps.m3u.tasks.refresh_single_m3u_account", args=[account.id])

    report_progress(100, "Done")
    return {"status": "ok", "message": f"Wrote {len(streams)} streams, refreshing M3U account '{ACCOUNT_NAME}'"}
