"""本地免费 TTS：Edge-TTS（微软）文本转语音，替代灵眸云渲染。"""
import io

import edge_tts
from fastapi import APIRouter, Response
from pydantic import BaseModel

router = APIRouter()

# 音色：Xiaoxiao 晓晓(女) / Yunxi 云希(男) / Xiaoyi 晓伊(童声)，可换
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"


class  TTSRequest(BaseModel):
    text: str
    voice: str = DEFAULT_VOICE


@router.post("/api/tts")
async def text_to_speech(req: TTSRequest):
    """把文本合成 mp3 返回，前端 new Audio 直接播放。"""
    if not req.text.strip():
        return Response(status_code=400)

    print("接收到的数据是：",req.text)
    communicate = edge_tts.Communicate(req.text, req.voice)
    buf = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            buf.write(chunk["data"])

    audio = buf.getvalue()

    if not audio:
        return Response(status_code=502, content="TTS 合成失败")
    return Response(content=audio, media_type="audio/mpeg")