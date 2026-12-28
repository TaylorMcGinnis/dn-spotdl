from __future__ import annotations

import json
from pathlib import Path

try:
    from droppedneedle_plugin import (
        DownloadFailure,
        DownloadMaterialization,
        DownloadTaskStatus,
        PluginSearchResult,
        TaskHandle,
    )
except ImportError:
    pass


class Spotdl:
    def __init__(self, ctx):
        self.ctx = ctx

    @property
    def _base_url(self) -> str:
        return (self.ctx.settings.get("sidecar_url") or "http://spotdl-sidecar:5000").rstrip("/")

    @property
    def _downloads_dir(self) -> Path:
        val = self.ctx.settings.get("downloads_dir", "").strip()
        if val:
            return Path(val)
        return self.ctx.data_dir / "downloads"

    @property
    def client_name(self) -> str:
        return "plugin:spotdl"

    @property
    def indexer_name(self) -> str:
        return "plugin:spotdl"

    @property
    def downloads_folder(self) -> str:
        return str(self._downloads_dir)

    def is_configured(self) -> bool:
        return bool(self.ctx.settings.get("sidecar_url"))

    async def health_check(self) -> None:
        resp = await self.ctx.http.get(f"{self._base_url}/health")
        data = resp.json()
        if "errors" in data:
            raise RuntimeError(f"Sidecar unhealthy: {data['errors']}")

    # ── Indexer ──────────────────────────────────────────────────────

    async def search_album(
        self,
        artist_name: str,
        album_title: str,
        year: int | None = None,
        track_count: int | None = None,
        *,
        release_group_mbid: str | None = None,
        timeout: float = 30.0,
    ) -> list:
        max_results = int(self.ctx.settings.get("max_results") or 5)
        body = json.dumps({
            "artist_name": artist_name,
            "album_title": album_title,
            "year": year,
            "track_count": track_count,
            "max_results": max_results,
        })

        resp = await self.ctx.http.post(
            f"{self._base_url}/search/album",
            headers={"Content-Type": "application/json"},
            content=body.encode() if isinstance(body, str) else body,
        )
        items = resp.json()
        if not isinstance(items, list):
            return []

        quality = self.ctx.settings.get("quality_tier", "mp3_320")
        return [
            PluginSearchResult(
                title=item["title"],
                size_bytes=item.get("size_bytes", 0),
                score=item["score"],
                quality_tier=quality,
                files=[],
                payload=item["payload"],
            )
            for item in items
        ]

    async def search_track(
        self,
        artist_name: str,
        track_title: str,
        album_title: str | None = None,
        duration_seconds: float | None = None,
        *,
        timeout: float = 30.0,
    ) -> list:
        max_results = int(self.ctx.settings.get("max_results") or 5)
        body = json.dumps({
            "artist_name": artist_name,
            "track_title": track_title,
            "album_title": album_title,
            "duration_seconds": duration_seconds,
            "max_results": max_results,
        })

        resp = await self.ctx.http.post(
            f"{self._base_url}/search/track",
            headers={"Content-Type": "application/json"},
            content=body.encode() if isinstance(body, str) else body,
        )
        items = resp.json()
        if not isinstance(items, list):
            return []

        quality = self.ctx.settings.get("quality_tier", "mp3_320")
        return [
            PluginSearchResult(
                title=item["title"],
                size_bytes=item.get("size_bytes", 0),
                score=item["score"],
                quality_tier=quality,
                files=[],
                payload=item["payload"],
            )
            for item in items
        ]

    # ── Download client ──────────────────────────────────────────────

    async def enqueue(self, request) -> TaskHandle:
        payload = json.loads(request.payload)
        url = payload.get("track_url") or payload.get("album_url")
        if not url:
            raise DownloadFailure("No Spotify URL in payload", fault="source")

        body = json.dumps({"url": url, "task_id": request.task_id})
        resp = await self.ctx.http.post(
            f"{self._base_url}/download",
            headers={"Content-Type": "application/json"},
            content=body.encode() if isinstance(body, str) else body,
        )
        data = resp.json()
        task_id = data["task_id"]

        return TaskHandle(
            job_name=f"spotdl-{task_id}",
            plugin_token=task_id,
        )

    async def get_status(self, handle: TaskHandle) -> DownloadTaskStatus:
        task_id = handle.plugin_token
        resp = await self.ctx.http.get(f"{self._base_url}/status/{task_id}")
        data = resp.json()
        status = data.get("status", "failed")
        if status == "queued":
            status = "downloading"
        elif status not in ("downloading", "completed", "failed"):
            status = "failed"
        return DownloadTaskStatus(status=status)

    async def inspect_materialization(self, handle: TaskHandle) -> DownloadMaterialization:
        task_id = handle.plugin_token
        resp = await self.ctx.http.get(f"{self._base_url}/files/{task_id}")
        data = resp.json()

        raw_files = data.get("files", [])
        existing = [f for f in raw_files if Path(f).is_file()]
        job_dir = self._downloads_dir / task_id

        if not existing:
            return DownloadMaterialization(
                state="missing",
                workspace_path=str(job_dir),
                file_paths=[],
            )

        return DownloadMaterialization(
            state="completed",
            workspace_path=str(job_dir),
            file_paths=existing,
        )

    async def list_completed_files(self, handle: TaskHandle) -> list[str]:
        mat = await self.inspect_materialization(handle)
        return mat.file_paths

    async def discard_client_artifacts(self, handle: TaskHandle) -> None:
        task_id = handle.plugin_token
        await self.ctx.http.delete(f"{self._base_url}/cleanup/{task_id}")

    async def abort(self, handle: TaskHandle) -> None:
        task_id = handle.plugin_token
        await self.ctx.http.delete(f"{self._base_url}/download/{task_id}")

    async def get_file_path(
        self, handle: TaskHandle, remote_filename: str, size: int | None = None
    ) -> str | None:
        return None

    def diagnose_downloads_mount(self) -> str | None:
        return None
