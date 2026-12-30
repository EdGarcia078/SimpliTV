# SimpliTV

SimpliTV turns a local media library into private linear web television. Viewers tune into scheduled channels and join whatever is already airing.

SimpliTV is designed for modest hardware, such as an older laptop or a small home server. It uses **Direct Play with HTTP Range requests** to avoid unnecessary live transcoding.

## Table of Contents

- [Prerequisites](#prerequisites)
- [Installation and setup](#installation-and-setup)
- [Run the server](#run-the-server)
  - [First start and security](#first-start-and-security)
  - [Install as a PWA](#install-as-a-pwa)
  - [Update from the admin panel](#update-from-the-admin-panel)
- [Web player controls](#web-player-controls)
- [Portable channel configuration](#portable-channel-configuration)
  - [Manage channels in the admin panel](#manage-channels-in-the-admin-panel)
  - [`channel.yaml`](#channelyaml)
  - [`series.yaml`](#seriesyaml)
  - [`franchise.yaml`](#franchiseyaml)
  - [Removed or missing media](#removed-or-missing-media)
  - [Defaults for new YAML files](#defaults-for-new-yaml-files)
- [System languages](#system-languages)
  - [Install or share a language pack](#install-or-share-a-language-pack)
- [Library optimization](#library-optimization)
- [MP4 compatibility conversion](#mp4-compatibility-conversion)
- [Automated tests](#automated-tests)

## Prerequisites

- Python 3.10+
- `ffmpeg` and `ffprobe` for media inspection and processing

## Installation and setup

1. **Create and activate a virtual environment.**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies.**

   ```bash
   pip install --upgrade -r requirements.txt
   ```

   You can copy the example configuration before starting the server.

   ```bash
   cp .env.example .env
   ```

   The default settings support home access at `http://LOCAL_IP:8000`.

3. **Put your media into channel folders.** The canonical hierarchy is `media/<CHANNEL>/Series/...` and `media/<CHANNEL>/Movies/...`.

   ```text
   media/
   └── Channel 1/
       ├── channel.yaml
       ├── Series/
       │   ├── JoJo/
       │   │   ├── series.yaml
       │   │   └── Season 1/
       │   │       ├── S01E01 - Dio the Invader.mp4
       │   │       └── S01E02 - A Letter from the Past.mp4
       │   └── Show without seasons/
       │       ├── series.yaml
       │       ├── E01 - Beginning.mp4
       │       └── E02 - Finale.mp4
       └── Movies/
           ├── Akira.mp4
           └── Harry Potter/
               ├── franchise.yaml
               └── Harry Potter and the Philosopher's Stone.mp4
   ```

   The scanner creates missing `channel.yaml`, `Series/`, `Movies/`, `series.yaml` and `franchise.yaml` entries. Rearrange media stored directly under `media/<CHANNEL>/<SHOW>/...` into the canonical hierarchy so it can be indexed. Episodes placed directly inside a series folder display as `Episode N` with no assigned season. When upgrading an older installation, SimpliTV moves the legacy `anime/` root to `media/` when possible. Its contents still need the canonical hierarchy.

   SimpliTV watches the library while running. A new folder under `media/` receives its structure and YAML immediately. It enters the index and channel lists once it contains a valid video. If a channel becomes empty, SimpliTV removes its index, broadcast and permissions. If content returns, the channel gets a new ID and new permissions. Unambiguous renames within a channel preserve identity and history. Moves between channels count as removal and addition.

## Run the server

To allow access from the host and other devices on the local network, run the following commands.

```bash
source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

- The web player is available at `http://localhost:8000` on the host and at `http://LOCAL_IP:8000` from a phone, tablet or smart TV on the LAN.
- Interactive API documentation is disabled by default. Set `ENABLE_API_DOCS=true` during development to enable `/docs`, `/redoc` and `/openapi.json`.

### First start and security

On a new installation, select **Set up the initial administrator** on the sign-in page. Copy the one-time code from the server console and choose a password for `admin`. The code expires after 15 minutes and allows up to eight failed attempts. Restart the server to get a new code if it expires or the attempts run out. Upgraded installations that still use the factory password go through the same setup.

Home access at `http://LOCAL_IP:8000` is supported by default. For access outside the LAN, deploy behind HTTPS and set `SECURE_COOKIES=true`. Set `ENABLE_HSTS=true` only when every connection uses HTTPS. A domain, Cloudflare and a reverse proxy are optional deployment choices.

See [SECURITY.md](SECURITY.md) for threat assumptions, trusted proxies, sessions, permissions and deployment guidance.

### Install as a PWA

SimpliTV ships a Web App Manifest and service worker. Supported browsers can install it with `display: standalone`, dedicated 192×192 and 512×512 icons, and a `maskable` icon for systems that mask home screen icons.

Installation is optional for viewers and administrators. Open **Account → App** in the player. The native prompt opens after choosing **Install SimpliTV** in browsers that expose it. Other browsers have manual instructions behind the information button.

The service worker precaches only the player scripts, stylesheet and small default icon. Administration assets and installation artwork load on demand. Each static URL carries its own content fingerprint. Authenticated pages, API responses, streams and `Range` responses stay out of Cache Storage. Changes to the player assets create a new cache. Activation removes the previous one.

For a portable release, optionally run `python scripts/prepare_static.py /path/to/new-static --esbuild /path/to/esbuild` (tested with esbuild 0.25.12). Use the resulting directory as `app/static` in the release copy before starting the server. The script leaves the source tree intact. Git installations work without a build step or Node.js. Restart the server after replacing any assets so fingerprints match the deployed files.

The web player works over HTTP on a LAN. The installation controls display **HTTPS required** when accessed from an insecure context. Caddy, Nginx, Cloudflare or another reverse proxy can provide the HTTPS connection.

### Update from the admin panel

The admin header periodically checks the local `main` branch against `origin/main`. When a fast-forward is available, **Update system** runs `git pull --ff-only origin main` after confirmation. SimpliTV responds to the browser and restarts the Python process to load the updated code.

If `origin/main` moves back to an ancestor of a revision that SimpliTV verified was published, **Update system** shows both commits and requests confirmation. The server rechecks those commits and runs `git reset --hard` against the confirmed SHA. The local reference `refs/simplitv/pre-rollback` keeps the commit from before the most recent reset. Without a verified prior revision, local commits ahead of the remote require manual review.

Automatic updates stop before changing files if branches diverged or tracked files have local changes. Rollback also stops when Git is busy, when the destination would overwrite local files including ignored files, or when dependencies, models or database migrations change. Local data remains at its current version. Configure the `origin` remote with non-interactive access if the repository is private.

## Web player controls

- **Fullscreen** — press `F` or select the top-right control.
- **Mute or unmute** — press `M` or select the audio control.
- **Pause or resume live** — press `Space` or use the center button on touch devices. Pause freezes the picture and on-screen information. Resuming, changing channels or returning after leaving the page tunes to the live broadcast.
- **Next episode** — press `N`, or let the current episode finish.
- **Show or hide the on-screen display** — press `I` or move the pointer.

## Portable channel configuration

Copy a channel folder to keep its programming. SimpliTV reads portable configurations from the filesystem and uses SQLite for the index and operational state. Edit programming rules from the admin panel or edit the YAML files directly.

### Manage channels in the admin panel

Open **Admin → Channel Settings → Manage** to configure the channel name and sensitive-content status, default content types and weights, time slots and weekdays, series or movie filters and weights, per-series episode counts and playback rules, franchise names and playback rules, and individual standalone movie weights.

Each save validates and atomically writes the corresponding `channel.yaml`, `series.yaml` or `franchise.yaml`. Exporting the full channel, series or franchise folder preserves those settings.

### `channel.yaml`

SimpliTV creates this file for each channel. Time slots determine what may be selected after the current video finishes.

```yaml
version: 1
name: Channel 1
sensitive_content: false
schedule:
  default:
    - series
    - movies
  default_weights:
    series: 80
    movies: 20
  slots:
    - start: "20:00"
      end: "02:00"
      days:
        - friday
        - saturday
      programming:
        series:
          mode: off
          items: []
        movies:
          mode: only
          franchises:
            - Movies/Harry Potter
          movies:
            - Movies/Akira.mp4
      weights:
        series: 1
        movies: 1
loose_movie_weights:
  Movies/Akira.mp4: 3
```

#### Time slots and days

- The first matching slot takes priority.
- Outside matching slots, SimpliTV uses `schedule.default` and `schedule.default_weights`.
- `days` accepts `monday`, `tuesday`, `wednesday`, `thursday`, `friday`, `saturday` and `sunday`.
- A slot that crosses midnight uses its **start day**. For example, `friday 22:00 -> 02:00` includes Saturday between midnight and 02:00.

#### Time slot programming

Use one mode per content type under `programming`.

- `off` disables the content type for this slot.
- `all` allows all content of that type.
- `only` allows only the selected items.
- `except` allows everything other than the selected items.

For series, `items` lists relative paths such as `Series/JoJo`. For movies, `franchises` lists paths such as `Movies/Harry Potter`, and `movies` lists standalone files such as `Movies/Akira.mp4`.

The following schedule allows only JoJo.

```yaml
programming:
  series:
    mode: only
    items:
      - Series/JoJo
  movies:
    mode: off
    franchises: []
    movies: []
```

This schedule allows all movies and all series other than JoJo.

```yaml
programming:
  series:
    mode: except
    items:
      - Series/JoJo
  movies:
    mode: all
    franchises: []
    movies: []
```

Paths are relative to the channel folder and independent of display names. Legacy `channel.yaml` files that use `series_include`, `series_exclude`, `franchise_include` and `movie_include` are migrated when read.

#### Weights

Weights are relative. They can add up to any value.

- `schedule.default_weights` compares series with movies outside time slots.
- `slots[].weights` compares series with movies within a slot.
- `selection_weight` in `series.yaml` compares one series with other eligible series.
- `selection_weight` in `franchise.yaml` compares one franchise with other movie options.
- `loose_movie_weights` in `channel.yaml` sets weights for individual standalone movies.

`80/20`, `8/2` and `4/1` all express the same ratio. A weight affects selection when at least two candidates compete at that level.

### `series.yaml`

SimpliTV creates this file for each series.

```yaml
version: 1
name: JoJo
episodes_per_airing: 1
start_episode:
  mode: any
playback:
  mode: random
selection_weight: 1
```

- `name` is the portable display name. It survives folder renames.
- `episodes_per_airing` sets how many consecutive episodes air when the series is selected.
- `start_episode.mode` uses `any`, `odd` or `even` to restrict the first episode of a random block or the first airing of a sequential series without history.
- `playback.mode: random` picks a new starting episode according to `start_episode` for each block.
- `playback.mode: sequential` resumes after the last episode aired when the series is selected again. The server tracks progress separately from `series.yaml`.
- `selection_weight` is relative to other eligible series. For example, weights of 3 and 1 produce roughly a 75/25 split.
- Episodes within a block always run in chronological order.

### `franchise.yaml`

Each subfolder of `Movies/` receives this file.

```yaml
version: 1
name: Harry Potter
playback:
  mode: random
selection_weight: 1
```

- `name` is the portable franchise display name.
- `playback.mode: random` chooses any movie in the franchise at random.
- `playback.mode: sequential` picks the next movie after the last one aired in filename and path order. Use prefixes such as `01 -` and `02 -` to specify a fixed order.
- `selection_weight` is relative to other eligible franchises and standalone movies.

### Removed or missing media

Empty series and franchises disappear from lists while their folder, YAML and programming references remain. SimpliTV removes the references when the physical folder disappears. If a selection temporarily matches nothing, the selector first broadens the filter within the permitted content types. If those types are unavailable, it uses other available content to keep the channel on air.

### Defaults for new YAML files

In **Admin → Channel Settings → YAML defaults**, expand **Channels**, **Series** or **Franchises**. You can choose settings such as the playback order for series and movie franchises. Save each section separately. **Use factory defaults** loads the original values into the form for review and saving.

SimpliTV stores defaults per installation in SQLite and applies them when it generates a missing YAML file. Existing and imported files keep their settings. The scanner uses the folder name and sets the format version. Programming references and individual movie weights use paths relative to each channel.

Edit time slots and standalone movie weights on the individual channel because both depend on its schedule and library. A newly generated `channel.yaml` starts with both sections empty.

#### Add a YAML option

1. Declare the field in its model in [app/services/media_config.py](app/services/media_config.py), including the type, validation and a backwards-compatible default via `Field(default=...)` or `Field(default_factory=...)`. Set the English `title` and optional `description` and associate catalog keys through `x-i18n-title` and `x-i18n-description` in `json_schema_extra`.
2. Extend the corresponding `Literal` or `Enum` to add a choice. The editor reads choices from the Pydantic JSON Schema and can show the value itself. Add a message key to `mediaDefaultLabels` in [app/static/js/admin.js](app/static/js/admin.js) if the value needs a translated label.
3. Mark fields generated at the YAML root with `json_schema_extra={"x-generated": True}`. Set the value in the model or the corresponding `default_*_config` function. The panel and API exclude generated fields from reusable defaults.
4. Mark folder-specific scheduling, catalog and path fields with `json_schema_extra={"x-local-only": True}`, including nested fields. The default editor and validator apply this exclusion. Each folder's YAML can still use the field.
5. Connect the option to the behavior it controls. Verify that it appears in the appropriate editor and in new YAML, and that existing values are preserved. Reusable options appear automatically in the defaults editor and use the factory value in installations that already store defaults. Complex structures without a dedicated control can be edited as JSON.

## System languages

English is the installation default, including after an upgrade without a saved language. Open **Admin → Preferences → Languages** to switch between **English** and **Español**. Saving applies the language to everyone using the installation. Open pages update their interface while they remain open, including while a video is playing. The browser or operating system can refresh an installed app's manifest metadata on its own schedule.

### Install or share a language pack

1. Choose a language tag such as `fr` or `pt-BR`. Give the JSON file that exact name, for example `fr.json`.
2. Use the following example or copy [the English catalog](app/locales/en.json). Set `code` to the language tag, `name` to its name as speakers write it, and `direction` to `ltr` or `rtl`.
3. Save the file as UTF-8 in `languages/` at the repository root, or in the directory set by `LANGUAGE_PACK_DIR`. Create the directory if necessary. To replace a pack, write it under a temporary extension in the same directory and rename it to the final JSON filename once the write is complete.
4. Open **Admin → Preferences → Languages** and wait for the list to refresh. Select the new pack and save. SimpliTV discovers additions, edits and removals while running. A visible Preferences page normally sees changes within a few seconds. Share the JSON file so other operators can install it the same way.

```json
{
  "version": 1,
  "code": "fr",
  "name": "Français",
  "direction": "ltr",
  "messages": {
    "language.heading": "Langues",
    "language.label": "Langue du système",
    "language.save": "Enregistrer la langue",
    "ui.sign_in": "Se connecter",
    "ui.sign_in_name": "Connexion — {name}"
  }
}
```

Use existing message keys and keep named placeholders such as `{name}` in the translation. A plural message is an object with an `other` form and any additional forms the language needs. Preserve the placeholders used by the corresponding English form. Missing keys fall back to English. Packs are plain-text JSON up to 512 KiB. Duplicate JSON keys, unknown message keys, invalid placeholders and attempts to replace the built-in languages are rejected. The server logs the reason for an invalid local pack. A failed replacement keeps the previous valid copy while it remains available in memory. If the active pack is removed, the interface falls back to English until that pack returns or an administrator selects a different language.

When adding a string to the application, add the same stable message key to [both built-in catalogs](app/locales). Use a complete message with named values, and use plural forms for count-dependent text. Bind UI text so open pages can render it again when the language changes. Use the current locale for number and date formatting.

## Library optimization

The admin panel includes a storage optimizer based on the current files.

- **Analyze library** scans files and inspects them with `ffprobe`. The scan writes no SQLite flags or media metadata.
- The default profile uses **HEVC/H.265**, **CRF 24**, the `medium` preset and a maximum resolution of **1920×1080**. It never upscales.
- SimpliTV processes files when analysis predicts meaningful savings. Efficient HEVC files keep their existing encoding.
- SimpliTV skips `.webm` and `.avi` to preserve their path and container.
- Each conversion writes a temporary `*.optimizing.*` file ignored by the scanner and watcher. It checks that the file is neither airing nor scheduled next before encoding.
- FFprobe validates duration, maximum resolution and the HEVC codec. Optimization also needs at least 8% actual savings by default.
- After validation, `os.replace()` replaces the original. A failed or interrupted job leaves the original intact.
- Jobs and analysis are held in memory. Analyze again after restarting to see which files still qualify.

Administrative API endpoints:

```text
POST /api/admin/library/optimization/analyze
GET  /api/admin/library/optimization/analysis
POST /api/admin/library/optimization
GET  /api/admin/library/optimization/{job_id}
```

## MP4 compatibility conversion

The admin panel can convert the library to a consistent playback format independently of HEVC optimization.

- Target format is **MP4, H.264 video, AAC or MP3 audio, and `mov_text` subtitles**.
- FFmpeg remuxes compatible H.264 video and audio without recoding those streams. It transcodes incompatible streams to H.264 or AAC.
- Text subtitles such as SRT, ASS, SSA and WebVTT are converted to `mov_text`.
- If a file has image subtitles that cannot be migrated safely, the original is retained.
- The conversion writes a temporary `*.converting.mp4` file and validates it with FFprobe before replacing the original.
- Files currently airing or scheduled next are skipped.
- SimpliTV rescans the library afterward to update paths for files converted to `.mp4`.

MP4 compatibility conversion and storage optimization run one at a time.

## Automated tests

```bash
source .venv/bin/activate
pytest -v
```