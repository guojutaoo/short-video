import argparse
import json
import os
from typing import List, Tuple

import moviepy.editor as mp
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from auto_edit import DEFAULT_VOICE, ensure_dir, parse_time, run_auto_edit


def generate_source_video(path: str, duration: float, size: Tuple[int, int], fps: int) -> None:
    ensure_dir(path)
    w, h = size
    font = ImageFont.load_default()

    def make_frame(t: float) -> np.ndarray:
        phase = 2 * np.pi * (t / max(duration, 1e-6))
        yy, xx = np.mgrid[0:h, 0:w]
        xxn = xx / max(w - 1, 1)
        yyn = yy / max(h - 1, 1)
        r = 60 + 90 * (0.5 + 0.5 * np.sin(phase + xxn * 4.0))
        g = 60 + 90 * (0.5 + 0.5 * np.sin(phase + yyn * 4.0 + 1.2))
        b = 60 + 90 * (0.5 + 0.5 * np.sin(phase + (xxn + yyn) * 3.0 + 2.4))
        frame = np.stack([r, g, b], axis=2).astype(np.uint8)

        grid = (((xx // 40) + (yy // 40)) % 2) * 18
        frame = np.clip(frame.astype(np.int16) + grid[:, :, None].astype(np.int16), 0, 255).astype(np.uint8)

        img = Image.fromarray(frame, mode="RGB")
        draw = ImageDraw.Draw(img)

        margin = 14
        draw.rectangle([0, 0, w - 1, h - 1], outline=(255, 0, 0), width=4)
        draw.rectangle([margin, margin, w - margin, h - margin], outline=(0, 255, 0), width=3)
        draw.line([(0, 0), (w - 1, h - 1)], fill=(0, 180, 255), width=2)
        draw.line([(w - 1, 0), (0, h - 1)], fill=(255, 180, 0), width=2)

        x = int((t * 140) % max(w - 80, 1))
        y = int((t * 90) % max(h - 80, 1))
        draw.rectangle([x, y, x + 80, y + 80], outline=(255, 255, 255), width=4)
        cx = int(w * (0.5 + 0.35 * np.sin(phase * 1.3)))
        cy = int(h * (0.5 + 0.35 * np.cos(phase * 1.1)))
        draw.ellipse([cx - 26, cy - 26, cx + 26, cy + 26], outline=(0, 0, 0), width=4)
        draw.ellipse([cx - 24, cy - 24, cx + 24, cy + 24], outline=(255, 255, 255), width=2)

        text = f"QUICK_TEST  t={t:05.2f}s  {w}x{h}  fps={fps}"
        draw.rectangle([0, 0, w, 22], fill=(0, 0, 0))
        draw.text((8, 4), text, fill=(255, 255, 255), font=font)
        draw.text((8, h - 18), "LEFT", fill=(255, 255, 255), font=font)
        draw.text((w - 38, h - 18), "RIGHT", fill=(255, 255, 255), font=font)

        return np.asarray(img)

    clip = mp.VideoClip(make_frame=make_frame, duration=duration).set_fps(fps)
    try:
        clip.write_videofile(
            path,
            fps=fps,
            codec="libx264",
            audio=False,
            bitrate="600k",
            threads=1,
            logger=None,
        )
    finally:
        clip.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--burn-subs", action="store_true", help="同时生成硬字幕版本")
    parser.add_argument("--mode", choices=["script", "slice", "synthetic"], default="script", help="测试模式")
    parser.add_argument("--segments-count", type=int, default=2, help="script 模式取前 N 段")
    parser.add_argument("--cap-seg-sec", type=float, default=0.0, help="每段最多截取秒数（0 表示不截断）")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="TTS voice，或 __mock__:秒数")
    parser.add_argument("--target-sec", type=float, default=20.0, help="目标输出时长（秒）")
    parser.add_argument("--seg-sec", type=float, default=2.0, help="每段目标时长（秒）")
    parser.add_argument("--config", default="config.json", help="复用真实片源的配置文件路径")
    parser.add_argument("--source", default=None, help="从配置中选择的 source key（默认取第一个）")
    parser.add_argument("--start-sec", type=float, default=0.0, help="从片源起始偏移（秒）")
    parser.add_argument("--resolution", default="360x640", help="输出分辨率，例如 360x640")
    parser.add_argument("--fps", type=int, default=15, help="输出帧率")
    parser.add_argument("--bitrate", default="1500k", help="输出码率，例如 1500k")
    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    temp_dir = os.path.join(repo_root, "temp", "quick_test")
    ensure_dir(temp_dir)

    fps = int(args.fps)
    if "x" not in str(args.resolution):
        raise ValueError("--resolution 格式应为 WxH，例如 360x640")
    rw, rh = str(args.resolution).lower().split("x", 1)
    resolution = (int(rw), int(rh))

    src_video: str
    config_path_input = str(args.config or "").strip()
    base_config: dict = {}
    if config_path_input and os.path.exists(config_path_input):
        with open(config_path_input, "r", encoding="utf-8") as f:
            base_config = json.load(f)
        source_videos = base_config.get("source_videos") or {}
        if not isinstance(source_videos, dict) or not source_videos:
            raise ValueError("config.source_videos 为空，无法复用真实片源")
        src_key = str(args.source) if args.source else str(next(iter(source_videos.keys())))
        if src_key not in source_videos:
            raise ValueError(f"config.source_videos 未找到 key='{src_key}'")
        src_video = str(source_videos[src_key])
        if not os.path.exists(src_video):
            raise FileNotFoundError(f"片源文件不存在: {src_video}")
    else:
        src_video = os.path.join(temp_dir, "src.mp4")
        target_sec = float(max(1.0, args.target_sec))
        seg_sec = float(max(0.5, args.seg_sec))
        seg_count = int(np.ceil(target_sec / seg_sec))
        src_duration = float(seg_count * seg_sec + 0.5)
        generate_source_video(src_video, duration=src_duration, size=resolution, fps=fps)

    out_video = os.path.join(temp_dir, "out.mp4")
    out_srt = os.path.join(temp_dir, "out.srt")
    out_hard = os.path.join(temp_dir, "out_hardsub.mp4")
    config_path = os.path.join(temp_dir, "config.quick_test.json")

    def format_time(seconds: float) -> str:
        total_ms = int(round(seconds * 1000.0))
        s = total_ms // 1000
        ms = total_ms % 1000
        hh = s // 3600
        mm = (s % 3600) // 60
        ss = s % 60
        return f"{hh:02d}:{mm:02d}:{ss:02d}.{ms:03d}"

    mode = str(args.mode)
    segments: List[dict]
    source_videos_for_run: dict

    if mode == "script":
        if not base_config:
            raise ValueError("script 模式需要提供可读取的 --config")
        raw_segments = base_config.get("segments") or []
        if not isinstance(raw_segments, list) or not raw_segments:
            raise ValueError("config.segments 为空，无法按剧本生成")
        n = int(max(1, args.segments_count))
        cap_each = float(max(0.0, args.cap_seg_sec))
        segments = []
        for seg in raw_segments[:n]:
            seg = dict(seg)
            if cap_each > 0:
                if seg.get("start") and seg.get("end"):
                    start = float(parse_time(str(seg.get("start"))))
                    end = float(parse_time(str(seg.get("end"))))
                    seg["end"] = format_time(min(end, start + cap_each))
            segments.append(seg)
        source_videos_for_run = dict(base_config.get("source_videos") or {})
    else:
        start_sec = float(max(0.0, args.start_sec))
        segments = []
        target_sec = float(max(1.0, args.target_sec))
        seg_sec = float(max(0.5, args.seg_sec))
        seg_count = int(np.ceil(target_sec / seg_sec))
        try:
            probe = mp.VideoFileClip(src_video)
            try:
                src_dur = float(probe.duration or 0.0)
            finally:
                probe.close()
        except Exception:
            src_dur = 0.0
        if src_dur > 0.0:
            max_target = max(0.0, src_dur - start_sec - 0.05)
            if max_target <= 0.0:
                raise ValueError(f"start-sec={start_sec} 超过片源时长 {src_dur:.2f}s")
            target_sec = min(target_sec, max_target)
            seg_count = int(np.ceil(target_sec / seg_sec))

        for i in range(seg_count):
            start = start_sec + i * seg_sec
            end = min(start_sec + (i + 1) * seg_sec, start_sec + target_sec)
            segments.append(
                {
                    "source": "src",
                    "start": format_time(start),
                    "end": format_time(end),
                    "vo_text": f"quick test {i + 1}",
                    "speed": 1.0,
                }
            )
        source_videos_for_run = {"src": src_video}

    config = {
        "source_videos": source_videos_for_run,
        "segments": segments,
        "bgm": {},
        "output": {
            "path": out_video,
            "srt_path": out_srt,
            "final_with_subs_path": out_hard,
            "resolution": [resolution[0], resolution[1]],
            "fps": fps,
            "bitrate": str(args.bitrate),
        },
    }
    if base_config:
        subtitle_cfg = base_config.get("subtitle")
        if isinstance(subtitle_cfg, dict) and subtitle_cfg:
            config["subtitle"] = subtitle_cfg
        audio_mix_cfg = base_config.get("audio_mix")
        if isinstance(audio_mix_cfg, dict) and audio_mix_cfg:
            config["audio_mix"] = audio_mix_cfg

    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)

    run_auto_edit(
        config_path=config_path,
        bitrate_override=str(args.bitrate),
        fps_override=fps,
        voice_override=str(args.voice),
        burn_subs=bool(args.burn_subs),
    )

    outputs = [src_video, out_video, out_srt]
    if args.burn_subs:
        outputs.append(out_hard)
    for p in outputs:
        if os.path.exists(p):
            print(f"[OK] {p} ({os.path.getsize(p)} bytes)")
        else:
            print(f"[MISS] {p}")


if __name__ == "__main__":
    main()
