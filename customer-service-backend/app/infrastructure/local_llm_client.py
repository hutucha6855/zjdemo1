"""本地小模型（Qwen3-0.6B）客户端。

只给「闲聊轨道」用：闲聊不涉及业务数据，用本地模型可以省下远程 API 调用，
同时把 DeepSeek 的额度和延迟留给任务、知识问答这些更要紧的轨道。
其他轨道仍然走 app/infrastructure/llm_client.py 里的远程 llm。
"""
from __future__ import annotations

import asyncio
import os
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import dotenv
from loguru import logger

# app/infrastructure/local_llm_client.py -> parents[2] 就是项目根目录
PROJECT_ROOT = Path(__file__).resolve().parents[2]

dotenv.load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class LocalLlmConfig:
    model_path: str          # 本地 Qwen 模型目录
    device: str              # 推理设备：cpu / cuda
    max_new_tokens: int      # 单次最多生成多少个 token（闲聊不需要太长）
    temperature: float       # 采样温度，0 表示贪心解码
    timeout: int             # 单次推理超时秒数，超时降级到远程模型


def _resolve_local_model_path(raw: str) -> str:
    """定位本地 Qwen 模型目录。

    查找顺序：配置的绝对路径 -> 项目根下的相对路径 -> 项目根 models/ 下任意 *qwen* 目录。
    """
    candidates: list[Path] = []
    p = Path(raw)
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.append(PROJECT_ROOT / p)

    for candidate in candidates:
        if (candidate / "config.json").exists():
            return str(candidate)

    models_dir = PROJECT_ROOT / "models"
    if models_dir.is_dir():
        for candidate in sorted(models_dir.glob("*qwen*")):
            if (candidate / "config.json").exists():
                return str(candidate)

    raise FileNotFoundError(
        "没有找到本地 Qwen 模型，请检查 .env 中的 LOCAL_LLM_MODEL_PATH。\n"
        f"当前配置：{raw}\n"
        f"已尝试：{[str(c) for c in candidates]}，以及 {models_dir} 下的 *qwen* 目录。"
    )


@lru_cache(maxsize=1)
def get_local_llm_config() -> LocalLlmConfig:
    return LocalLlmConfig(
        model_path=_resolve_local_model_path(os.getenv("LOCAL_LLM_MODEL_PATH", "models/Qwen3-0.6B")),
        device=os.getenv("LOCAL_LLM_DEVICE", "cpu"),
        max_new_tokens=int(os.getenv("LOCAL_LLM_MAX_NEW_TOKENS", "96")),
        temperature=float(os.getenv("LOCAL_LLM_TEMPERATURE", "0.7")),
        timeout=int(os.getenv("LOCAL_LLM_TIMEOUT", "60")),
    )


def is_local_llm_enabled() -> bool:
    """闲聊是否启用本地模型。配置成 false 时闲聊也回落到 DeepSeek。"""
    return os.getenv("LOCAL_LLM_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")


# 本地小模型的 system 提示。
# 说明：为什么不让它直接用 chitchat_respond.jinja2 那份长模板？
# 0.6B 的小模型对"整段指令 + 用户原话 + 助手回复："这种续写式 prompt 容易误解，
# 会复述用户的话。改成人设放 system、用户原话放 user 的标准对话结构后行为才稳定。
LOCAL_CHITCHAT_SYSTEM_PROMPT = (
    "你是一个中文电商客服助手，语气自然、友好、简洁。\n"
    "如果用户是在打招呼，就自然回一句中文问候；\n"
    "如果用户问你是谁，就说明你是“电商助手”；\n"
    "如果是基于最近对话的简单社交问题，直接自然回答；\n"
    "不要主动切回业务办理，除非用户明确提出电商诉求。\n"
    "只输出你要对用户说的话，不要复述用户的原话，不要输出思考过程，一两句话即可。\n\n"
    # 0.6B 小模型对 few-shot 示例非常敏感，给两个例子能明显抑制"复读用户"的倾向
    "示例：\n"
    "用户：今天好累啊\n"
    "你：辛苦啦～忙了一整天吧？先歇会儿，喝口水缓缓。\n"
    "用户：你是谁呀\n"
    "你：我是电商助手，有什么可以帮你的吗？"
)


class LocalChatModel:
    """Qwen3-0.6B 的推理封装，内部用 chat template 组织对话。"""

    def __init__(self, config: LocalLlmConfig) -> None:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self._torch = torch
        self.config = config

        # Windows 下 torch 默认只用一半 CPU 线程，这里按核数显式设定，推理速度能接近翻倍
        try:
            torch.set_num_threads(max(1, min(os.cpu_count() or 4, 8)))
        except RuntimeError:
            pass  # 线程数已初始化时不允许再设置，忽略即可

        # 加载分词器：Qwen3 自带 chat_template，能把 messages 渲染成模型认识的对话格式
        self.tokenizer = AutoTokenizer.from_pretrained(config.model_path)
        # CPU 上用 float32 推理；bfloat16 模型权重直接放 CPU 上会非常慢
        self.model = AutoModelForCausalLM.from_pretrained(
            config.model_path,
            dtype=torch.float32,
            low_cpu_mem_usage=True,
        )
        self.model.to(config.device)
        self.model.eval()  # 切到推理模式，关闭 dropout

        logger.info(
            "本地闲聊模型加载完成：{} (device={}, 参数量≈{:.1f}M)",
            config.model_path,
            config.device,
            sum(p.numel() for p in self.model.parameters()) / 1_000_000,
        )

    def _build_inputs(self, system_prompt: str, user_content: str):
        """把 system + user 两段文本渲染成 Qwen3 的对话输入。"""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        try:
            # enable_thinking=False：关闭 Qwen3 的「思考过程」，闲聊不需要，还能省一半生成量
            text = self.tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=False,
            )
        except TypeError:
            # 兜底：个别版本的 chat_template 不支持 enable_thinking 参数
            text = self.tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
        return self.tokenizer(text, return_tensors="pt").to(self.model.device)

    def chat(self, system_prompt: str, user_content: str, max_new_tokens: int | None = None) -> str:
        """同步推理，返回模型的回复文本。"""
        inputs = self._build_inputs(system_prompt, user_content)

        generate_kwargs = {
            "max_new_tokens": max_new_tokens or self.config.max_new_tokens,
            "repetition_penalty": 1.15,  # 重复惩罚调高一些，小模型很容易复读用户原话
            "pad_token_id": self.tokenizer.eos_token_id,
        }
        if self.config.temperature > 0:
            generate_kwargs.update(
                do_sample=True,
                temperature=self.config.temperature,
                top_p=0.9,
            )
        else:
            generate_kwargs.update(do_sample=False)

        with self._torch.inference_mode():  # 不建计算图，省内存也更快
            output_ids = self.model.generate(**inputs, **generate_kwargs)

        # 只取新生成的部分，去掉输入 prompt 对应的 token
        generated = output_ids[0][inputs["input_ids"].shape[-1]:]
        answer = self.tokenizer.decode(generated, skip_special_tokens=True)

        # Qwen3 偶尔会残留空的 think 标签，清掉再返回
        return answer.replace("思考过程", "").strip()

    async def achat(self, system_prompt: str, user_content: str, max_new_tokens: int | None = None) -> str:
        """异步包装：推理是 CPU 阻塞操作，丢到线程池，避免卡住 FastAPI 事件循环。"""
        return await asyncio.to_thread(self.chat, system_prompt, user_content, max_new_tokens)

    def warmup(self) -> None:
        """预热：跑一次只生成 1 个 token 的推理。

        只加载权重是不够的——实测首次 generate 还有 20 秒以上的一次性开销
        （算子初始化、内存池分配），不提前吃掉的话，第一个闲聊用户就要干等这么久。
        """
        self.chat("你是一个助手。", "你好", max_new_tokens=1)


_model: LocalChatModel | None = None
_lock = threading.Lock()


def get_local_llm() -> LocalChatModel:
    """懒加载单例：第一次闲聊时才加载模型（约 1.5G 权重，耗时几秒）。"""
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                _model = LocalChatModel(get_local_llm_config())
    return _model
