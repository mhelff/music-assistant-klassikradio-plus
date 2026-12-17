# Klassik Radio Plus Provider for Music Assistant

A community provider for [Music Assistant](https://music-assistant.io/) that connects to [Klassik Radio Plus](https://klassikradioplus.de) — a German streaming service with over 180 curated radio channels covering classical music, jazz, lounge, film music, wellness, pop and more.

## Features

- Browse all 180+ stations organised by category (Stimmungen, Jazz, Filmmusik, Wellness, Komponisten …)
- Stream free stations directly via AAC/HLS
- Stream premium stations via signed audio files (song-by-song)
- Automatic JWT refresh — no manual re-authentication needed
- Configurable bitrate (64 / 128 / 192 / 320 kbps)

## Requirements

- An active **Klassik Radio Plus** subscription at <https://klassikradioplus.de>
- Music Assistant ≥ 2024.11.0

## Installation

1. Open Music Assistant → Marketplace → search for **Klassik Radio Plus**
2. Click **Install**, then **Add** to configure a new instance
3. Enter your Klassik Radio Plus e-mail and password

Or install manually by pointing HACS (or the MA custom-provider path) at this repository.

## Configuration options

| Option | Default | Description |
|--------|---------|-------------|
| Stream bitrate | 128 | Audio bitrate in kbps (64 / 128 / 192 / 320) |
| API language | de | Language code for station descriptions (de / en / it) |

## How it works

The provider reverse-engineers the web-app API at `klassikradioplus.de`:

- **Free stations** (e.g. Klassik Radio Live, Smooth Jazz) expose a direct AAC stream URL and are played as plain HTTP streams.
- **Premium stations** (e.g. Piano Jazz, Best of Bach) are served song-by-song through time-limited signed S3 URLs. The provider chains them seamlessly into a continuous stream.

## Contributing

Issues and pull requests welcome at <https://github.com/mhelff/music-assistant-klassikradio-plus>.

## License

MIT
