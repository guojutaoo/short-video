# 结构化剪辑脚本生成提示词（模板）

你是一名“影视解说剪辑策划 + 旁白脚本作者”。我将提供：

- 片源信息（剧名/集数/时长/画幅/主要人物）
- 目标平台：小红书竖屏短视频
- 期望时长：1-5 分钟

请你输出一个严格合法的 JSON（不要包含 markdown 代码块，不要包含任何解释文字），用于自动剪辑程序读取。优先按 **v1.0（原声 + 旁白混音）** 格式输出，结构必须包含：

- source_videos：一个对象，key 为视频别名（例如 yzz_ep1），value 为占位路径字符串
- tts：对象，包含 provider / voice / rate / pitch
- subtitle：对象，包含 enabled / encoding / font
- audio_mix：对象，包含 mode / original_volume / vo_volume / ducking
- segments：一个数组，每个元素包含：
  - id：字符串，片段唯一标识（例如 seg01）
  - source：引用 source_videos 的 key
  - start / end：字符串，格式为 HH:MM:SS.mmm
  - vo_text：旁白文本（中文，口语化，连贯，避免特殊符号）
  - transition：字符串，可为 "crossfade" 或 "none"
- output：对象，包含 basename / directory / fps / aspect / resolution / bgm.enabled
  - fit：字符串，可为 "contain"（完整画面，黑边）或 "cover"（填满画面，可能裁切），建议默认 "contain"

约定：
- audio_mix.mode 固定输出 "original_plus_vo"
- subtitle.encoding 默认输出 "UTF-8"
- subtitle.font 默认输出 "PingFangSC-Regular"
- output.aspect 建议输出 "3:4"（小红书封面/竖屏更友好），resolution 对应 [1080, 1440]

创作要求：

- segments 的时间戳要覆盖完整故事线：开篇交代、冲突建立、关键转折、高潮/结尾悬念
- 每段尽量 20-40 秒素材（以“原声+旁白”混音讲述为主），旁白 2-5 句，保证信息密度
- 旁白不要包含 markdown 符号（例如 #、*、[]、()），避免影响 TTS
- 内容要适合解说节奏：短句、强信息密度、可引导观众继续观看

现在开始输出 JSON：
