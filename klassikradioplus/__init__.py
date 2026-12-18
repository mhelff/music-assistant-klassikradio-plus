"""Klassik Radio Plus music provider for Music Assistant.

Streams over 180 curated radio channels from klassikradioplus.de.

API:
  - Auth: JWT via POST /{lang}/api/login_check
  - Catalogue: GET /{lang}/api/private/catalogue?platform=web
  - Category:  GET /{lang}/api/private/category/{slug}
  - Station:   GET /{lang}/api/private/station/{id}/{bitrate}  (numeric id OR slug)
  - Song URL:  GET /{lang}/api/private/song-url/{station_id}/{bitrate}
  - Favourites: GET/POST/DELETE /{lang}/api/private/favourites/{station_id}

item_id = str(station["id"])  (numeric). Live radio stations (type="radio-station")
cannot be favorited via the KRP API; only curated stations (type="station") support it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Sequence
from typing import TYPE_CHECKING

import aiohttp

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    ImageType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import LoginFailed, MediaNotFoundError
from music_assistant_models.media_items import (
    AudioFormat,
    BrowseFolder,
    MediaItemImage,
    MediaItemType,
    ProviderMapping,
    Radio,
)
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.models.music_provider import MusicProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

_LOGGER = logging.getLogger(__name__)

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_BITRATE = "bitrate"
CONF_LANGUAGE = "language"

BASE_URL = "https://klassikradioplus.de"
API_KEY = "c54b7c48-f54b-4b0e-a64b-19244175e5b3"
ACCEPT_V2 = "application/vnd.krs.api+json;version=2.0"
ACCEPT_V3 = "application/vnd.krs.api+json;version=3.0"

_TOKEN_EXPIRY_BUFFER = 300  # Refresh 5 min before expiry

SUPPORTED_FEATURES = {
    ProviderFeature.BROWSE,
    ProviderFeature.LIBRARY_RADIOS,
    ProviderFeature.LIBRARY_RADIOS_EDIT,
}


async def setup(
    mass: MusicAssistant,
    manifest: ProviderManifest,
    config: ProviderConfig,
) -> ProviderInstanceType:
    """Initialize provider instance with the given configuration."""
    return KlassikRadioPlusProvider(mass, manifest, config, SUPPORTED_FEATURES)


class KlassikRadioPlusProvider(MusicProvider):
    """Klassik Radio Plus music provider."""

    _token: str = ""
    _token_expiry: float = 0.0
    _http: aiohttp.ClientSession | None = None
    _lang: str = "de"
    _bitrate: int = 128

    async def handle_async_init(self) -> None:
        """Connect and authenticate on startup."""
        self._lang = str(self.config.get_value(CONF_LANGUAGE) or "de")
        self._bitrate = int(self.config.get_value(CONF_BITRATE) or 128)
        self._http = aiohttp.ClientSession(
            headers={
                "X-API-KEY": API_KEY,
                "User-Agent": "MusicAssistant/KlassikRadioPlus",
                "Content-Type": "application/json",
            }
        )
        await self._login()

    async def unload(self, is_removed: bool = False) -> None:
        """Clean up connections."""
        if self._http:
            await self._http.close()
            self._http = None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return runtime configuration options."""
        return (
            ConfigEntry(
                key=CONF_BITRATE,
                type=ConfigEntryType.INTEGER,
                label="Stream bitrate (kbps)",
                default_value=128,
                description="Audio bitrate in kbps. Common values: 64, 128, 192, 320.",
            ),
            ConfigEntry(
                key=CONF_LANGUAGE,
                type=ConfigEntryType.STRING,
                label="API language",
                default_value="de",
                description="Language code for API responses: de, en, it.",
            ),
        )

    @property
    def is_streaming_provider(self) -> bool:
        """Return True — catalogue differs from library content."""
        return True

    @property
    def _session(self) -> aiohttp.ClientSession:
        """Return the HTTP session, raising if not initialised."""
        assert self._http is not None, "HTTP session not initialised"
        return self._http

    # ------------------------------------------------------------------
    # Library (favourites synced with KRP account)
    # ------------------------------------------------------------------

    async def get_library_radios(self) -> AsyncGenerator[Radio, None]:
        """Yield all stations the user has favourited on KlassikRadio Plus.

        The KRP API has no bulk-list endpoint, so we iterate all categories
        and collect stations where favourite=True.
        """
        await self._ensure_token()
        catalogue = await self._api_get("api/private/catalogue?platform=web", accept=ACCEPT_V3)
        if not isinstance(catalogue, list):
            return

        seen_ids: set[str] = set()
        for section in catalogue:
            if section.get("itemType") != "category":
                continue
            slug = section.get("slug")
            if not slug:
                continue
            category = await self._api_get(f"api/private/category/{slug}", accept=ACCEPT_V2)
            if not isinstance(category, dict):
                continue
            for station in category.get("stations", []):
                station_id = str(station.get("id", ""))
                if not station_id or station_id in seen_ids:
                    continue
                seen_ids.add(station_id)
                if station.get("favorite"):
                    radio = self._station_to_radio(station)
                    if radio:
                        yield radio

    async def library_add(self, item: MediaItemType) -> bool:
        """Add a station to the user's KRP favourites."""
        result = await self._api_post(f"api/private/favourites/{item.item_id}")
        if isinstance(result, dict) and result.get("code") == 200:
            return True
        _LOGGER.warning("library_add failed for %s: %s", item.item_id, result)
        # Return True anyway so MA stores it locally even if KRP doesn't support it
        # (e.g. live radio-station type)
        return True

    async def library_remove(self, prov_item_id: str, media_type: MediaType) -> bool:
        """Remove a station from the user's KRP favourites."""
        result = await self._api_delete(f"api/private/favourites/{prov_item_id}")
        if isinstance(result, dict) and result.get("code") == 200:
            return True
        _LOGGER.warning("library_remove failed for %s: %s", prov_item_id, result)
        return True

    # ------------------------------------------------------------------
    # Browse
    # ------------------------------------------------------------------

    async def browse(self, path: str) -> Sequence[MediaItemType | BrowseFolder]:
        """Browse categories and stations."""
        await self._ensure_token()

        # Normalize path: strip domain/instance prefix in all formats MA uses
        clean = path
        for prefix in (
            f"{self.instance_id}://",
            f"{self.domain}://",
            f"{self.instance_id}/",
            f"{self.domain}/",
        ):
            if clean.startswith(prefix):
                clean = clean[len(prefix):]
                break
        else:
            if clean in (self.domain, self.instance_id):
                clean = ""
        clean = clean.strip("/")

        _LOGGER.debug("browse: path=%r  clean=%r", path, clean)

        if not clean:
            # Root: list all top-level categories
            catalogue = await self._api_get(
                "api/private/catalogue?platform=web", accept=ACCEPT_V3
            )
            if not isinstance(catalogue, list):
                return []
            result: list[MediaItemType | BrowseFolder] = []
            for section in catalogue:
                if section.get("itemType") != "category":
                    continue
                slug = section.get("slug")
                title = section.get("title") or slug or ""
                if not slug:
                    continue
                result.append(
                    BrowseFolder(
                        item_id=slug,
                        provider=self.instance_id,
                        path=f"{self.instance_id}://{slug}",
                        name=title,
                    )
                )
            return result

        # Subfolder: list stations in this category
        slug = clean.split("/")[-1]
        category = await self._api_get(f"api/private/category/{slug}", accept=ACCEPT_V2)
        if not isinstance(category, dict):
            return []

        stations: list[MediaItemType | BrowseFolder] = []
        for station in category.get("stations", []):
            radio = self._station_to_radio(station)
            if radio:
                stations.append(radio)
        return stations

    # ------------------------------------------------------------------
    # Radio lookup
    # ------------------------------------------------------------------

    async def get_radio(self, prov_radio_id: str) -> Radio:
        """Return a single radio station by numeric station ID."""
        await self._ensure_token()
        data = await self._api_get(f"api/private/station/{prov_radio_id}/{self._bitrate}")
        if not isinstance(data, dict) or not data.get("id"):
            raise MediaNotFoundError(f"Station not found: {prov_radio_id}")
        radio = self._station_to_radio(data)
        if not radio:
            raise MediaNotFoundError(f"Could not parse station: {prov_radio_id}")
        return radio

    # ------------------------------------------------------------------
    # Playback
    # ------------------------------------------------------------------

    async def get_stream_details(
        self, item_id: str, media_type: MediaType = MediaType.RADIO
    ) -> StreamDetails:
        """Return stream details for a station (numeric station ID)."""
        await self._ensure_token()
        data = await self._api_get(f"api/private/station/{item_id}/{self._bitrate}")
        if not isinstance(data, dict):
            raise MediaNotFoundError(f"Station not found: {item_id}")

        stream_url: str | None = data.get("stream_url")
        is_premium: bool = data.get("premium", False)
        station_type: str = data.get("type", "station")

        if stream_url and (not is_premium or station_type == "radio-station"):
            # Free/live station with a direct AAC stream URL
            return StreamDetails(
                provider=self.instance_id,
                item_id=item_id,
                audio_format=AudioFormat(
                    content_type=ContentType.AAC,
                    bit_rate=self._bitrate,
                ),
                media_type=MediaType.RADIO,
                stream_type=StreamType.HTTP,
                path=stream_url,
                allow_seek=False,
            )

        # Premium curated station — custom song-chaining stream
        return StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            audio_format=AudioFormat(
                content_type=ContentType.MP4,
                bit_rate=self._bitrate,
            ),
            media_type=MediaType.RADIO,
            stream_type=StreamType.CUSTOM,
            allow_seek=False,
        )

    async def get_audio_stream(
        self,
        streamdetails: StreamDetails,
        seek_position: int = 0,
    ) -> AsyncGenerator[bytes, None]:
        """Stream premium stations by chaining per-song signed URLs."""
        station_id = streamdetails.item_id
        await self._ensure_token()

        while True:
            await self._ensure_token()
            url_data = await self._api_get(
                f"api/private/song-url/{station_id}/{self._bitrate}"
            )
            if not isinstance(url_data, dict):
                _LOGGER.error("Unexpected song-url response for station %s", station_id)
                return

            song_url = url_data.get("url")
            if not song_url:
                _LOGGER.error("No song URL for station %s", station_id)
                return

            _LOGGER.debug("Streaming station %s: %.80s…", station_id, song_url)

            try:
                async with self._session.get(
                    song_url, timeout=aiohttp.ClientTimeout(total=600)
                ) as resp:
                    if resp.status != 200:
                        _LOGGER.warning("Song URL HTTP %s for station %s", resp.status, station_id)
                        return
                    async for chunk in resp.content.iter_chunked(65536):
                        yield chunk
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                _LOGGER.error("Stream error for station %s: %s", station_id, exc)
                return

            await asyncio.sleep(0.5)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _station_to_radio(self, station: dict) -> Radio | None:
        """Convert a raw station dict to a Radio media item.

        item_id is the numeric station ID (as string).
        """
        station_id = station.get("id")
        title = station.get("title")
        if not station_id or not title:
            return None

        item_id = str(station_id)
        in_library = bool(station.get("favorite", False))

        radio = Radio(
            item_id=item_id,
            provider=self.instance_id,
            name=title,
            provider_mappings={
                ProviderMapping(
                    item_id=item_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    available=True,
                    in_library=in_library,
                )
            },
        )

        description: str = station.get("description", "")
        if description:
            radio.metadata.description = description

        image_url: str | None = station.get("image")
        if image_url:
            radio.metadata.images = [
                MediaItemImage(
                    type=ImageType.THUMB,
                    path=image_url,
                    provider=self.instance_id,
                    remotely_accessible=True,
                )
            ]

        return radio

    async def _login(self) -> None:
        """Authenticate and store the JWT."""
        username = self.get_setup_value(CONF_USERNAME)
        password = self.get_setup_value(CONF_PASSWORD)
        url = f"{BASE_URL}/{self._lang}/api/login_check"
        try:
            async with self._session.post(
                url,
                json={"username": username, "password": password},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    raise LoginFailed(f"Login failed: HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            raise LoginFailed(f"Login request failed: {exc}") from exc

        token = data.get("token")
        if not token:
            raise LoginFailed("Login response missing token")

        self._token = token
        self._token_expiry = time.monotonic() + 3600 - _TOKEN_EXPIRY_BUFFER
        self._session.headers.update({"Authorization": f"Bearer {self._token}"})
        _LOGGER.info("Logged in to Klassik Radio Plus as %s", username)

    async def _refresh_token(self) -> None:
        """Try a token refresh; fall back to full re-login on failure."""
        try:
            async with self._session.post(
                f"{BASE_URL}/de/api/token/refresh",
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    await self._login()
                    return
                data = await resp.json(content_type=None)
        except aiohttp.ClientError:
            await self._login()
            return

        token = data.get("token")
        if not token:
            await self._login()
            return

        self._token = token
        self._token_expiry = time.monotonic() + 3600 - _TOKEN_EXPIRY_BUFFER
        self._session.headers.update({"Authorization": f"Bearer {self._token}"})
        _LOGGER.debug("Token refreshed for Klassik Radio Plus")

    async def _ensure_token(self) -> None:
        """Refresh the token if it is about to expire."""
        if time.monotonic() >= self._token_expiry:
            await self._refresh_token()

    async def _api_get(self, path: str, accept: str | None = None) -> dict | list:
        """Perform an authenticated GET request; retry once on 401."""
        url = f"{BASE_URL}/{self._lang}/{path}"
        extra: dict[str, str] = {}
        if accept:
            extra["Accept"] = accept

        for attempt in range(2):
            try:
                async with self._session.get(
                    url, headers=extra, timeout=aiohttp.ClientTimeout(total=15)
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        await self._login()
                        continue
                    if resp.status >= 400:
                        _LOGGER.warning("API GET %s returned HTTP %s", path, resp.status)
                        return {}
                    raw = await resp.read()
                    if not raw:
                        _LOGGER.warning("API GET %s returned empty body", path)
                        return {}
                    try:
                        return json.loads(raw)
                    except json.JSONDecodeError as exc:
                        _LOGGER.warning("API GET %s non-JSON: %s", path, exc)
                        return {}
            except aiohttp.ClientError as exc:
                _LOGGER.error("API GET %s failed: %s", path, exc)
                return {}
        return {}

    async def _api_post(self, path: str, data: dict | None = None) -> dict:
        """Perform an authenticated POST request."""
        url = f"{BASE_URL}/{self._lang}/{path}"
        try:
            async with self._session.post(
                url, json=data, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                raw = await resp.read()
                return json.loads(raw) if raw else {"code": resp.status}
        except (aiohttp.ClientError, json.JSONDecodeError) as exc:
            _LOGGER.error("API POST %s failed: %s", path, exc)
            return {}

    async def _api_delete(self, path: str) -> dict:
        """Perform an authenticated DELETE request."""
        url = f"{BASE_URL}/{self._lang}/{path}"
        try:
            async with self._session.delete(
                url, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                raw = await resp.read()
                return json.loads(raw) if raw else {"code": resp.status}
        except (aiohttp.ClientError, json.JSONDecodeError) as exc:
            _LOGGER.error("API DELETE %s failed: %s", path, exc)
            return {}
