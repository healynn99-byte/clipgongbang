from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
from starlette.background import BackgroundTask

app = FastAPI(title="Clipgongbang video bridge", version="1.1.0")

# Same-origin hosting is preferred. Add extra front-end origins in Render:
# CLIP_ALLOWED_ORIGINS=https://your-front-end.example,https://another.example
origins = [
    value.strip()
    for value in os.getenv("CLIP_ALLOWED_ORIGINS", "").split(",")
    if value.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class VideoRequest(BaseModel):
    url: HttpUrl


def checked_url(raw: str) -> str:
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    allowed_hosts = {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "music.youtube.com",
    }
    if parsed.scheme != "https" or host not in allowed_hosts:
        raise HTTPException(
            400,
            "유튜브 영상 주소(https://youtube.com 또는 youtu.be)만 지원해요.",
        )
    if parsed.path.rstrip("/") == "/playlist" or "list" in parse_qs(parsed.query):
        raise HTTPException(400, "재생목록이 아닌 단일 영상 링크를 입력해 주세요.")
    return raw


def youtube_video_id(raw: str) -> str | None:
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()

    if host == "youtu.be":
        candidate = parsed.path.strip("/").split("/")[0]
    else:
        query_id = parse_qs(parsed.query).get("v", [None])[0]
        if query_id:
            candidate = query_id
        else:
            parts = [part for part in parsed.path.split("/") if part]
            candidate = parts[1] if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"} else None

    if candidate and re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
        return candidate
    return None


def youtube_api_video_info(video_id: str) -> dict | None:
    """Get public title/channel/thumbnail through the official YouTube Data API."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        response = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={
                "part": "snippet,contentDetails",
                "id": video_id,
                "key": api_key,
            },
            timeout=15,
        )
        response.raise_for_status()
        items = response.json().get("items", [])
        if not items:
            raise HTTPException(404, "유튜브에서 해당 영상을 찾을 수 없어요.")

        item = items[0]
        snippet = item.get("snippet", {})
        thumbnails = snippet.get("thumbnails", {})
        thumbnail = (
            thumbnails.get("maxres")
            or thumbnails.get("standard")
            or thumbnails.get("high")
            or thumbnails.get("medium")
            or thumbnails.get("default")
            or {}
        ).get("url", f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg")

        # Keep duration numeric for the existing front-end.
        duration_seconds = 0
        duration_text = item.get("contentDetails", {}).get("duration", "")
        match = re.fullmatch(
            r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?",
            duration_text,
        )
        if match:
            days, hours, minutes, seconds = (int(v or 0) for v in match.groups())
            duration_seconds = days * 86400 + hours * 3600 + minutes * 60 + seconds

        return {
            "id": video_id,
            "title": snippet.get("title") or "YouTube video",
            "uploader": snippet.get("channelTitle") or "",
            "thumbnail": thumbnail,
            "duration": duration_seconds,
            "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
            "metadata_source": "youtube_data_api",
        }
    except HTTPException:
        raise
    except requests.RequestException as exc:
        # The caller can still try yt-dlp for metadata if the API is unavailable.
        return None


def ydl_options(*, download: bool = False, outtmpl: str | None = None) -> dict:
    options = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 25,
        "retries": 2,
        "fragment_retries": 2,
        "max_filesize": 500 * 1024 * 1024,
        "restrictfilenames": True,
    }
    if download:
        options.update(
            {
                "format": "best[ext=mp4][height<=1080]/best[height<=1080]/best",
                "outtmpl": outtmpl,
                "merge_output_format": "mp4",
            }
        )
    return options


@app.post("/api/youtube/info")
def youtube_info(req: VideoRequest):
    url = checked_url(str(req.url))
    video_id = youtube_video_id(url)
    if not video_id:
        raise HTTPException(400, "영상 ID를 주소에서 확인할 수 없어요.")

    # Metadata/thumbnail use the official API first. This remains available even
    # when yt-dlp cannot read YouTube watch pages from the hosting server.
    api_info = youtube_api_video_info(video_id)
    if api_info:
        return api_info

    # Fallback for deployments without an API key or when the API is unavailable.
    try:
        with yt_dlp.YoutubeDL(ydl_options()) as ydl:
            info = ydl.extract_info(url, download=False)
        return {
            "id": info.get("id") or video_id,
            "title": info.get("title") or "YouTube video",
            "uploader": info.get("uploader") or info.get("channel") or "",
            "thumbnail": info.get("thumbnail")
            or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration": info.get("duration") or 0,
            "webpage_url": info.get("webpage_url") or url,
            "metadata_source": "yt_dlp",
        }
    except Exception as exc:
        # Last-resort thumbnail fallback; title/channel are intentionally not guessed.
        return {
            "id": video_id,
            "title": "YouTube video",
            "uploader": "",
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration": 0,
            "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
            "metadata_source": "thumbnail_fallback",
            "metadata_notice": (
                "썸네일은 표시할 수 있지만 제목·채널·길이는 확인하지 못했어요. "
                "YOUTUBE_API_KEY 설정을 확인해 주세요."
            ),
        }


@app.post("/api/youtube/download")
def youtube_download(req: VideoRequest):
    url = checked_url(str(req.url))
    tmp = tempfile.TemporaryDirectory(prefix="clipgongbang_")
    try:
        template = str(Path(tmp.name) / "source.%(ext)s")
        with yt_dlp.YoutubeDL(ydl_options(download=True, outtmpl=template)) as ydl:
            info = ydl.extract_info(url, download=True)

        candidates = [
            path
            for path in Path(tmp.name).iterdir()
            if path.is_file()
            and path.suffix.lower() in {".mp4", ".mkv", ".webm"}
        ]
        if not candidates:
            raise RuntimeError(
                "다운로드 결과 파일을 찾지 못했어요. 서버의 ffmpeg 설치 여부를 확인해 주세요."
            )

        file_path = max(candidates, key=lambda path: path.stat().st_size)
        title = info.get("title") or "youtube-video"
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", title).strip(" ._")[:80]
        safe_name = (safe_stem or "youtube-video") + file_path.suffix.lower()

        media_type = (
            "video/mp4"
            if file_path.suffix.lower() == ".mp4"
            else "video/webm"
            if file_path.suffix.lower() == ".webm"
            else "application/octet-stream"
        )
        return FileResponse(
            file_path,
            media_type=media_type,
            filename=safe_name,
            background=BackgroundTask(tmp.cleanup),
        )
    except Exception as exc:
        tmp.cleanup()
        message = str(exc)
        if "Sign in to confirm" in message or "not a bot" in message.lower():
            message = (
                "유튜브가 호스팅 서버의 영상 접근을 봇 확인으로 차단했어요. "
                "썸네일·정보는 YouTube Data API로 표시할 수 있지만, "
                "이 서버에서 해당 영상 파일을 다운로드할 수는 없어요."
            )
        raise HTTPException(502, f"영상 다운로드 실패: {message[:240]}")


@app.get("/api/youtube/search")
def youtube_search(q: str, days: int = 30, order: str = "viewCount"):
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            503,
            "서버 환경변수 YOUTUBE_API_KEY가 설정되지 않았어요.",
        )
    if days not in (7, 30, 90, 365):
        raise HTTPException(400, "지원하지 않는 검색 기간이에요.")
    if order not in ("viewCount", "date", "relevance"):
        raise HTTPException(400, "지원하지 않는 정렬 방식이에요.")
    if not q.strip():
        raise HTTPException(400, "검색어를 입력해 주세요.")

    from datetime import datetime, timedelta, timezone

    published_after = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).isoformat(timespec="seconds").replace("+00:00", "Z")

    try:
        search_response = requests.get(
            "https://www.googleapis.com/youtube/v3/search",
            params={
                "part": "snippet",
                "type": "video",
                "q": q.strip(),
                "publishedAfter": published_after,
                "order": order,
                "maxResults": 50,
                "videoLicense": "creativeCommon",
                "key": api_key,
            },
            timeout=20,
        )
        search_response.raise_for_status()
        search_items = search_response.json().get("items", [])
        ids = ",".join(
            item["id"]["videoId"]
            for item in search_items
            if item.get("id", {}).get("videoId")
        )
        if not ids:
            return {"items": []}

        details_response = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={
                "part": "snippet,statistics,contentDetails",
                "id": ids,
                "key": api_key,
            },
            timeout=20,
        )
        details_response.raise_for_status()

        output = []
        for video in details_response.json().get("items", []):
            snippet = video.get("snippet", {})
            thumbnails = snippet.get("thumbnails", {})
            thumbnail = (
                thumbnails.get("maxres")
                or thumbnails.get("standard")
                or thumbnails.get("high")
                or thumbnails.get("medium")
                or thumbnails.get("default")
                or {}
            ).get("url", "")
            video_id = video["id"]
            output.append(
                {
                    "id": video_id,
                    "title": snippet.get("title", ""),
                    "channel": snippet.get("channelTitle", ""),
                    "thumbnail": thumbnail
                    or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                    "views": int(
                        video.get("statistics", {}).get("viewCount", 0)
                    ),
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "publishedAt": snippet.get("publishedAt"),
                    "license": snippet.get("license", ""),
                }
            )

        if order == "viewCount":
            output.sort(key=lambda item: item["views"], reverse=True)
        return {"items": output}
    except requests.RequestException as exc:
        raise HTTPException(502, f"YouTube API 요청 실패: {str(exc)[:180]}")


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": "clipgongbang-video",
        "youtube_api_configured": bool(os.getenv("YOUTUBE_API_KEY", "").strip()),
    }


@app.get("/")
def home():
    html_file = Path(__file__).with_name("clipgongbang_ytdlp.html")
    if not html_file.is_file():
        raise HTTPException(
            404,
            "clipgongbang_ytdlp.html 파일을 서버와 같은 폴더에 올려 주세요.",
        )
    return FileResponse(html_file, media_type="text/html")
