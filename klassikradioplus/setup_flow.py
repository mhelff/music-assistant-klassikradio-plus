"""Setup flow for Klassik Radio Plus provider."""
from __future__ import annotations

import aiohttp

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType
from music_assistant_models.errors import LoginFailed

from music_assistant.models.setup_flow import SetupSession

CONF_USERNAME = "username"
CONF_PASSWORD = "password"

BASE_URL = "https://klassikradioplus.de"
API_KEY = "c54b7c48-f54b-4b0e-a64b-19244175e5b3"

_ENTRIES = [
    ConfigEntry(
        key=CONF_USERNAME,
        type=ConfigEntryType.STRING,
        label="Username (E-Mail)",
        required=True,
    ),
    ConfigEntry(
        key=CONF_PASSWORD,
        type=ConfigEntryType.SECURE_STRING,
        label="Password",
        required=True,
    ),
]


async def run_setup(session: SetupSession) -> None:
    """Run the interactive setup for this provider."""
    errors: dict[str, str] | None = None
    prefill: dict[str, str] = {}

    if session.context.kind == "reconfigure" and session.context.setup_data:
        prefill = {
            CONF_USERNAME: session.context.setup_data.get(CONF_USERNAME, ""),
        }

    entries = [
        ConfigEntry(
            key=e.key,
            type=e.type,
            label=e.label,
            required=e.required,
            default_value=prefill.get(e.key),
        )
        for e in _ENTRIES
    ]

    while True:
        values = await session.form(entries, step_id="user", errors=errors, last_step=True)
        username = str(values[CONF_USERNAME])
        password = str(values[CONF_PASSWORD])

        try:
            await _validate_credentials(username, password)
        except LoginFailed as exc:
            errors = {"base": str(exc)}
            continue

        await session.finish(values)
        return


async def _validate_credentials(username: str, password: str) -> None:
    """Validate credentials against the Klassik Radio Plus API."""
    url = f"{BASE_URL}/de/api/login_check"
    headers = {
        "Content-Type": "application/json",
        "X-API-KEY": API_KEY,
    }
    payload = {"username": username, "password": password}

    async with aiohttp.ClientSession() as http_session:
        async with http_session.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                raise LoginFailed("invalid_credentials")
            data = await resp.json()
            if "token" not in data:
                raise LoginFailed("invalid_credentials")
