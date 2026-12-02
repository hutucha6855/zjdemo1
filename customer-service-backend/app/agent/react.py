"""ReAct 循环：让模型自主「思考 → 调工具 → 看结果 → 再决定」，最多 N 轮。

这是把项目从 L1（单步决策）推到 L2（自主工具循环）的核心。

与原有剧本模式的区别：
- 剧本模式（task 轨道）：走哪条流程、调用哪个 Action、什么顺序，都由 YAML 写死；
- ReAct 模式（本模块）：只给模型「工具清单」，每一步调什么由模型自己决定，
  工具返回的结果（包括报错）作为下一轮的输入，模型据此调整策略——这就是反思。

安全边界：
- 只能调用 app/agent/tools.py 里注册的只读工具，写操作根本不在清单里；
- 最多 max_steps 轮，防止无限循环烧钱；
- 同一工具 + 同一参数连续重复 3 次即判定死循环，提前终止；
- 任何异常都转成错误观测交给模型，不向上抛，保证对话链路不断。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from loguru import logger

from app.agent.config import AgentConfig, get_agent_config
from app.agent.tools import execute_tool, list_tool_specs, tool_names
from app.domain.state import DialogueState
from app.infrastructure.llm_client import llm
from app.infrastructure.perf import mark, stage
from app.prompts.loader import load_prompt_template


@dataclass
class AgentStep:
    """一步「思考 + 工具调用 + 观测」。"""

    thought: str
    tool: str
    args: dict[str, Any]
    observation: str


@dataclass
class AgentResult:
    """一次 Agent 执行的最终结果。"""

    ok: bool
    answer: str = ""
    steps: list[AgentStep] = field(default_factory=list)
    reason: str = ""  # 失败原因：disabled / llm_error / max_steps / repeat / give_up

    @property
    def used_tools(self) -> list[str]:
        return [step.tool for step in self.steps if step.tool]


@dataclass
class _Decision:
    """模型单轮的决策解析结果。"""

    thought: str = ""
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    final: str = ""
    give_up: str = ""


def _parse_decision(raw: str) -> _Decision | None:
    """从模型输出里解析出决策 JSON。

    模型偶尔会带 markdown 代码块或前后废话，所以做三步清洗：
    去围栏 → 截取第一个 { 到最后一个 } → json.loads。解析不出来返回 None，
    由调用方当作「格式错误」消耗一轮，而不是直接失败。
    """
    if not raw:
        return None

    text = raw.strip()
    if text.startswith("```"):
        # 去掉 ```json ... ``` 这类围栏
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()

    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None

    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    decision = _Decision(thought=str(data.get("thought") or ""))
    decision.final = str(data.get("final") or "").strip()
    decision.give_up = str(data.get("give_up") or "").strip()
    decision.tool = str(data.get("tool") or "").strip()
    args = data.get("args")
    decision.args = args if isinstance(args, dict) else {}
    return decision


class ReActAgent:
    """自主工具调用的执行器。"""

    def __init__(self, config: AgentConfig | None = None) -> None:
        self.config = config or get_agent_config()

    async def run(self, user_query: str, state: DialogueState | None = None) -> AgentResult:
        """执行一次 ReAct 循环。任何情况下都返回 AgentResult，不抛异常。"""
        if not self.config.enabled:
            return AgentResult(ok=False, reason="disabled")
        if not user_query or not user_query.strip():
            return AgentResult(ok=False, reason="empty_query")

        history: list[AgentStep] = []
        last_signature = ""
        repeat_count = 0

        for step in range(1, self.config.max_steps + 1):
            try:
                raw = await self._call_llm(user_query, state, history, step)
            except Exception as exc:  # LLM 挂了：交给上层回落澄清，不影响对话
                logger.warning("[agent] 第 {} 轮 LLM 调用失败：{}", step, exc)
                return AgentResult(ok=False, steps=history, reason=f"llm_error:{exc.__class__.__name__}")

            decision = _parse_decision(raw)

            # 解析失败：把「格式错误」当成一次观测喂回去，让模型自己纠正（也是一种反思）
            if decision is None:
                logger.info("[agent] 第 {} 轮输出无法解析，要求模型重试", step)
                history.append(AgentStep(thought="", tool="", args={}, observation="输出不是合法 JSON，请严格按协议只输出一个 JSON 对象"))
                continue

            # 终止条件一：模型认为信息够了
            if decision.final:
                mark(agent_steps=len(history), agent_tools=",".join(s.tool for s in history if s.tool) or "none")
                return AgentResult(ok=True, answer=decision.final, steps=history)

            # 终止条件二：模型主动放弃（交给上层澄清 / 转人工）
            if decision.give_up:
                logger.info("[agent] 模型放弃：{}", decision.give_up)
                return AgentResult(ok=False, steps=history, reason=f"give_up:{decision.give_up}")

            # 既没 final 也没工具名：视为协议违规
            if not decision.tool or decision.tool not in tool_names():
                history.append(AgentStep(
                    thought=decision.thought,
                    tool=decision.tool,
                    args=decision.args,
                    observation=f"工具 {decision.tool or '(空)'} 不在可用清单内，请从清单中选择",
                ))
                continue

            # 死循环保护：同一工具 + 同一参数连续重复
            signature = f"{decision.tool}:{json.dumps(decision.args, sort_keys=True, ensure_ascii=False)}"
            if signature == last_signature:
                repeat_count += 1
                if repeat_count >= 2:
                    logger.warning("[agent] 检测到重复调用 {}，提前终止", signature)
                    return AgentResult(ok=False, steps=history, reason="repeat_call")
            else:
                repeat_count = 0
            last_signature = signature

            # 执行工具：超时也转成观测，让模型换策略
            with stage("agent_tool"):
                try:
                    observation = await asyncio.wait_for(
                        execute_tool(decision.tool, decision.args),
                        timeout=self.config.tool_timeout,
                    )
                except asyncio.TimeoutError:
                    observation = json.dumps(
                        {"ok": False, "error": "工具调用超时"}, ensure_ascii=False
                    )

            logger.info(
                "[agent] 第 {} 轮 tool={} args={} observation={}",
                step, decision.tool, decision.args, observation[:200],
            )
            history.append(AgentStep(
                thought=decision.thought,
                tool=decision.tool,
                args=decision.args,
                observation=observation,
            ))
            mark(agent_steps=len(history))

        logger.info("[agent] 达到最大轮数 {} 仍未完成", self.config.max_steps)
        return AgentResult(ok=False, steps=history, reason="max_steps")

    async def _call_llm(
        self,
        user_query: str,
        state: DialogueState | None,
        history: list[AgentStep],
        step: int,
    ) -> str:
        """调一次 LLM，拿到本轮决策 JSON 原文。"""
        prompt = PromptTemplate.from_template(
            template=load_prompt_template("agent_react"),
            template_format="jinja2",
        )
        chain = prompt | llm | StrOutputParser()

        with stage("agent_llm", slow_ms=8000):
            return await chain.ainvoke({
                "tools_json": json.dumps(list_tool_specs(), ensure_ascii=False, indent=2),
                "context_json": self._build_context(state),
                "history_text": self._format_history(history),
                "user_query": user_query,
                "step": step,
                "max_steps": self.config.max_steps,
            })

    @staticmethod
    def _build_context(state: DialogueState | None) -> str:
        """把当前对话状态压缩成给模型看的上下文（只取对工具有用的部分）。"""
        if state is None:
            return "{}"

        context: dict[str, Any] = {}

        focused = getattr(state, "focused_object", None)
        if focused is not None:
            context["focused_object"] = {
                "type": focused.type,
                "id": focused.id,
                "title": getattr(focused, "title", ""),
            }

        active_task = getattr(state, "active_task", None)
        if active_task is not None:
            context["active_task"] = {
                "flow_id": getattr(active_task, "flow_id", ""),
                "slots": dict(getattr(active_task, "slots", {}) or {}),
            }

        session = state.current_session() if hasattr(state, "current_session") else None
        if session is not None:
            turns = getattr(session, "turns", [])[-2:]
            recent = []
            for turn in turns:
                message = getattr(turn, "user_message", None)
                text = getattr(message, "text", "") if message else ""
                if text:
                    recent.append(text)
            if recent:
                context["recent_user_messages"] = recent

        return json.dumps(context, ensure_ascii=False, default=str)

    @staticmethod
    def _format_history(history: list[AgentStep]) -> str:
        """把已执行步骤渲染成文本，供下一轮参考。"""
        if not history:
            return "（还没有执行任何步骤）"
        lines = []
        for index, step in enumerate(history, 1):
            if step.tool:
                lines.append(f"第{index}步：调用 {step.tool}，参数 {json.dumps(step.args, ensure_ascii=False)}")
                lines.append(f"　　结果：{step.observation}")
            else:
                lines.append(f"第{index}步：{step.observation}")
        return "\n".join(lines)


_agent: ReActAgent | None = None


def get_agent() -> ReActAgent:
    """懒加载单例。"""
    global _agent
    if _agent is None:
        _agent = ReActAgent()
    return _agent
