"""
使用 yt-dlp 下载视频到本地目录。

示例：
  python scripts/download_video.py --url "https://www.youtube.com/watch?v=..." --out "data/"
"""

import argparse
import os
from typing import Optional

from loguru import logger
from yt_dlp import YoutubeDL


def download(url: str, out_dir: str, filename: Optional[str]) -> str:
    os.makedirs(out_dir, exist_ok=True)
    outtmpl = os.path.join(out_dir, "%(title)s.%(ext)s")
    if filename:
        outtmpl = os.path.join(out_dir, filename)

    ydl_opts = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }

    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
        return path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True, help="视频链接")
    parser.add_argument("--out", required=True, help="输出目录，例如 data/")
    parser.add_argument("--filename", default=None, help="可选：自定义文件名模板或固定名")
    args = parser.parse_args()

    logger.info("开始下载: {}", args.url)
    saved_path = download(str(args.url), str(args.out), args.filename)
    logger.info("下载完成: {}", saved_path)


if __name__ == "__main__":
    main()

