import asyncio
import uuid
from dataclasses import asdict
from fastapi import APIRouter, Request

from app.api.schemas import ChatRequest, ChatResponse, ChatBotMessage, ChatObject, ChatMessageResponse
from app.domain.messages import UserMessage, FocusedObject, MessageType, ProcessResult, ChatHistoryMessage
from app.engine.dialogue_engine import DialogueEngine
from app.infrastructure.perf import start_trace, stage
from app.repository.dialogue_state_repository import DialogueStateRepository, get_session_factory
from app.service.dialogue_service import DialogueService

router = APIRouter()


# # 测试fastapi是否能正常使用
# @router.get("/hello")
# def hello(msg:str):
#     print("hello", msg)
#     return {"msg": "world"}
#
#
# # 用于测试 接收ChatRequest 对象的数据
# @router.post("/get_request")
# def getRequest(chat_request: ChatRequest):
#     print("接收数据成功")
#     print(chat_request)
#
#     return {"msg": "接收成功"}

@router.post("/api/chat")
async def get_chat(chat_request: ChatRequest, request: Request):
    # 开一个请求级计时器，后续各层的 stage 都会记到它上面，最后汇总成一行日志
    start_trace(chat_request.sender_id)

    print(chat_request)

    # 将传入的ChatRequest对象，转换成user_message对象
    user_message = build_user_message(chat_request)
    print("=======user_message:  ", user_message)


    #=============================
    # 创建service对象
    # 加载repository对象和DialogueEngine对象
    # 这一段包含了数据库连接池创建和流程 yml 加载，单独计时看它占多少
    with stage("repo_init", slow_ms=500):
        dialogue_service = DialogueService(
            engine=DialogueEngine.get_dialogue_engine(),
            session_factory=getattr(request.app.state, "session_factory", None) or get_session_factory(),
        )

    # 调用service层的业务处理方法
    process_result = await dialogue_service.process_message(user_message)

    # ChatResponse对象
    response = build_chat_response(process_result)

    return response



@router.get("/api/chat/history", response_model=ChatMessageResponse)
async def get_chat_history(sender_id: str, request: Request):
    """读取指定用户的全部历史消息，按会话顺序摊平成 user/bot 列表给前端。

    前端 fetchChatHistory() 直接取 data.messages 渲染，所以这里必须返回扁平列表，
    而不是 Turns 嵌套结构。消息来源仍是 dialogue_states 里的 state_json。
    """
    factory = getattr(request.app.state, "session_factory", None) or get_session_factory()

    async with factory() as session:
        repository = DialogueStateRepository(session)
        state = await repository.load_state(sender_id)

    messages: list[dict] = []
    for session_obj in state.sessions:
        for turn in session_obj.turns:
            # 用户消息：文本或卡片对象都转成一条 bot 可识别的扁平结构
            user_msg = turn.user_message
            messages.append(asdict(ChatHistoryMessage(
                session_id=session_obj.session_id,
                role="user",
                text=user_msg.text,
                object=user_msg.object,
            )))

            # 机器人可能一次回多条，逐条摊平
            for bot_msg in turn.bot_messages:
                messages.append(asdict(ChatHistoryMessage(
                    session_id=session_obj.session_id,
                    role="bot",
                    text=bot_msg.text,
                    object=bot_msg.object,
                )))

    return ChatMessageResponse(sender_id=sender_id, messages=messages)


# 将ChatRequest 对象转换成UserMessage
def build_user_message(chat_request: ChatRequest)->UserMessage:
    object = chat_request.object

    if object is None:
        # 说明传入的是一个文本
        type = MessageType.TEXT
    else:
        # 说明传入的是一个卡片对象
        type = MessageType.OBJECT

        object = FocusedObject(
            id = object.id,
            type = object.type,
            title = object.title,
            attributes=object.attributes,
        )

    user_message = UserMessage(
        sender_id=chat_request.sender_id,
        message_id=str(uuid.uuid4()),
        type=type,
        text=chat_request.text,
        object=object
    )

    return user_message


# 将ProcessResult转换成ChatResponse
def build_chat_response(process_result:ProcessResult) -> ChatResponse:
    # 先获取对应的list数据
    messages = process_result.messages

    chat_messages = []

    for bot_message in messages:
        obj = bot_message.object
        chat_obj = None
        # 判断obj是否是空值，如果不是，则创建新对象
        if obj is not None:
            chat_obj = ChatObject(
                id = obj.id,
                type = obj.type,
                title = obj.title,
                attributes=obj.attributes,
            )

        # 创建    ChatBotMessage对象
        chat_bot_message = ChatBotMessage(
            text=bot_message.text,
            object=chat_obj,
            sources=bot_message.sources
        )

        chat_messages.append(chat_bot_message)

    # 创建响应对象并返回
    chat_response = ChatResponse(
        sender_id=process_result.sender_id,
        message_id=process_result.message_id,
        messages=chat_messages
    )

    return chat_response

