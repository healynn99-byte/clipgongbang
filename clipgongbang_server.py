from __future__ import annotations

import os
import re
import importlib.util
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
from starlette.background import BackgroundTask

app = FastAPI(title="Clipgongbang yt-dlp bridge", version="1.0.0")

# In production, set CLIP_ALLOWED_ORIGINS to the exact origin hosting your HTML.
origins = [
    x.strip()
    for x in os.getenv(
        "CLIP_ALLOWED_ORIGINS",
        "http://127.0.0.1:5500,http://localhost:5500"
    ).split(",")
    if x.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["POST", "GET"],
    allow_headers=["Content-Type"],
)


class VideoRequest(BaseModel):
    url: HttpUrl


def checked_url(raw: str) -> str:
    u = urlparse(raw)
    host = (u.hostname or "").lower()
    allowed = host in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "music.youtube.com",
    }
    if u.scheme != "https" or not allowed:
        raise HTTPException(
            400,
            "유튜브 영상 주소(https://youtube.com 또는 youtu.be)만 지원해요."
        )
    if u.path == "/playlist" or "list=" in u.query:
        raise HTTPException(400, "재생목록이 아닌 단일 영상 링크를 입력해 주세요.")
    return raw


def ydl_options(*, download: bool = False, outtmpl: str | None = None):
    opts = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "file_access_retries": 2,
        "max_filesize": 500 * 1024 * 1024,
        "restrictfilenames": True,
        "extractor_args": {
            "youtube": ["player_client=default,-android_sdkless"]
        },
    }

    # Chrome-like TLS impersonation requires curl-cffi.
    if importlib.util.find_spec("curl_cffi") is not None:
        opts["impersonate"] = "chrome"

    # Optional Netscape-format cookies.txt uploaded as a Render Secret File.
    cookies_file = os.getenv("YOUTUBE_COOKIES_FILE", "").strip()
    if cookies_file:
        if not Path(cookies_file).is_file():
            raise RuntimeError(
                "YOUTUBE_COOKIES_FILE 경로에 쿠키 파일이 없어요. "
                "Render Secret File 경로를 확인해 주세요."
            )
        opts["cookiefile"] = cookies_file

    if download:
        opts.update({
            "format": "best[ext=mp4][height<=1080]/best[height<=1080]/best",
            "outtmpl": outtmpl,
            "merge_output_format": "mp4",
        })
    return opts


# Main page: open the existing HTML file at the service root URL.
@app.get("/", include_in_schema=False)
def home():
    html_file = Path(__file__).resolve().parent / "clipgongbang_ytdlp.html"
    if not html_file.is_file():
        raise HTTPException(
            500,
            "메인 HTML 파일을 찾지 못했어요. "
            "clipgongbang_ytdlp.html 파일이 서버 파일과 같은 폴더에 있는지 확인해 주세요."
        )
    return FileResponse(html_file, media_type="text/html; charset=utf-8")


@app.post("/api/youtube/info")
def youtube_info(req: VideoRequest):
    url = checked_url(str(req.url))
    try:
        with yt_dlp.YoutubeDL(ydl_options()) as ydl:
            info = ydl.extract_info(url, download=False)
        return {
            "id": info.get("id"),
            "title": info.get("title") or "YouTube video",
            "uploader": info.get("uploader") or info.get("channel") or "",
            "thumbnail": info.get("thumbnail") or "",
            "duration": info.get("duration") or 0,
            "webpage_url": info.get("webpage_url") or url,
        }
    except Exception as e:
        detail = str(e)
        if "confirm you're not a bot" in detail.lower():
            message = (
                "유튜브가 Render 서버의 접속을 봇 확인 단계에서 차단했어요. "
                "yt-dlp 설정을 적용했지만 서버 IP 또는 추가 인증 문제일 수 있어요."
            )
        else:
            message = f"영상 정보를 가져오지 못했어요: {detail[:240]}"
        raise HTTPException(502, message)


@app.post("/api/youtube/download")
def youtube_download(req: VideoRequest):
    url = checked_url(str(req.url))
    tmp = tempfile.TemporaryDirectory(prefix="clipgongbang_")
    try:
        template = str(Path(tmp.name) / "source.%(ext)s")
        with yt_dlp.YoutubeDL(
            ydl_options(download=True, outtmpl=template)
        ) as ydl:
            info = ydl.extract_info(url, download=True)

        candidates = [
            p for p in Path(tmp.name).iterdir()
            if p.is_file() and p.suffix.lower() in {".mp4", ".mkv", ".webm"}
        ]
        if not candidates:
            raise RuntimeError(
                "다운로드 결과 파일을 찾지 못했어요. ffmpeg 설치 여부를 확인해 주세요."
            )

        file_path = max(candidates, key=lambda p: p.stat().st_size)
        safe_name = (
            re.sub(r'[\\/:*?"<>|]+', "_", info.get("title") or "youtube-video")[:80]
            + file_path.suffix
        )
        return FileResponse(
            file_path,
            media_type=(
                "video/mp4"
                if file_path.suffix.lower() == ".mp4"
                else "application/octet-stream"
            ),
            filename=safe_name,
            background=BackgroundTask(tmp.cleanup),
        )
    except Exception as e:
        tmp.cleanup()
        detail = str(e)
        if "confirm you're not a bot" in detail.lower():
            message = (
                "유튜브가 Render 서버의 접속을 봇 확인 단계에서 차단했어요. "
                "플레이어 설정과 브라우저 호환 옵션을 적용했지만, "
                "서버 IP 차단 또는 추가 인증이 원인일 수 있어요."
            )
        elif "ffmpeg" in detail.lower():
            message = (
                "영상 다운로드 중 FFmpeg가 필요하다는 오류가 발생했어요. "
                "Render 환경에 FFmpeg가 설치되어 있는지 확인해 주세요."
            )
        else:
            message = f"영상 다운로드 실패: {detail[:240]}"
        raise HTTPException(502, message)


@app.get("/health")
def health():
    return {"ok": True, "service": "clipgongbang-ytdlp"}


@app.get("/api/youtube/search")
def youtube_search(q: str, days: int = 30, order: str = "viewCount"):
    import requests
    from datetime import datetime, timedelta, timezone

    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise HTTPException(
            503,
            "서버 환경변수 YOUTUBE_API_KEY가 설정되지 않았어요."
        )
    if days not in (7, 30, 90, 365):
        raise HTTPException(400, "지원하지 않는 검색 기간이에요.")

    published = (
        (datetime.now(timezone.utc) - timedelta(days=days))
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )

    try:
        r = requests.get(
            "https://www.googleapis.com/youtube/v3/search",
            params={
                "part": "snippet",
                "type": "video",
                "q": q,
                "publishedAfter": published,
                "order": "viewCount",
                "maxResults": 50,
                "videoLicense": "creativeCommon",
                "key": key,
            },
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()

        ids = ",".join(
            x["id"]["videoId"]
            for x in data.get("items", [])
        )
        if not ids:
            return {"items": []}

        st = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={
                "part": "snippet,statistics,contentDetails",
                "id": ids,
                "key": key,
            },
            timeout=20,
        )
        st.raise_for_status()

        out = []
        for v in st.json().get("items", []):
            sn = v.get("snippet", {})
            thumbs = sn.get("thumbnails", {})
            thumb = (
                thumbs.get("high")
                or thumbs.get("medium")
                or thumbs.get("default")
                or {}
            ).get("url", "")

            out.append({
                "id": v["id"],
                "title": sn.get("title", ""),
                "channel": sn.get("channelTitle", ""),
                "thumbnail": thumb,
                "views": int(v.get("statistics", {}).get("viewCount", 0)),
                "url": "https://www.youtube.com/watch?v=" + v["id"],
                "publishedAt": sn.get("publishedAt"),
                "license": sn.get("license", ""),
            })

        out.sort(key=lambda x: x["views"], reverse=True)
        return {"items": out}

    except requests.RequestException as e:
        raise HTTPException(
            502,
            f"YouTube API 요청 실패: {str(e)[:180]}"
        )
