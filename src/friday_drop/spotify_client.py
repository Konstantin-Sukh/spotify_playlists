"""Spotify client for searching artists, fetching recent releases, and creating playlists."""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

import spotipy
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOAuth

from friday_drop.models import TrackCandidate

logger = logging.getLogger(__name__)

SCOPES = "playlist-modify-public playlist-modify-private user-library-read"
PLAYLIST_BATCH_SIZE = 100
DEFAULT_REQUEST_DELAY_SECONDS = 0.25
MAX_RATE_LIMIT_WAIT_SECONDS = 15.0
RETRYABLE_SERVER_STATUSES = {500, 502, 503, 504}


class SpotifyClient:
    """Wrapper around spotipy for Friday Drop release collection and playlist creation."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        redirect_uri: str = "http://127.0.0.1:8888/callback",
        sp: spotipy.Spotify | None = None,
        request_delay_seconds: float | None = None,
    ) -> None:
        if sp is not None:
            self._sp = sp
            self._request_delay_seconds = (
                0.0 if request_delay_seconds is None else request_delay_seconds
            )
        else:
            cache_handler = MemoryCacheHandler()
            oauth = SpotifyOAuth(
                client_id=client_id,
                client_secret=client_secret,
                redirect_uri=redirect_uri,
                scope=SCOPES,
                cache_handler=cache_handler,
            )
            oauth.refresh_access_token(refresh_token)
            self._sp = spotipy.Spotify(
                auth_manager=oauth,
                requests_timeout=15,
                retries=0,
                status_retries=0,
            )
            self._request_delay_seconds = (
                DEFAULT_REQUEST_DELAY_SECONDS
                if request_delay_seconds is None
                else request_delay_seconds
            )
        self._has_called = False

    def search_artist(self, name: str) -> tuple[str, str] | None:
        """Search Spotify for an artist and return (artist_id, canonical_name) or None."""
        response = self._call(self._sp.search, q=f"artist:{name}", type="artist", limit=5)
        items = response.get("artists", {}).get("items", [])
        if not items:
            # Fallback to broader search if strict artist: filter returns nothing
            response = self._call(self._sp.search, q=name, type="artist", limit=5)
            items = response.get("artists", {}).get("items", [])

        if not items:
            return None

        target_lower = name.strip().lower()
        for item in items:
            if item["name"].strip().lower() == target_lower:
                return item["id"], item["name"]

        best = items[0]
        return best["id"], best["name"]

    def get_liked_artists(self, min_tracks: int = 1) -> list[tuple[str, str]]:
        """Return (artist_id, name) for artists with at least min_tracks in Liked Songs."""
        if min_tracks <= 0:
            return []

        counts: Counter[str] = Counter()
        names: dict[str, str] = {}
        offset = 0
        limit = 50

        while True:
            try:
                page = self._call(
                    self._sp.current_user_saved_tracks,
                    limit=limit,
                    offset=offset,
                )
            except SpotifyException as exc:
                if exc.http_status == 400 and limit > 10:
                    limit = 10
                    continue
                raise

            items = page.get("items", [])
            if not items:
                break

            for item in items:
                track = item.get("track") or {}
                seen_in_track: set[str] = set()
                for artist in track.get("artists", []):
                    artist_id = artist.get("id")
                    artist_name = artist.get("name")
                    if not artist_id or not artist_name or artist_id in seen_in_track:
                        continue
                    seen_in_track.add(artist_id)
                    counts[artist_id] += 1
                    names.setdefault(artist_id, artist_name)

            if page.get("next") is None:
                break
            offset += limit

        return [
            (artist_id, names[artist_id])
            for artist_id, count in counts.most_common()
            if count >= min_tracks
        ]

    def get_recent_tracks(
        self,
        artist_id: str,
        artist_name: str,
        lookback_days: int = 6,
        now_utc: datetime | None = None,
        max_tracks_per_release: int = 4,
        include_albums: bool = False,
        appears_on_max_pages: int = 0,
        include_singles: bool = True,
    ) -> list[TrackCandidate]:
        """Collect tracks from artist's releases within lookback_days (UTC)."""
        current_utc = now_utc or datetime.now(timezone.utc)
        cutoff_date = current_utc.date() - timedelta(days=lookback_days)

        tracks: list[TrackCandidate] = []
        recent_albums = self._fetch_recent_albums(
            artist_id,
            cutoff_date,
            include_singles=include_singles,
            include_albums=include_albums,
            appears_on_max_pages=appears_on_max_pages,
        )

        for album, is_appears_on in recent_albums:
            total_tracks = album.get("total_tracks")
            if total_tracks is not None and total_tracks > max_tracks_per_release:
                continue

            album_id = album["id"]
            album_name = album["name"]
            release_date = album["release_date"]

            album_tracks = self._fetch_album_tracks(album_id)
            if len(album_tracks) > max_tracks_per_release:
                continue

            for track in album_tracks:
                if is_appears_on:
                    track_artists = track.get("artists")
                    if track_artists and not any(a.get("id") == artist_id for a in track_artists):
                        continue
                tracks.append(
                    TrackCandidate(
                        uri=track["uri"],
                        name=track["name"],
                        artist_name=artist_name,
                        album_name=album_name,
                        release_date=release_date,
                    )
                )

        return tracks

    def create_playlist(
        self,
        name: str,
        track_uris: list[str],
        public: bool = False,
        description: str = "Свежие релизы за последние 6 дней, собранные агентом Friday Drop.",
    ) -> str:
        """Create a Spotify playlist and add tracks in batches. Returns the playlist URL."""
        playlist = self._call(
            self._sp.current_user_playlist_create,
            name=name,
            public=public,
            description=description,
        )
        playlist_id = playlist["id"]

        for idx in range(0, len(track_uris), PLAYLIST_BATCH_SIZE):
            batch = track_uris[idx : idx + PLAYLIST_BATCH_SIZE]
            self._call(self._sp.playlist_add_items, playlist_id, batch)

        return playlist["external_urls"]["spotify"]

    def _fetch_recent_albums(
        self,
        artist_id: str,
        cutoff_date: date,
        include_singles: bool = True,
        include_albums: bool = False,
        appears_on_max_pages: int = 0,
    ) -> list[tuple[dict, bool]]:
        """Fetch artist singles (and optionally albums / appears_on) on or after cutoff_date."""
        recent: list[tuple[dict, bool]] = []
        seen_ids: set[str] = set()
        limit = 10

        groups: list[tuple[str, int, bool]] = []
        if include_singles:
            groups.append(("single", 1, True))
        if include_albums:
            groups.append(("album", 1, True))
        if appears_on_max_pages > 0:
            groups.append(("appears_on", appears_on_max_pages, False))

        for include_group, max_pages, stop_when_no_recent in groups:
            is_appears_on = include_group == "appears_on"
            offset = 0
            for _ in range(max_pages):
                page = self._call(
                    self._sp.artist_albums,
                    artist_id,
                    include_groups=include_group,
                    limit=limit,
                    offset=offset,
                )
                items = page.get("items", [])
                if not items:
                    break

                found_recent_on_page = False
                for album in items:
                    if is_appears_on and album.get("album_type") == "compilation":
                        continue

                    release_date = _parse_release_date(
                        album.get("release_date", ""),
                        album.get("release_date_precision", ""),
                    )
                    if release_date is not None and release_date >= cutoff_date:
                        found_recent_on_page = True
                        album_id = album.get("id")
                        if album_id and album_id not in seen_ids:
                            seen_ids.add(album_id)
                            recent.append((album, is_appears_on))

                if page.get("next") is None or (stop_when_no_recent and not found_recent_on_page):
                    break
                offset += limit

        return recent

    def _fetch_album_tracks(self, album_id: str) -> list[dict]:
        """Fetch all tracks for a given album ID."""
        tracks: list[dict] = []
        offset = 0
        limit = 50

        while True:
            page = self._call(self._sp.album_tracks, album_id, limit=limit, offset=offset)
            items = page.get("items", [])
            if not items:
                break
            tracks.extend(items)
            if page.get("next") is None:
                break
            offset += limit

        return tracks

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Invoke a Spotipy method with polite pacing and bounded retries."""
        max_attempts = 3
        for attempt in range(max_attempts):
            if self._has_called and self._request_delay_seconds > 0:
                time.sleep(self._request_delay_seconds)
            self._has_called = True

            try:
                return fn(*args, **kwargs)
            except SpotifyException as exc:
                if exc.http_status == 429:
                    retry_after = _parse_retry_after(exc.headers)
                    if (
                        retry_after is not None
                        and retry_after <= MAX_RATE_LIMIT_WAIT_SECONDS
                        and attempt < max_attempts - 1
                    ):
                        wait = retry_after + 0.5
                        logger.warning("Spotify 429, жду %.1f сек и повторяю...", wait)
                        time.sleep(wait)
                        continue
                    logger.error(
                        "Spotify rate limit (429), Retry-After=%s сек. Прерываем без ожидания.",
                        retry_after,
                    )
                    raise

                if exc.http_status in RETRYABLE_SERVER_STATUSES and attempt < max_attempts - 1:
                    logger.warning("Spotify %s, повтор через 2 сек...", exc.http_status)
                    time.sleep(2.0)
                    continue
                raise


def _parse_retry_after(headers: dict[str, Any] | None) -> float | None:
    """Extract numeric Retry-After header in seconds, if present."""
    if not headers:
        return None
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _parse_release_date(raw_date: str, precision: str) -> date | None:
    """Parse Spotify release_date when full day precision is available."""
    if precision != "day" or not raw_date:
        return None
    try:
        return date.fromisoformat(raw_date)
    except ValueError:
        return None
