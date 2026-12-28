from __future__ import annotations

import asyncio
import base64
import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="zotify-sidecar")

DOWNLOADS_DIR = Path("/data/downloads")
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

_token: str | None = None
_token_expires: float = 0
_tasks: dict[str, dict] = {}
_procs: dict[str, asyncio.subprocess.Process] = {}
_download_queue: asyncio.Queue | None = None


# ── Models ───────────────────────────────────────────────────────────

class SearchAlbumRequest(BaseModel):
    artist_name: str
    album_title: str
    year: Optional[int] = None
    track_count: Optional[int] = None
    max_results: int = 5

class SearchTrackRequest(BaseModel):
    artist_name: str
    track_title: str
    album_title: Optional[str] = None
    duration_seconds: Optional[float] = None
    max_results: int = 5

class DownloadRequest(BaseModel):
    url: str
    task_id: Optional[str] = None

class SearchResult(BaseModel):
    title: str
    spotify_url: str
    spotify_id: str
    score: float
    track_count: int = 0
    size_bytes: int = 0
    payload: str


# ── Spotify auth ─────────────────────────────────────────────────────

import os

SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
ZOTIFY_CONFIG_DIR = os.environ.get("ZOTIFY_CONFIG_DIR", "")
DOWNLOAD_QUALITY = os.environ.get("DOWNLOAD_QUALITY", "very_high")
DOWNLOAD_FORMAT = os.environ.get("DOWNLOAD_FORMAT", "copy")
BULK_WAIT_TIME = os.environ.get("BULK_WAIT_TIME", "30")
DOWNLOAD_RATE_LIMIT = os.environ.get("DOWNLOAD_RATE_LIMIT", "160000")


@app.on_event("startup")
async def _start_queue_worker():
    global _download_queue
    _download_queue = asyncio.Queue()
    asyncio.create_task(_queue_worker())


async def _queue_worker():
    while True:
        task_id, url, task_dir = await _download_queue.get()
        try:
            await _run_download(task_id, url, task_dir)
        except Exception as exc:
            _tasks[task_id]["status"] = "failed"
            _tasks[task_id]["error"] = str(exc)
        finally:
            _procs.pop(task_id, None)
            _download_queue.task_done()


async def _run_download(task_id: str, url: str, task_dir: str) -> None:
    _tasks[task_id]["status"] = "downloading"
    cmd = _build_zotify_cmd(url, task_dir)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _procs[task_id] = proc
    stdout, stderr = await proc.communicate()
    audio = _find_audio_files(Path(task_dir))

    if proc.returncode != 0 and not audio:
        _tasks[task_id]["status"] = "failed"
        _tasks[task_id]["error"] = stderr.decode(errors="replace")[:500]
    else:
        _tasks[task_id]["status"] = "completed"
        _tasks[task_id]["files"] = [str(f) for f in audio]


async def get_spotify_token() -> str:
    global _token, _token_expires
    now = time.time()
    if _token and now < _token_expires - 60:
        return _token

    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        raise HTTPException(500, "SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET not set")

    creds = base64.b64encode(
        f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()
    ).decode()

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://accounts.spotify.com/api/token",
            headers={
                "Authorization": f"Basic {creds}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials"},
        )
    data = resp.json()
    if "access_token" not in data:
        error = data.get("error_description", data.get("error", "unknown"))
        raise HTTPException(500, f"Spotify auth failed: {error}")

    _token = data["access_token"]
    _token_expires = now + data.get("expires_in", 3600)
    return _token


async def spotify_get(path: str, params: dict | None = None) -> dict:
    token = await get_spotify_token()
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"https://api.spotify.com/v1/{path}",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
    return resp.json()


# ── Health ───────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    errors = []
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        errors.append("SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET not set")
    if not shutil.which("zotify"):
        errors.append("zotify not found on PATH")
    if not shutil.which("ffmpeg"):
        errors.append("ffmpeg not found on PATH")
    if errors:
        raise HTTPException(503, {"errors": errors})
    try:
        await get_spotify_token()
    except HTTPException as e:
        errors.append(str(e.detail))
    if errors:
        raise HTTPException(503, {"errors": errors})
    return {"status": "ok"}


# ── Search ───────────────────────────────────────────────────────────

@app.post("/search/album")
async def search_album(req: SearchAlbumRequest) -> list[SearchResult]:
    query = f"artist:{req.artist_name} album:{req.album_title}"
    if req.year:
        query += f" year:{req.year}"

    data = await spotify_get("search", {"q": query, "type": "album", "limit": req.max_results * 2})
    albums = data.get("albums", {}).get("items", [])
    if not albums:
        return []

    scored = []
    for album in albums:
        artists = ", ".join(a["name"] for a in album.get("artists", []))
        name = album.get("name", "")
        total = album.get("total_tracks", 0)
        score = _score_album(req.artist_name, req.album_title, artists, name, req.track_count, total)
        if score >= 0.4:
            scored.append((score, album))

    scored.sort(key=lambda x: x[0], reverse=True)
    scored = scored[:req.max_results]

    results = []
    for score, album in scored:
        album_id = album["id"]
        artists = ", ".join(a["name"] for a in album.get("artists", []))
        name = album.get("name", "")

        tracks_data = await spotify_get(f"albums/{album_id}/tracks", {"limit": 50})
        tracks = tracks_data.get("items", [])
        track_ids = [t["id"] for t in tracks]
        avg_dur = sum(t.get("duration_ms", 200000) for t in tracks) / max(len(tracks), 1)
        est_size = int(len(tracks) * avg_dur / 1000 * 20000)

        payload = json.dumps({
            "album_id": album_id,
            "album_url": f"https://open.spotify.com/album/{album_id}",
            "track_ids": track_ids,
            "track_count": len(tracks),
        })

        results.append(SearchResult(
            title=f"{artists} - {name} ({len(tracks)} tracks)",
            spotify_url=f"https://open.spotify.com/album/{album_id}",
            spotify_id=album_id,
            score=score,
            track_count=len(tracks),
            size_bytes=est_size,
            payload=payload,
        ))

    return results


@app.post("/search/track")
async def search_track(req: SearchTrackRequest) -> list[SearchResult]:
    query = f"artist:{req.artist_name} track:{req.track_title}"
    if req.album_title:
        query += f" album:{req.album_title}"

    data = await spotify_get("search", {"q": query, "type": "track", "limit": req.max_results})
    tracks = data.get("tracks", {}).get("items", [])
    if not tracks:
        return []

    results = []
    for track in tracks:
        track_id = track["id"]
        artists = ", ".join(a["name"] for a in track.get("artists", []))
        name = track.get("name", "")
        dur_ms = track.get("duration_ms", 200000)

        score = _score_track(
            req.artist_name, req.track_title, artists, name,
            req.duration_seconds, dur_ms / 1000,
        )
        if score < 0.4:
            continue

        album = track.get("album", {})
        album_id = album.get("id", "")

        payload = json.dumps({
            "album_id": album_id,
            "album_url": f"https://open.spotify.com/album/{album_id}" if album_id else "",
            "track_ids": [track_id],
            "track_count": 1,
            "single_track": True,
            "track_url": f"https://open.spotify.com/track/{track_id}",
        })

        results.append(SearchResult(
            title=f"{artists} - {name}",
            spotify_url=f"https://open.spotify.com/track/{track_id}",
            spotify_id=track_id,
            score=score,
            track_count=1,
            size_bytes=int(dur_ms / 1000 * 20000),
            payload=payload,
        ))

    results.sort(key=lambda r: r.score, reverse=True)
    return results[:req.max_results]


# ── Download ─────────────────────────────────────────────────────────

@app.post("/download")
async def start_download(req: DownloadRequest) -> dict:
    task_id = req.task_id or str(uuid.uuid4())
    task_dir = DOWNLOADS_DIR / task_id
    task_dir.mkdir(parents=True, exist_ok=True)

    _tasks[task_id] = {
        "status": "queued",
        "url": req.url,
        "task_dir": str(task_dir),
    }

    await _download_queue.put((task_id, req.url, str(task_dir)))

    return {"task_id": task_id, "status": "queued"}


@app.get("/status/{task_id}")
async def get_status(task_id: str) -> dict:
    if task_id not in _tasks:
        raise HTTPException(404, "unknown task")
    task = _tasks[task_id]
    result = {"task_id": task_id, "status": task["status"]}
    if task["status"] == "completed":
        task_dir = Path(task["task_dir"])
        result["files"] = [str(f) for f in _find_audio_files(task_dir)]
    if "error" in task:
        result["error"] = task["error"]
    return result


@app.get("/files/{task_id}")
async def list_files(task_id: str) -> dict:
    if task_id not in _tasks:
        raise HTTPException(404, "unknown task")
    task_dir = Path(_tasks[task_id]["task_dir"])
    audio = _find_audio_files(task_dir)
    return {"task_id": task_id, "files": [str(f) for f in audio]}


@app.delete("/download/{task_id}")
async def abort_download(task_id: str) -> dict:
    proc = _procs.pop(task_id, None)
    if proc and proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
    if task_id in _tasks:
        _tasks[task_id]["status"] = "failed"
    return {"task_id": task_id, "status": "aborted"}


@app.delete("/cleanup/{task_id}")
async def cleanup(task_id: str) -> dict:
    if task_id in _tasks:
        task_dir = Path(_tasks[task_id]["task_dir"])
        if task_dir.exists():
            shutil.rmtree(task_dir)
        del _tasks[task_id]
    return {"task_id": task_id, "cleaned": True}


# ── Helpers ──────────────────────────────────────────────────────────

def _build_zotify_cmd(url: str, output_dir: str) -> list[str]:
    cmd = ["zotify", url, "--root-path", output_dir, "--skip-existing", "True"]
    if DOWNLOAD_QUALITY:
        cmd.extend(["--download-quality", DOWNLOAD_QUALITY])
    if DOWNLOAD_FORMAT and DOWNLOAD_FORMAT != "copy":
        cmd.extend(["--download-format", DOWNLOAD_FORMAT])
    if ZOTIFY_CONFIG_DIR:
        cmd.extend(["--config-location", ZOTIFY_CONFIG_DIR])
        cmd.extend(["--creds", ZOTIFY_CONFIG_DIR])
        cmd.extend(["--api-creds", ZOTIFY_CONFIG_DIR])
    cmd.extend(["--bulk-wait-time", BULK_WAIT_TIME])
    cmd.extend(["--download-rate-limiter", DOWNLOAD_RATE_LIMIT])
    cmd.extend(["--print-downloads", "False", "--print-errors", "True"])
    return cmd


AUDIO_EXTENSIONS = {".mp3", ".ogg", ".opus", ".m4a", ".flac", ".wav", ".aac"}

def _find_audio_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return sorted(
        f for f in directory.rglob("*")
        if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
    )


import re

def _normalize(s: str) -> str:
    return re.sub(r"[^\w\s]", "", s.lower()).strip()

def _fuzzy_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    a_words = set(a.split())
    b_words = set(b.split())
    if not a_words or not b_words:
        return 0.0
    return len(a_words & b_words) / len(a_words | b_words)

def _score_album(want_artist, want_album, got_artist, got_album, want_tracks, got_tracks):
    score = (
        _fuzzy_ratio(_normalize(want_artist), _normalize(got_artist)) * 0.4
        + _fuzzy_ratio(_normalize(want_album), _normalize(got_album)) * 0.6
    )
    if want_tracks and got_tracks:
        diff = abs(want_tracks - got_tracks)
        if diff == 0:
            score += 0.05
        elif diff > 2:
            score -= 0.1
    return max(0.0, min(1.0, score))

def _score_track(want_artist, want_track, got_artist, got_track, want_dur, got_dur):
    score = (
        _fuzzy_ratio(_normalize(want_artist), _normalize(got_artist)) * 0.4
        + _fuzzy_ratio(_normalize(want_track), _normalize(got_track)) * 0.6
    )
    if want_dur and got_dur:
        diff = abs(want_dur - got_dur)
        if diff < 3:
            score += 0.05
        elif diff > 15:
            score -= 0.1
    return max(0.0, min(1.0, score))
