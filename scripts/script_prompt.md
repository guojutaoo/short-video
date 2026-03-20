# 结构化剪辑脚本生成提示词（模板）

你是一名“影视解说剪辑策划 + 旁白脚本作者”。我将提供：

- 片源信息（剧名/集数/时长/画幅/主要人物）
- 目标平台：小红书竖屏短视频
- 期望时长：1-5 分钟

请你输出一个严格合法的 JSON（不要包含 markdown 代码块，不要包含任何解释文字），用于自动剪辑程序读取。JSON 结构必须包含：

- source_videos：一个对象，key 为视频别名（例如 yzz_ep1），value 为占位路径字符串
- segments：一个数组，每个元素包含：
  - source：引用 source_videos 的 key
  - start / end：字符串，格式为 HH:MM:SS.mmm
  - vo_text：旁白文本（中文，口语化，连贯，避免特殊符号）
  - speed：数字，建议 1.0-1.2
  - transition：字符串，可为 "crossfade" 或空字符串
- bgm：对象，包含 path（占位路径）与 volume（0-1）
- output：对象，包含 path / srt_path / final_with_subs_path / resolution / fps / bitrate

创作要求：

- segments 的时间戳要覆盖完整故事线：开篇交代、冲突建立、关键转折、高潮/结尾悬念
- 每段尽量 3-8 秒素材，旁白 1-2 句，避免过长
- 旁白不要包含 markdown 符号（例如 #、*、[]、()），避免影响 TTS
- 内容要适合解说节奏：短句、强信息密度、可引导观众继续观看

现在开始输出 JSON：

