# AceReStreamer for Dispatcharr

A [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr) plugin version of [AceReStreamer](https://github.com/kism/AceReStreamer). It scrapes AceStream links from HTML pages, IPTV (m3u8) playlists and infohash APIs into an M3U account whose streams play straight from your AceStream engine.

Each scrape:

1. fetches every configured source and picks titles, tvg-ids, groups and logos the same way AceReStreamer does
2. resolves infohash-only streams to content ids through the engine API, caching the result
3. writes `acerestreamer.m3u` to the plugin's data directory; each URL is `<engine>/ace/getstream?id=<content_id>&pid=<n>`
4. creates or updates an M3U account named **AceReStreamer** that points at that file, then refreshes it

Scrapes run on a schedule (default every 60 minutes), shortly after you save changed settings, and when you press **Scrape now**.

## Compared to AceReStreamer

Dispatcharr already proxies MPEG-TS, shares one upstream per channel, limits concurrent streams per M3U account and drops streams that disappear (`stale_stream_days`). This plugin therefore leaves out:

- the AcePool, the HLS and TS restreaming, and Xtream Codes emulation
- the database, the quality checker, and logo downloading (logo URLs from sources are passed through)
- the web UI; the plugin's settings replace it

Each stream gets a stable, unique engine `pid`, so several channels can play at the same time. AceReStreamer's pool used to handle this.

## Install

Zip the `acerestreamer` folder:

```bash
zip -r acerestreamer.zip acerestreamer -x '*/__pycache__/*'
```

Then in Dispatcharr (0.34.0 or later), go to **Plugins → Import**, choose the zip, enable the plugin and approve its capabilities.

After the first scrape, enable the new groups for the AceReStreamer account in Dispatcharr's M3U group settings, as you would for any other M3U account.

### Slow streams

AceStream can take longer to start than Dispatcharr's 8 second **Stream Startup Timeout**, so Dispatcharr skips to the next stream. The first successful scrape creates a stream profile, **AceStream (slow start)**, that extends this to about 25 seconds. Assign it to your AceStream channels, or to their groups in the M3U group settings if you use auto channel sync. It applies to every stream in a channel.

The plugin never changes the profile after creating it. To get the default back, delete it and scrape again.

## Settings

| Setting | Default | |
|---|---|---|
| AceStream engine URL | `http://acestream:6878` | As reachable from Dispatcharr. This URL is written into every stream. |
| Transcode AC3 audio | on | `transcode_ac3` on the engine URL |
| Max concurrent streams | 4 | Set on the M3U account |
| Scrape interval (minutes) | 60 | Minimum 5 |
| Remote settings URL | | An AceReStreamer config export. When set, it is used instead of the JSON below. |
| Scraper config (JSON) | | AceReStreamer's `scraper` section, or a whole config export |

Existing AceReStreamer configs work unchanged. `content_id_infohash_name_overrides` and `category_mapping` are honoured. Example:

```json
{
  "html": [
    {
      "name": "Some site",
      "url": "https://example.com/streams",
      "html_filter": {"target_class": "stream-title", "check_sibling": true},
      "title_filter": {"exclude_words": ["test"], "regex_postprocessing": ["Server \\d+: "]}
    }
  ],
  "iptv_m3u8": [{"name": "A playlist", "url": "https://example.com/ace.m3u8"}],
  "api": [{"name": "An API", "url": "https://example.com/api/streams"}]
}
```

## Development

Dispatcharr only ships `requests` and `lxml`, so the plugin uses nothing else.

```bash
uv sync
uv run pytest
uv run ruff format && uv run ruff check
uv run ty check
```

The tests reuse AceReStreamer's scraper fixtures to check that the port matches the original.

### Running it in Dispatcharr

`compose.dev.yml` starts a throwaway Dispatcharr and an AceStream engine, with this checkout mounted as the plugin:

```bash
printf 'PUID=%s\nPGID=%s\n' "$(id -u)" "$(id -g)" > .env # So Dispatcharr can read the checkout
docker compose -f compose.dev.yml up -d
```

Open <http://localhost:9191> (set `DISPATCHARR_DEV_PORT` to change the port), create a user and enable the plugin. After editing code, press refresh on the Plugins page, no restart needed.

To scrape the test fixtures rather than real sites, serve them inside the container and use `http://localhost:8999/playlist1.m3u8` as an `iptv_m3u8` source. Their content ids are fake, so they won't play.

```bash
docker compose -f compose.dev.yml exec -d dispatcharr python3 -m http.server 8999 -d /fixtures
```

`docker compose -f compose.dev.yml down -v` deletes everything.
