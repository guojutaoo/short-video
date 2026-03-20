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
import re
import subprocess
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

import edge_tts
import numpy as np
import srt
from loguru import logger
import moviepy.editor as mp
import moviepy.video.fx.all as vfx
import moviepy.audio.fx.all as afx
from moviepy.audio.AudioClip import AudioArrayClip
from PIL import Image, ImageDraw, ImageFont


DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_TRANSITION_DURATION = 0.4


def db_to_mul(db: float) -> float:
    return float(10 ** (-float(db) / 20.0))


def normalize_encoding(enc: Optional[str]) -> str:
    raw = (enc or "utf-8").strip().lower().replace("_", "-")
    if raw in {"utf8", "utf-8"}:
        return "utf-8"
    if raw in {"utf8-bom", "utf-8-bom", "utf-8 bom", "utf8 bom", "utf-8-sig"}:
        return "utf-8-sig"
    return enc or "utf-8"


def compute_output_paths(output_config: Dict[str, Any]) -> Tuple[str, str, str]:
    if output_config.get("path"):
        main_video_path = str(output_config.get("path"))
        srt_path = str(output_config.get("srt_path") or "output/output.srt")
        final_with_subs_path = str(output_config.get("final_with_subs_path") or "output/output_with_subs.mp4")
        return main_video_path, srt_path, final_with_subs_path

    directory = str(output_config.get("directory") or "output")
    basename = str(output_config.get("basename") or "output")
    main_video_path = os.path.join(directory, f"{basename}.mp4")
    srt_path = os.path.join(directory, f"{basename}.srt")
    final_with_subs_path = os.path.join(directory, f"{basename}_with_subs.mp4")
    return main_video_path, srt_path, final_with_subs_path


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


def mock_tts_to_file(text: str, out_path: str, duration_override: Optional[float] = None) -> float:
    ensure_dir(out_path)
    duration = float(duration_override) if duration_override is not None else float(max(0.6, min(1.2, 0.04 * len(text or ""))))
    sample_rate = 44100
    t = np.linspace(0.0, duration, int(duration * sample_rate), endpoint=False)
    tone = 0.2 * np.sin(2 * np.pi * 440.0 * t)
    audio = np.stack([tone, tone], axis=1).astype(np.float32)
    clip = AudioArrayClip(audio, fps=sample_rate)
    try:
        clip.write_audiofile(out_path, fps=sample_rate, bitrate="64k", logger=None)
    finally:
        clip.close()
    return duration


def tts_to_file_sync(text: str, voice: str, out_path: str) -> float:
    if voice.startswith("__mock__"):
        logger.warning("当前 voice={} 为 mock 模式，会生成蜂鸣音用于测试", voice)
        duration_override: Optional[float] = None
        if voice.startswith("__mock__:"):
            raw = voice.split(":", 1)[1].strip()
            if raw:
                duration_override = float(raw)
        return mock_tts_to_file(text, out_path, duration_override=duration_override)
    return asyncio.run(tts_to_file(text, voice, out_path))


def fit_to_target(
    clip: mp.VideoClip,
    target_size: Tuple[int, int],
    fit: str,
) -> mp.VideoClip:
    target_w, target_h = int(target_size[0]), int(target_size[1])
    w, h = clip.size
    target_ratio = target_w / target_h
    current_ratio = w / h if h else 0.0

    if current_ratio <= 0.0:
        return clip.resize(newsize=(target_w, target_h))

    if abs(current_ratio - target_ratio) < 1e-3:
        return clip.resize(newsize=(target_w, target_h))

    mode = str(fit or "cover").strip().lower()
    if mode in {"contain", "fit", "letterbox"}:
        scale = min(target_w / w, target_h / h)
        resized = clip.resize(scale)
        bg = mp.ColorClip(size=(target_w, target_h), color=(0, 0, 0)).set_duration(resized.duration)
        return mp.CompositeVideoClip([bg, resized.set_position("center")]).set_duration(resized.duration)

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
    mapping = {
        "\\": "\\\\",
        ":": "\\:",
        ",": "\\,",
        "'": "\\'",
        "[": "\\[",
        "]": "\\]",
        ";": "\\;",
    }
    buf: List[str] = []
    for ch in str(path):
        buf.append(mapping.get(ch, ch))
    return "".join(buf)


def split_subtitle_cues(
    text: str,
    start_sec: float,
    end_sec: float,
    max_chars_per_line: int,
    max_lines: int,
) -> List[srt.Subtitle]:
    raw = (text or "").strip()
    if not raw:
        return []

    max_chars = int(max(4, max_chars_per_line))
    max_ln = int(max(1, max_lines))

    splitter = re.compile(r"([。！？!?；;，,、])")
    parts = splitter.split(raw)
    phrases: List[str] = []
    buf = ""
    for p in parts:
        if not p:
            continue
        if splitter.fullmatch(p):
            buf += p
            phrases.append(buf.strip())
            buf = ""
        else:
            buf += p
    if buf.strip():
        phrases.append(buf.strip())

    lines: List[str] = []
    current = ""
    for ph in phrases:
        ph = ph.strip()
        if not ph:
            continue
        while ph:
            room = max_chars - len(current)
            if room <= 0:
                lines.append(current)
                current = ""
                room = max_chars
            if len(ph) <= room:
                current += ph
                ph = ""
            else:
                current += ph[:room]
                ph = ph[room:]
                lines.append(current)
                current = ""
    if current.strip():
        lines.append(current.strip())

    if not lines:
        lines = [raw]

    cue_texts: List[str] = []
    for i in range(0, len(lines), max_ln):
        cue_texts.append("\n".join(lines[i : i + max_ln]))

    seg_dur = float(max(0.0, end_sec - start_sec))
    if seg_dur <= 0.0:
        return []

    weights = []
    for ct in cue_texts:
        w = len(ct.replace("\n", "").replace(" ", ""))
        weights.append(max(1, w))
    total_w = float(sum(weights) or 1.0)

    min_cue = 0.8
    effective_min = float(min(min_cue, seg_dur / max(1, len(cue_texts))))
    raw_durs = [seg_dur * (w / total_w) for w in weights]
    durs = raw_durs[:]

    fixed = [False] * len(durs)
    remaining = seg_dur
    remaining_w = total_w
    for i in range(len(durs)):
        if durs[i] < effective_min:
            durs[i] = effective_min
            fixed[i] = True
            remaining -= durs[i]
            remaining_w -= weights[i]

    if remaining > 0 and remaining_w > 0:
        for i in range(len(durs)):
            if fixed[i]:
                continue
            durs[i] = remaining * (weights[i] / remaining_w)

    if len(durs) > 0:
        total = float(sum(durs))
        if total > 0:
            durs[-1] += seg_dur - total
        durs[-1] = float(max(0.05, durs[-1]))

    subs: List[srt.Subtitle] = []
    t = float(start_sec)
    for i, ct in enumerate(cue_texts):
        dur = float(durs[i]) if i < len(durs) else 0.0
        if dur <= 0.0:
            continue
        s = t
        e = min(end_sec, s + dur)
        if e <= s:
            continue
        subs.append(
            srt.Subtitle(
                index=0,
                start=timedelta(seconds=s),
                end=timedelta(seconds=e),
                content=ct,
            )
        )
        t = e
        if t >= end_sec - 1e-6:
            break

    if subs:
        subs[-1].end = timedelta(seconds=float(end_sec))
    return subs


def write_srt(subtitles: List[srt.Subtitle], out_path: str) -> None:
    ensure_dir(out_path)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(srt.compose(subtitles))
    logger.info("字幕文件已生成: {}", out_path)


def has_ffmpeg_filter(filter_name: str) -> bool:
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            check=True,
        )
        return f" {filter_name} " in result.stdout
    except Exception:
        return False


def escape_ffmpeg_drawtext_text(text: str) -> str:
    t = text.replace("\\", "\\\\")
    t = t.replace(":", "\\:")
    t = t.replace(",", "\\,")
    t = t.replace("'", "\\'")
    t = t.replace("%", "\\%")
    t = t.replace("\n", "\\n")
    return t


def resolve_fontfile(font: Optional[str]) -> Optional[str]:
    if not font:
        return None
    if os.path.exists(font):
        return font
    candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ]
    if "pingfang" in font.lower():
        for p in candidates:
            if os.path.exists(p):
                return p
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def burn_subtitles(
    input_path: str,
    srt_path: str,
    output_path: str,
    font: Optional[str],
    font_size: int,
    margin_v: int,
    alignment: str,
    box: bool,
    fps: int,
    bitrate: str,
) -> None:
    ensure_dir(output_path)
    srt_abs = os.path.abspath(srt_path)

    if has_ffmpeg_filter("subtitles"):
        align_raw = (alignment or "bottom").strip().lower()
        align_code = 8 if align_raw in {"top", "top_center", "top-center"} else 2
        style_items: List[str] = []
        if font:
            style_items.append(f"FontName={font}")
        if font_size:
            style_items.append(f"FontSize={int(font_size)}")
        if margin_v:
            style_items.append(f"MarginV={int(margin_v)}")
        style_items.append(f"Alignment={int(align_code)}")
        if box:
            style_items.extend(
                [
                    "BorderStyle=3",
                    "Outline=0",
                    "Shadow=0",
                    "BackColour=&H80000000",
                ]
            )
        style = f":force_style='{','.join(style_items)}'" if style_items else ""
        filter_arg = f"subtitles=filename='{escape_ffmpeg_filter_path(srt_abs)}':charenc=UTF-8{style}"
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-vf",
            filter_arg,
            "-c:v",
            "libx264",
            "-b:v",
            str(bitrate),
            "-r",
            str(int(fps)),
            "-c:a",
            "copy",
            output_path,
        ]
        logger.info("运行 FFmpeg 压制硬字幕")
        subprocess.run(cmd, check=True)
        logger.info("已生成带硬字幕的视频: {}", output_path)
        return

    fontfile = resolve_fontfile(font) or resolve_fontfile("PingFang")
    if not fontfile:
        raise RuntimeError("未找到可用中文字体文件，请在 subtitle.font 里填入字体文件绝对路径")

    with open(srt_abs, "r", encoding="utf-8", errors="replace") as f:
        subs = list(srt.parse(f.read()))

    base = mp.VideoFileClip(input_path)
    try:
        font_size = int(font_size or 52)
        font_obj = ImageFont.truetype(fontfile, font_size)

        def wrap_text(text: str, max_width: int) -> List[str]:
            lines: List[str] = []
            current = ""
            for ch in (text or "").replace("\r\n", "\n").replace("\r", "\n"):
                if ch == "\n":
                    lines.append(current)
                    current = ""
                    continue
                candidate = current + ch
                w, _ = font_obj.getsize(candidate)
                if w <= max_width or not current:
                    current = candidate
                else:
                    lines.append(current)
                    current = ch
            if current:
                lines.append(current)
            return [ln for ln in lines if ln.strip() != ""]

        overlays: List[mp.VideoClip] = []
        margin_x = 60
        max_text_width = int(base.w - margin_x * 2)
        for sub in subs:
            start = float(sub.start.total_seconds())
            end = float(sub.end.total_seconds())
            if end <= start:
                continue
            lines = wrap_text(sub.content, max_text_width)
            if not lines:
                continue

            line_h = int(font_size * 1.25)
            pad_y = 16
            box_h = pad_y * 2 + line_h * len(lines)
            box_w = int(base.w)

            img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            if box:
                draw.rectangle([0, 0, box_w, box_h], fill=(0, 0, 0, 140))

            y = pad_y
            for ln in lines:
                w, _ = font_obj.getsize(ln)
                x = int((box_w - w) / 2)
                draw.text((x, y), ln, font=font_obj, fill=(255, 255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0, 255))
                y += line_h

            rgba = np.array(img)
            rgb = rgba[:, :, :3]
            alpha = (rgba[:, :, 3] / 255.0).astype(np.float32)

            align_raw = (alignment or "bottom").strip().lower()
            if align_raw in {"top", "top_center", "top-center"}:
                y_pos = int(max(0, margin_v))
            else:
                y_pos = int(max(0, base.h - box_h - margin_v))
            clip = mp.ImageClip(rgb).set_start(start).set_end(end).set_position(("center", y_pos))
            mask = mp.ImageClip(alpha, ismask=True).set_start(start).set_end(end).set_position(("center", y_pos))
            overlays.append(clip.set_mask(mask))

        composed = mp.CompositeVideoClip([base] + overlays).set_audio(base.audio)
        try:
            composed.write_videofile(
                output_path,
                fps=int(fps),
                bitrate=str(bitrate),
                codec="libx264",
                audio_codec="aac",
                threads=4,
            )
        finally:
            composed.close()
        logger.info("已生成带硬字幕的视频: {}", output_path)
    finally:
        base.close()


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
    voice_duration: float


def make_silence(duration: float, sample_rate: int = 44100) -> mp.AudioClip:
    n = int(max(1, float(duration) * sample_rate))
    audio = np.zeros((n, 2), dtype=np.float32)
    return AudioArrayClip(audio, fps=sample_rate).set_duration(float(duration))


def pad_audio_to_duration(audio: mp.AudioClip, duration: float) -> mp.AudioClip:
    target = float(duration)
    if audio.duration is None:
        return audio.set_duration(target)
    if audio.duration >= target:
        return audio.subclip(0, target)
    return mp.concatenate_audioclips([audio, make_silence(target - float(audio.duration))]).set_duration(target)


def build_segment(
    seg: Dict[str, Any],
    src_path: str,
    output_size: Tuple[int, int],
    voice: str,
    temp_dir: str,
    audio_mix: Dict[str, Any],
    fit_mode: str,
    duration_mode: str,
) -> SegmentResult:
    start_sec = parse_time(str(seg["start"]))
    end_sec = parse_time(str(seg["end"]))
    vo_text = str(seg["vo_text"])
    speed = float(seg.get("speed", 1.0))
    transition = str(seg.get("transition") or "").lower()

    ensure_dir(temp_dir)
    vo_path = os.path.join(temp_dir, f"vo_{stable_hash(vo_text)}.mp3")
    logger.info("生成配音: {}", vo_text[:24])
    tts_to_file_sync(vo_text, voice, vo_path)
    vo_audio_raw = mp.AudioFileClip(vo_path)
    vo_duration = float(vo_audio_raw.duration or 0.0)
    if vo_duration <= 0:
        raise RuntimeError("配音时长为 0，可能是 TTS 失败或输出为空")

    base = mp.VideoFileClip(src_path).subclip(start_sec, end_sec)
    if speed != 1.0:
        base = vfx.speedx(base, factor=speed)

    mode = str((audio_mix or {}).get("mode") or "vo_only").lower()
    original_volume = float((audio_mix or {}).get("original_volume", 0.0 if mode == "vo_only" else 0.75))
    vo_volume = float((audio_mix or {}).get("vo_volume", 1.0))
    ducking = (audio_mix or {}).get("ducking") or {}
    if bool(ducking.get("enabled", False)):
        original_volume *= db_to_mul(float(ducking.get("reduce_db", 6)))

    dm = (duration_mode or "voice").strip().lower()
    base_duration = float(base.duration or 0.0)
    if dm in {"video", "src", "source"}:
        target_duration = base_duration
    elif dm in {"max", "longer"}:
        target_duration = float(max(base_duration, vo_duration))
    else:
        target_duration = float(vo_duration)

    video = fit_to_target(base, output_size, fit=fit_mode)
    if target_duration <= float(video.duration or 0.0):
        video = video.subclip(0, target_duration)
    else:
        video = vfx.freeze(video, t="end", freeze_duration=target_duration - float(video.duration or 0.0))
    video = video.set_duration(target_duration)
    vo_audio = pad_audio_to_duration(vo_audio_raw, target_duration)

    orig_audio = base.audio
    if orig_audio is None:
        orig_audio = make_silence(target_duration)
    else:
        orig_audio = pad_audio_to_duration(orig_audio, target_duration)

    if mode == "original_plus_vo":
        mixed = mp.CompositeAudioClip(
            [
                afx.volumex(orig_audio, original_volume),
                afx.volumex(vo_audio, vo_volume),
            ]
        ).set_duration(target_duration)
    else:
        mixed = afx.volumex(vo_audio, vo_volume).set_duration(target_duration)

    return SegmentResult(
        video=video.without_audio(),
        audio=mixed,
        subtitle_text=vo_text,
        transition=transition,
        duration=float(target_duration),
        voice_duration=float(vo_duration),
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
    tts_config: Dict[str, Any] = config.get("tts") or {}
    subtitle_config: Dict[str, Any] = config.get("subtitle") or {}
    audio_mix_config: Dict[str, Any] = config.get("audio_mix") or {}
    bgm_config: Dict[str, Any] = config.get("bgm") or {}
    output_config: Dict[str, Any] = config.get("output") or {}

    if not segments_info:
        raise ValueError("配置中未找到 segments")

    if bitrate_override:
        output_config["bitrate"] = bitrate_override
    if fps_override is not None:
        output_config["fps"] = int(fps_override)

    voice = voice_override or str(tts_config.get("voice") or DEFAULT_VOICE)
    duration_mode = str(tts_config.get("duration_mode") or "voice")

    resolution = output_config.get("resolution")
    if not resolution:
        aspect = str(output_config.get("aspect") or "").strip()
        if aspect and ":" in aspect:
            w_s, h_s = aspect.split(":", 1)
            w_i, h_i = int(w_s), int(h_s)
            base_w = 1080
            resolution = [base_w, int(base_w * h_i / w_i)]
        else:
            resolution = [1080, 1920]
    if not isinstance(resolution, list) or len(resolution) != 2:
        raise ValueError("output.resolution 必须是长度为 2 的数组，例如 [1080, 1920]")
    target_size = (int(resolution[0]), int(resolution[1]))
    fit_value = output_config.get("fit") or output_config.get("fit_mode")
    if fit_value:
        fit_mode = str(fit_value)
    else:
        fit_mode = "contain" if output_config.get("basename") or output_config.get("aspect") else "cover"

    main_video_path, srt_path, final_with_subs_path = compute_output_paths(output_config)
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
    max_chars_per_line = int(subtitle_config.get("max_chars_per_line") or 18)
    max_lines = int(subtitle_config.get("max_lines") or 2)
    subtitle_timing = str(subtitle_config.get("timing") or "voice").strip().lower()

    for idx, seg in enumerate(segments_info):
        src_key = seg.get("source")
        if not src_key:
            raise ValueError(f"第 {idx} 个片段缺少 source 字段")
        src_path = source_videos.get(str(src_key))
        if not src_path:
            raise ValueError(f"在 source_videos 中未找到 key='{src_key}'")
        if not os.path.exists(src_path):
            raise FileNotFoundError(f"片源文件不存在: {src_path}")

        result = build_segment(
            seg,
            src_path,
            target_size,
            voice,
            temp_dir,
            audio_mix=audio_mix_config,
            fit_mode=fit_mode,
            duration_mode=duration_mode,
        )

        if segment_results:
            prev = segment_results[-1]
            if result.transition == "crossfade":
                prev.video = vfx.fadeout(prev.video, DEFAULT_TRANSITION_DURATION)
                result.video = vfx.fadein(result.video, DEFAULT_TRANSITION_DURATION)

        start_time = timeline
        end_time = start_time + result.duration
        if subtitle_timing in {"voice", "audio", "tts"}:
            end_time_for_sub = start_time + float(min(result.voice_duration, result.duration))
        else:
            end_time_for_sub = end_time
        for sub in split_subtitle_cues(
            result.subtitle_text,
            start_sec=float(start_time),
            end_sec=float(end_time_for_sub),
            max_chars_per_line=max_chars_per_line,
            max_lines=max_lines,
        ) or [
            srt.Subtitle(
                index=0,
                start=timedelta(seconds=start_time),
                end=timedelta(seconds=end_time_for_sub),
                content=result.subtitle_text,
            )
        ]:
            sub.index = len(subtitles) + 1
            subtitles.append(sub)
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

        subtitle_enabled = bool(subtitle_config.get("enabled", True))
        subtitle_encoding = normalize_encoding(subtitle_config.get("encoding"))
        subtitle_font = subtitle_config.get("font")
        subtitle_font_size = int(subtitle_config.get("font_size") or 52)
        subtitle_margin_v = int(subtitle_config.get("margin_v") or 120)
        subtitle_alignment = str(subtitle_config.get("alignment") or "bottom")
        subtitle_box = bool(subtitle_config.get("box", True))
        if subtitle_font is not None:
            subtitle_font = str(subtitle_font)

        if subtitle_enabled:
            ensure_dir(srt_path)
            with open(srt_path, "w", encoding=subtitle_encoding) as f:
                f.write(srt.compose(subtitles))
            logger.info("字幕文件已生成: {}", srt_path)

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
            if not subtitle_enabled:
                raise ValueError("subtitle.enabled=false 时无法压制硬字幕")
            burn_subtitles(
                main_video_path,
                srt_path,
                final_with_subs_path,
                font=subtitle_font,
                font_size=subtitle_font_size,
                margin_v=subtitle_margin_v,
                alignment=subtitle_alignment,
                box=subtitle_box,
                fps=fps,
                bitrate=bitrate,
            )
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
