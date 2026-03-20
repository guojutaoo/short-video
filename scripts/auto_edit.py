"""
读取 config.json，根据 segments 配置裁剪、变速、9:16 竖屏适配，生成 TTS 配音，拼接、叠加 BGM，并输出视频与 SRT 字幕。

用法示例：
  python scripts/auto_edit.py --config config.json
  python scripts/auto_edit.py --config config.json --bitrate 10000k --fps 30 --voice zh-CN-XiaoxiaoNeural --burn-subs
"""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

import edge_tts
import srt
from loguru import logger
import moviepy.editor as mp
import moviepy.video.fx.all as vfx
import moviepy.audio.fx.all as afx


DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_TRANSITION_DURATION = 0.4


def parse_time(time_str: str) -> float:
    parts = time_str.split(":")
    if len(parts) != 3:
        raise ValueError(f"时间格式错误: {time_str}")
    hours = int(parts[0])
    minutes = int(parts[1])
    sec = parts[2]
    if "." in sec:
        s, ms = sec.split(".", 1)
        seconds = int(s)
        millis = int(ms.ljust(3, "0")[:3])
    else:
        seconds = int(sec)
        millis = 0
    return hours * 3600 + minutes * 60 + seconds + millis / 1000.0


def ensure_dir(path: str) -> None:
    directory = path
    if os.path.splitext(path)[1]:
        directory = os.path.dirname(path)
    if directory and not os.path.exists(directory):
        os.makedirs(directory, exist_ok=True)


async def tts_to_file(text: str, voice: str, out_path: str) -> float:
    ensure_dir(out_path)
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)
    audio_clip = mp.AudioFileClip(out_path)
    try:
        return float(audio_clip.duration or 0.0)
    finally:
        audio_clip.close()


def tts_to_file_sync(text: str, voice: str, out_path: str) -> float:
    return asyncio.run(tts_to_file(text, voice, out_path))


def crop_to_vertical_9_16(clip: mp.VideoClip, target_size: Tuple[int, int]) -> mp.VideoClip:
    target_w, target_h = int(target_size[0]), int(target_size[1])
    w, h = clip.size
    target_ratio = target_w / target_h
    current_ratio = w / h if h else 0.0

    if current_ratio <= 0.0:
        return clip.resize(newsize=(target_w, target_h))

    if abs(current_ratio - target_ratio) < 1e-3:
        return clip.resize(newsize=(target_w, target_h))

    if current_ratio > target_ratio:
        new_w = int(h * target_ratio)
        x1 = int((w - new_w) / 2)
        cropped = vfx.crop(clip, x1=x1, width=new_w)
        return cropped.resize(newsize=(target_w, target_h))

    scale = target_w / w
    resized = clip.resize(newsize=(target_w, int(h * scale)))
    w2, h2 = resized.size
    new_h = int(w2 / target_ratio)
    y1 = max(0, int((h2 - new_h) / 2))
    cropped = vfx.crop(resized, y1=y1, height=new_h)
    return cropped.resize(newsize=(target_w, target_h))


def stable_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def escape_ffmpeg_filter_path(path: str) -> str:
    escaped = path.replace("\\", "\\\\").replace("'", "\\'")
    return escaped


def write_srt(subtitles: List[srt.Subtitle], out_path: str) -> None:
    ensure_dir(out_path)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(srt.compose(subtitles))
    logger.info("字幕文件已生成: {}", out_path)


def burn_subtitles(input_path: str, srt_path: str, output_path: str) -> None:
    ensure_dir(output_path)
    filter_arg = f"subtitles='{escape_ffmpeg_filter_path(srt_path)}'"
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        input_path,
        "-vf",
        filter_arg,
        "-c:a",
        "copy",
        output_path,
    ]
    logger.info("运行 FFmpeg 压制硬字幕")
    subprocess.run(cmd, check=True)
    logger.info("已生成带硬字幕的视频: {}", output_path)


def check_video_properties(video_path: str) -> None:
    if not os.path.exists(video_path):
        logger.error("视频文件不存在: {}", video_path)
        return

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,r_frame_rate,duration,bit_rate",
        "-of",
        "json",
        video_path,
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        info = json.loads(result.stdout)
        stream = (info.get("streams") or [{}])[0]
        width = stream.get("width")
        height = stream.get("height")
        duration = float(stream.get("duration") or 0.0)
        bit_rate = stream.get("bit_rate")
        bit_rate_k = float(bit_rate) / 1000.0 if bit_rate else 0.0
        fps_expr = stream.get("r_frame_rate") or "0/1"
        try:
            num, den = fps_expr.split("/", 1)
            fps = float(num) / float(den) if float(den) else 0.0
        except Exception:
            fps = 0.0

        logger.info("--- 视频质检结果 ---")
        logger.info("分辨率: {}x{}", width, height)
        logger.info("帧率: {:.2f} fps", fps)
        logger.info("时长: {:.2f} s", duration)
        logger.info("码率: {:.2f} kbps", bit_rate_k)
        logger.info("--------------------")
    except Exception as e:
        logger.error("ffprobe 执行失败: {}", e)


def loop_audio_to_duration(audio: mp.AudioClip, duration: float) -> mp.AudioClip:
    try:
        return afx.audio_loop(audio, duration=duration)
    except Exception:
        if not audio.duration or audio.duration <= 0:
            return audio.set_duration(duration)
        clips: List[mp.AudioClip] = []
        remaining = float(duration)
        while remaining > 0:
            seg = audio.subclip(0, min(audio.duration, remaining))
            clips.append(seg)
            remaining -= seg.duration
        return mp.concatenate_audioclips(clips)


@dataclass
class SegmentResult:
    video: mp.VideoClip
    audio: mp.AudioClip
    subtitle_text: str
    transition: str
    duration: float


def build_segment(
    seg: Dict[str, Any],
    src_path: str,
    output_size: Tuple[int, int],
    voice: str,
    temp_dir: str,
) -> SegmentResult:
    start_sec = parse_time(str(seg["start"]))
    end_sec = parse_time(str(seg["end"]))
    vo_text = str(seg["vo_text"])
    speed = float(seg.get("speed", 1.0))
    transition = str(seg.get("transition") or "").lower()

    ensure_dir(temp_dir)
    vo_path = os.path.join(temp_dir, f"vo_{stable_hash(vo_text)}.mp3")
    logger.info("生成配音: {}", vo_text[:24])
    vo_duration = tts_to_file_sync(vo_text, voice, vo_path)
    if vo_duration <= 0:
        raise RuntimeError("配音时长为 0，可能是 TTS 失败或输出为空")

    base = mp.VideoFileClip(src_path).subclip(start_sec, end_sec)
    if speed != 1.0:
        base = vfx.speedx(base, factor=speed)

    video = crop_to_vertical_9_16(base, output_size).set_duration(vo_duration)
    audio = mp.AudioFileClip(vo_path).set_duration(vo_duration)

    return SegmentResult(
        video=video.without_audio(),
        audio=audio,
        subtitle_text=vo_text,
        transition=transition,
        duration=float(vo_duration),
    )


def run_auto_edit(
    config_path: str,
    bitrate_override: Optional[str],
    fps_override: Optional[int],
    voice_override: Optional[str],
    burn_subs: bool,
) -> None:
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"配置文件不存在: {config_path}")

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    source_videos: Dict[str, str] = config.get("source_videos") or {}
    segments_info: List[Dict[str, Any]] = config.get("segments") or []
    bgm_config: Dict[str, Any] = config.get("bgm") or {}
    output_config: Dict[str, Any] = config.get("output") or {}

    if not segments_info:
        raise ValueError("配置中未找到 segments")

    if bitrate_override:
        output_config["bitrate"] = bitrate_override
    if fps_override is not None:
        output_config["fps"] = int(fps_override)

    voice = voice_override or DEFAULT_VOICE

    resolution = output_config.get("resolution") or [1080, 1920]
    if not isinstance(resolution, list) or len(resolution) != 2:
        raise ValueError("output.resolution 必须是长度为 2 的数组，例如 [1080, 1920]")
    target_size = (int(resolution[0]), int(resolution[1]))

    main_video_path = str(output_config.get("path") or "projects/yzz_ep1/output/yzz_ep1_demo.mp4")
    srt_path = str(output_config.get("srt_path") or "projects/yzz_ep1/output/yzz_ep1_demo.srt")
    final_with_subs_path = str(
        output_config.get("final_with_subs_path") or "projects/yzz_ep1/output/yzz_ep1_demo_hardsub.mp4"
    )
    fps = int(output_config.get("fps") or 30)
    bitrate = str(output_config.get("bitrate") or "10000k")

    ensure_dir(main_video_path)
    ensure_dir(srt_path)
    ensure_dir(final_with_subs_path)

    temp_dir = os.path.join(os.path.dirname(os.path.abspath(config_path)), "temp")
    ensure_dir(temp_dir)

    segment_results: List[SegmentResult] = []
    subtitles: List[srt.Subtitle] = []
    timeline = 0.0

    for idx, seg in enumerate(segments_info):
        src_key = seg.get("source")
        if not src_key:
            raise ValueError(f"第 {idx} 个片段缺少 source 字段")
        src_path = source_videos.get(str(src_key))
        if not src_path:
            raise ValueError(f"在 source_videos 中未找到 key='{src_key}'")
        if not os.path.exists(src_path):
            raise FileNotFoundError(f"片源文件不存在: {src_path}")

        result = build_segment(seg, src_path, target_size, voice, temp_dir)

        if segment_results:
            prev = segment_results[-1]
            if result.transition == "crossfade":
                prev.video = vfx.fadeout(prev.video, DEFAULT_TRANSITION_DURATION)
                result.video = vfx.fadein(result.video, DEFAULT_TRANSITION_DURATION)

        start_time = timeline
        end_time = start_time + result.duration
        subtitles.append(
            srt.Subtitle(
                index=len(subtitles) + 1,
                start=timedelta(seconds=start_time),
                end=timedelta(seconds=end_time),
                content=result.subtitle_text,
            )
        )
        timeline = end_time
        segment_results.append(result)

    videos = [r.video for r in segment_results]
    audios = [r.audio for r in segment_results]

    final_video: Optional[mp.VideoClip] = None
    final_audio: Optional[mp.AudioClip] = None

    try:
        logger.info("开始拼接 {} 个片段", len(videos))
        final_video = mp.concatenate_videoclips(videos, method="compose")
        final_audio = mp.concatenate_audioclips(audios)

        bgm_path = bgm_config.get("path")
        bgm_volume = float(bgm_config.get("volume", 0.15))
        if bgm_path and os.path.exists(str(bgm_path)):
            bgm_audio = mp.AudioFileClip(str(bgm_path))
            bgm_audio = afx.volumex(bgm_audio, bgm_volume)
            bgm_audio = loop_audio_to_duration(bgm_audio, duration=final_audio.duration)
            final_audio = mp.CompositeAudioClip([final_audio, bgm_audio]).set_duration(final_audio.duration)

        final_video = final_video.set_audio(final_audio)

        write_srt(subtitles, srt_path)

        logger.info("开始导出视频: {}", main_video_path)
        final_video.write_videofile(
            main_video_path,
            fps=fps,
            bitrate=bitrate,
            codec="libx264",
            audio_codec="aac",
            temp_audiofile=os.path.join(temp_dir, "temp-audio.m4a"),
            remove_temp=True,
            threads=4,
        )

        check_video_properties(main_video_path)

        if burn_subs:
            burn_subtitles(main_video_path, srt_path, final_with_subs_path)
            check_video_properties(final_with_subs_path)
    finally:
        if final_video is not None:
            try:
                final_video.close()
            except Exception:
                pass
        if final_audio is not None:
            try:
                final_audio.close()
            except Exception:
                pass
        for r in segment_results:
            try:
                r.video.close()
            except Exception:
                pass
            try:
                r.audio.close()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="配置文件路径，例如 config.json")
    parser.add_argument("--bitrate", default=None, help="覆盖输出码率，例如 10000k")
    parser.add_argument("--fps", type=int, default=None, help="覆盖输出帧率，例如 30")
    parser.add_argument("--voice", default=None, help="覆盖 TTS voice，例如 zh-CN-XiaoxiaoNeural")
    parser.add_argument("--burn-subs", action="store_true", help="压制硬字幕")
    args = parser.parse_args()

    run_auto_edit(
        config_path=str(args.config),
        bitrate_override=args.bitrate,
        fps_override=args.fps,
        voice_override=args.voice,
        burn_subs=bool(args.burn_subs),
    )


if __name__ == "__main__":
    main()
