# AI 剧集解说自动剪辑脚手架

从片源视频 + 结构化剪辑脚本（JSON）自动生成竖屏 9:16 解说短视频（MP4）与字幕（SRT），支持可选压制硬字幕。

## 1. 环境准备

### 1.1 安装 FFmpeg（macOS）

```bash
brew install ffmpeg
```

### 1.2 安装 Python 依赖

建议使用虚拟环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 2. 配置片源与脚本

1) 复制示例配置：

```bash
cp config.sample.json config.json
```

2) 修改 `config.json`：

- `source_videos.yzz_ep1`：替换为你本地片源的绝对路径（mp4）
- `bgm.path`：可选，背景音乐绝对路径（mp3）
- `segments`：按实际剧情填写起止时间与旁白文案

也可以直接用草案配置快速跑通流程：

```bash
cp scripts/script_ep1.draft.json config.json
```

## 3. 运行自动剪辑

```bash
python scripts/auto_edit.py --config config.json
```

覆盖输出参数：

```bash
python scripts/auto_edit.py --config config.json --bitrate 10000k --fps 30 --voice zh-CN-XiaoxiaoNeural
```

压制硬字幕（额外生成一个带字幕的 mp4）：

```bash
python scripts/auto_edit.py --config config.json --burn-subs
```

产物默认输出到 `projects/yzz_ep1/output/`。

## 4. 下载片源（可选）

```bash
python scripts/download_video.py --url "https://www.youtube.com/watch?v=..." --out "data/"
```

## 5. 生成剪辑脚本（建议）

参考 [scripts/script_prompt.md](file:///Users/bytedance/Documents/work-file/projects/short_video/scripts/script_prompt.md) 的提示词模板，让 LLM 生成 `segments` 列表（JSON）。

## 6. 视频转字幕/逐字稿（ASR）

安装可选依赖：

```bash
pip install -r requirements.asr.txt
```

从视频生成字幕与逐字稿（默认输出到 output/）：

```bash
python scripts/transcribe_video.py --input /path/to/01.mp4
```

生成逐字时间戳（若后端不支持会自动降级为逐句时间戳）：

```bash
python scripts/transcribe_video.py --input /path/to/01.mp4 --word-timestamps
```

输出文件：
- output/01.srt：带时间戳字幕
- output/01.txt：带时间戳逐字稿（逐句）
- output/01.json：结构化逐字稿（包含可选 words 数组）
