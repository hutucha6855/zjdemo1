"""聊天 WebSocket 通道。

前端 src/App.vue 的协议：
  客户端 -> {"type":"user_text","sender_id":"...","text":"...","message_id":"..."}
  服务端 -> {"type":"user_ack", ...}
  服务端 -> {"type":"bot_text","messages":[{text,object,sources}, ...]}
  服务端 -> {"type":"turn_end"}

为什么不自己重写对话逻辑：WebSocket 只换传输层，业务仍然走 DialogueService，
这样 HTTP /api/chat 和 WS 共用同一套状态机、槽位归一、用户串行锁和埋点。
"""

import json
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.domain.messages import MessageType, UserMessage
from app.engine.dialogue_engine import DialogueEngine
from app.infrastructure.perf import start_trace
from app.repository.dialogue_state_repository import get_session_factory
from app.service.dialogue_service import DialogueService

router = APIRouter()


def _build_service(websocket: WebSocket) -> DialogueService:
    """复用接口层同款依赖：单例会话工厂 + 引擎，避免每连接重建连接池。"""
    factory = getattr(websocket.app.state, "session_factory", None) or get_session_factory()
    return DialogueService(
        engine=DialogueEngine.get_dialogue_engine(),
        session_factory=factory,
    )


async def _safe_send(websocket: WebSocket, payload: dict) -> bool:
    """连接可能已断开，发送失败不能让整个循环崩掉。"""
    try:
        await websocket.send_json(payload)
        return True
    except Exception:
        return False


@router.websocket("/ws/avatar/chat")
async def avatar_chat(websocket: WebSocket):
    # FastAPI 对未注册路径的 WS 握手会直接回 403；accept 后才能收发消息
    await websocket.accept()

    # 每个连接建一次引擎即可；引擎本身无请求态，状态都在 DialogueState 里
    service = _build_service(websocket)

    try:
        while True:
            raw = await websocket.receive_text()

            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await _safe_send(websocket, {"type": "error", "message": "消息不是合法 JSON"})
                continue

            # 前端只会发 user_text；其它类型（如 ping）忽略即可
            if data.get("type") != "user_text":
                continue

            sender_id = (data.get("sender_id") or "").strip()
            text = data.get("text")
            message_id = data.get("message_id") or str(uuid.uuid4())

            if not sender_id or not (text or "").strip():
                await _safe_send(websocket, {
                    "type": "error",
                    "sender_id": sender_id,
                    "message_id": message_id,
                    "message": "sender_id 和 text 不能为空",
                })
                await _safe_send(websocket, {
                    "type": "turn_end",
                    "sender_id": sender_id,
                    "message_id": message_id,
                })
                continue

            # 请求级埋点在 WS 里没有 HTTP 中间件，这里手动开一次
            start_trace(sender_id)

            await _safe_send(websocket, {
                "type": "user_ack",
                "sender_id": sender_id,
                "message_id": message_id,
            })

            user_message = UserMessage(
                sender_id=sender_id,
                message_id=message_id,
                type=MessageType.TEXT,
                text=text,
            )

            try:
                result = await service.process_message(user_message)

                # 前端 bot_text 支持 messages 数组，一次回多条，避免多条消息各发一帧
                messages = []
                for bot_msg in result.messages:
                    obj = bot_msg.object.to_dict() if bot_msg.object is not None else None
                    messages.append({
                        "text": bot_msg.text,
                        "object": obj,
                        "sources": bot_msg.sources,
                    })

                await _safe_send(websocket, {
                    "type": "bot_text",
                    "sender_id": sender_id,
                    "message_id": message_id,
                    "messages": messages,
                })
            except Exception as exc:
                # 单轮失败不能断开长连接，把错误作为一帧回给前端
                # 带 message_id：前端支持连续发送时，靠它把错误匹配到具体那一条请求
                await _safe_send(websocket, {
                    "type": "error",
                    "sender_id": sender_id,
                    "message_id": message_id,
                    "message": f"处理失败：{exc}",
                })
            finally:
                # turn_end 是前端解除该轮等待的信号，必须发，否则前端一直等。
                # ★ 必须带 message_id：前端改成 Map 管理多个并发轮次后，
                #   靠它知道是哪一条请求结束了；没有它就无法支持连续发送。
                await _safe_send(websocket, {
                    "type": "turn_end",
                    "sender_id": sender_id,
                    "message_id": message_id,
                })

    except WebSocketDisconnect:
        # 前端主动关闭，正常退出
        pass
