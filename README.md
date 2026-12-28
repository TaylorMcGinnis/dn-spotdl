# dn-spotdl

A [DroppedNeedle](https://github.com/DroppedNeedle/DroppedNeedle) plugin + sidecar that downloads music from Spotify via [spotdl](https://github.com/spotDL/spotify-downloader) (sources audio from YouTube Music).

**Architecture:** A lightweight DroppedNeedle plugin forwards search and download requests to a separate Docker container (the sidecar) that runs spotdl. DroppedNeedle installs the plugin from this repo; the sidecar runs alongside it on your Docker network.

## Setup

### Step 1: Get Spotify API credentials

1. Go to https://developer.spotify.com/dashboard
2. Create a new app (name doesn't matter, any redirect URI is fine)
3. Copy the **Client ID** and **Client Secret**

These are used for searching the Spotify catalog and for spotdl's metadata matching.

### Step 2: Clone this repo

```bash
git clone https://github.com/TaylorMcGinnis/dn-spotdl.git
cd dn-spotdl
```

### Step 3: Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in your Spotify Client ID and Secret. Defaults:

| Variable | Default | Description |
|---|---|---|
| `DOWNLOAD_FORMAT` | `m4a` | Output format (m4a, mp3, opus, flac) |
| `DOWNLOAD_BITRATE` | `disable` | Bitrate limit (`disable` = best available) |
| `DOWNLOAD_THREADS` | `1` | Concurrent downloads |
| `BULK_WAIT_TIME` | `30` | Seconds between bulk downloads |

### Step 4: Connect to your DroppedNeedle network

Find the Docker network your DroppedNeedle container uses:

```bash
docker inspect droppedneedle --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}'
```

Edit `docker-compose.yml` and set the network name to match.

### Step 5: Set up the shared download volume

The sidecar downloads to a configurable directory (default `/data/downloads`, override with `DOWNLOADS_DIR` env var). DroppedNeedle needs to see the same files at the same path.

Set `DOWNLOADS_DIR` to a path that matches DroppedNeedle's view, and mount the same host directory in both containers. For example, if DN mounts `/downloads` at `/downloads`:

```yaml
# sidecar
environment:
  - DOWNLOADS_DIR=/downloads/spotdl
volumes:
  - /downloads/spotdl:/downloads/spotdl
```

### Step 6: Build and start the sidecar

```bash
docker compose up -d --build
```

Verify it's running:

```bash
docker logs spotdl-sidecar
curl http://localhost:5000/health
```

### Step 7: Install the plugin in DroppedNeedle

1. Open DroppedNeedle -> **Settings -> Plugins**
2. Paste this repo's URL and click Install
3. Enable the plugin
4. Set **Sidecar URL** to `http://spotdl-sidecar:5000`
5. Save

## How it works

1. DroppedNeedle has a wanted album/track
2. It calls the plugin's indexer with artist + title
3. The plugin forwards the search to the sidecar -> Spotify Web API
4. Scored results come back; high-confidence ones download automatically
5. The sidecar runs spotdl to download the matched Spotify URL (audio sourced from YouTube Music)
6. Files land in the shared volume; DroppedNeedle imports them

## Updating

```bash
cd dn-spotdl
git pull
docker compose up -d --build
```

The plugin auto-updates from GitHub through DroppedNeedle's plugin manager.

## Troubleshooting

**Sidecar health check fails:**
```bash
curl http://localhost:5000/health
docker logs spotdl-sidecar
```

**DroppedNeedle can't reach sidecar:**
Check both containers are on the same Docker network:
```bash
docker network inspect <your-network>
```

**Files downloaded but DroppedNeedle can't import:**
The `DOWNLOADS_DIR` path inside the sidecar must match the path DN sees. Check both containers see the same files:
```bash
docker exec spotdl-sidecar ls $DOWNLOADS_DIR
docker exec droppedneedle ls /downloads/spotdl/
```
