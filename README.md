# dn-zotify

A [DroppedNeedle](https://github.com/DroppedNeedle/DroppedNeedle) plugin + sidecar that downloads music from Spotify via [zotify](https://github.com/Googolplexed0/zotify).

**Architecture:** A lightweight DroppedNeedle plugin forwards search and download requests to a separate Docker container (the sidecar) that runs zotify. DroppedNeedle installs the plugin from this repo; the sidecar runs alongside it on your Docker network.

## NAS Setup

### Step 1: Get Spotify API credentials

1. Go to https://developer.spotify.com/dashboard
2. Create a new app (name doesn't matter, any redirect URI is fine)
3. Copy the **Client ID** and **Client Secret**

These are free and used only for searching the catalog — downloading uses zotify's own auth.

### Step 2: Clone this repo on your NAS

```bash
cd /volume1/docker   # or wherever you keep compose projects
git clone https://github.com/YOUR_USER/dn-zotify.git
cd dn-zotify
```

### Step 3: Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in your Spotify Client ID and Secret. Set quality/format if you want something other than the defaults.

### Step 4: Connect to your DroppedNeedle network

Find the Docker network your DroppedNeedle container uses:

```bash
docker inspect droppedneedle --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}'
```

If it's not called `droppedneedle`, edit `docker-compose.yml` and change the network name under `networks:` → `droppedneedle:` → `external: true`. Or if DroppedNeedle uses the default bridge, change to:

```yaml
networks:
  droppedneedle:
    name: bridge
    external: true
```

### Step 5: Set up the shared download volume

The sidecar downloads files to `/data/downloads/`. DroppedNeedle needs to read these files to import them. You need to mount the same storage in both containers.

**Option A — Named volume (simplest):**

Add this volume to your DroppedNeedle container's compose:

```yaml
volumes:
  - zotify-downloads:/data/downloads/zotify
```

And declare the external volume:

```yaml
volumes:
  zotify-downloads:
    external: true
```

**Option B — Bind mount (if you want files on a specific NAS path):**

Change both compose files to use a bind mount instead:

```yaml
# In sidecar's docker-compose.yml
volumes:
  - /volume1/music/zotify-downloads:/data/downloads

# In DroppedNeedle's compose
volumes:
  - /volume1/music/zotify-downloads:/data/downloads/zotify
```

### Step 6: Build and start the sidecar

```bash
docker compose up -d --build
```

Verify it's running:

```bash
docker logs zotify-sidecar
```

Check the health endpoint:

```bash
curl http://localhost:5000/health
```

### Step 7: Authenticate zotify

This is a one-time step. Run zotify interactively inside the sidecar:

```bash
docker exec -it zotify-sidecar zotify --config-location /data/zotify-config --username YOUR_SPOTIFY_EMAIL
```

It will prompt for your password and store the session in the persistent config volume. The session lasts until you log out or change your password.

**Note:** A Premium account gets 320kbps; a free account is limited to 128/160kbps.

### Step 8: Install the plugin in DroppedNeedle

1. Open DroppedNeedle → **Settings → Plugins**
2. Paste this repo's GitHub URL and click Install
3. Enable the plugin
4. Set **Sidecar URL** to `http://zotify-sidecar:5000` (the container name on the shared Docker network)
5. Save

### Step 9: Order sources

Go to **Settings → Sources** and drag **Zotify (Spotify)** to where you want it in priority. Typically below torrent/soulseek sources (which are lossless) and above YouTube fallback.

## How it works

1. DroppedNeedle has a wanted album/track (from Wanted list, missing tracks, or followed artists)
2. It calls the plugin's indexer with artist + title
3. The plugin forwards the search to the sidecar → Spotify Web API
4. Scored results come back; high-confidence ones download automatically
5. The sidecar runs zotify to download the matched Spotify URL
6. Files land in the shared volume; DroppedNeedle imports them

## Updating

```bash
cd dn-zotify
git pull
docker compose up -d --build
```

The plugin auto-updates from GitHub through DroppedNeedle's plugin manager.

## Troubleshooting

**Sidecar health check fails:**
```bash
curl http://localhost:5000/health
docker logs zotify-sidecar
```

**Downloads fail with "Failed fetching audio key":**
Zotify is being rate-limited. Set `DOWNLOAD_QUALITY=high` in `.env` or add `BULK_WAIT_TIME=30` to zotify's config.

**DroppedNeedle can't reach sidecar:**
Check both containers are on the same Docker network:
```bash
docker network inspect droppedneedle
```

**Files downloaded but DroppedNeedle can't import:**
The shared volume isn't mounted correctly. Check both containers see the same files:
```bash
docker exec zotify-sidecar ls /data/downloads/
docker exec droppedneedle ls /data/downloads/zotify/
```

**Zotify session expired:**
Re-run step 7 to authenticate again.
