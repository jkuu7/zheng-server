"""Microsoft Edge TTS (free, no key) for the masters service.

Exposes one master's reply as spoken audio on the same Nodaroo
server, same port as the masters chat endpoints:

  GET  /masters/tts/voices -> [{"id","label","gender"}] (allowlist)
  POST /masters/tts        -> audio/mpeg bytes

POST /masters/tts input:
  {
    "text": "这是个好事儿啊……",   # required, max 2000 chars
    "voice": "zh-CN-XiaoxiaoNeural",  # optional, must be in the allowlist
    "master_id": "feng-ge"            # optional: picks a per-master
                                      # default voice when "voice" is absent
  }

Why Edge TTS and not Gemini TTS: the user explicitly chose the
Microsoft free option (no key, no quota). Edge TTS is an unofficial
free endpoint (speech.platform.bing.com over WebSocket), so it may
break one day; the Space keeps the device's built-in speech as a
fallback and the endpoint returns a plain 502 when Edge TTS fails.

Voice allowlist: confirmed 2026-12-04 from the voices/list HTTPS
endpoint (315 voices total, zh-CN only 8). Only the 6 Mandarin
voices are allowed; the two dialect voices (liaoning-Xiaobei,
shaanxi-Xiaoni) are left out. zh-CN-XiaochenNeural and
zh-CN-XiaohanNeural DO NOT EXIST — never add them.

Local-test note: Edge TTS synthesis over WebSocket is BLOCKED on
this dev VM (egress proxy strips the `Connection: upgrade`
hop-by-hop header, so the handshake fails with
`WSServerHandshakeError: 101 Invalid connection header`). The
Nodaroo server has direct internet and no such proxy, so the real
synthesis test must happen live on the server after upload. Locally
only the plumbing (validation, headers, error mapping) is tested,
with a mocked edge_tts module — never claim local synthesis passed.
"""
import asyncio

MAX_CHARS = 2000
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
MALE_VOICE = "zh-CN-YunyangNeural"

VOICES = [
    {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓（女，温和）", "gender": "female"},
    {"id": "zh-CN-XiaoyiNeural", "label": "晓艺（女，活泼）", "gender": "female"},
    {"id": "zh-CN-YunjianNeural", "label": "云健（男，热情）", "gender": "male"},
    {"id": "zh-CN-YunxiNeural", "label": "云希（男，阳光）", "gender": "male"},
    {"id": "zh-CN-YunxiaNeural", "label": "云夏（男，可爱）", "gender": "male"},
    {"id": "zh-CN-YunyangNeural", "label": "云扬（男，沉稳）", "gender": "male"},
]

_VOICE_IDS = {v["id"] for v in VOICES}

# Per-master default voices. Male masters get Yunyang (deep, steady);
# everyone else (custom masters, unknown ids) gets Xiaoxiao.
_MALE_MASTERS = {
    "feng-ge", "munger", "trump", "elon-musk", "steve-jobs", "naval",
    "taleb", "paul-graham", "zhang-yiming", "karpathy", "ilya-sutskever",
    "mrbeast", "sun-yuchen", "zhangxuefeng", "x-mentor",
}


def list_voices():
    return [dict(v) for v in VOICES]


def voice_for(master_id):
    if isinstance(master_id, str) and master_id.strip() in _MALE_MASTERS:
        return MALE_VOICE
    return DEFAULT_VOICE


def _validate(payload):
    """Validate the request. Returns (text, voice). Raises ValueError."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text 不能为空")
    text = text.strip()
    if len(text) > MAX_CHARS:
        raise ValueError(
            "text 太长（%d 字），最多 %d 字；长回复请分段朗读"
            % (len(text), MAX_CHARS))
    voice = payload.get("voice")
    if isinstance(voice, str) and voice.strip():
        voice = voice.strip()
        if voice not in _VOICE_IDS:
            raise ValueError("不支持这个音色：%s" % voice)
    else:
        voice = voice_for(payload.get("master_id"))
    return text, voice


async def _collect_audio(text, voice):
    """Run Edge TTS and collect the mp3 bytes. Raises on failure."""
    import edge_tts

    chunks = []

    async def _run():
        communicate = edge_tts.Communicate(
            text, voice, connect_timeout=10, receive_timeout=30)
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                chunks.append(chunk["data"])

    await asyncio.wait_for(_run(), timeout=30)
    audio = b"".join(chunks)
    if not audio:
        raise RuntimeError("配音服务没有返回音频，请稍后再试")
    return audio


def synthesize(payload):
    """Synthesize speech. Returns (audio_bytes, voice_id).

    Raises ValueError (400) for bad input, RuntimeError (502) when
    Edge TTS fails or times out. No text is logged.
    """
    text, voice = _validate(payload)
    try:
        audio = asyncio.run(_collect_audio(text, voice))
    except (asyncio.TimeoutError, TimeoutError):
        raise RuntimeError("配音超时（30 秒），请稍后再试")
    except RuntimeError:
        raise
    except Exception as error:
        raise RuntimeError("配音失败，请稍后再试（%s）"
                           % error.__class__.__name__)
    return audio, voice
