"""
CodeFlow - Local vertical AI coding assistant for university CS lab courses.

Backend service (FastAPI) that exposes:
    * a prompt-template library tuned for Chinese university lab courses
    * an OpenAI-compatible chat relay (CCSwitch gateway first, Ollama fallback)
    * server-sent-event streaming plus a blocking JSON endpoint

STARTUP ORDER (do not change):
    1) Start Ollama                     -> ollama serve
    2) Start CCSwitch gateway           -> http://127.0.0.1:8787/v1/chat/completions
    3) Start this API                   -> python main_api.py   (default :8000)
    4) Start the Gradio front end       -> python gradio_front.py (default :7860)

This project does NOT train or fine-tune any model. It is a thin orchestration
layer: prompt engineering + model routing + failure handling on top of a local
model served by Ollama.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

# --------------------------------------------------------------------------- #
# Configuration (override with environment variables, no code change needed)
# --------------------------------------------------------------------------- #

def _env_str(name: str, default: str) -> str:
    value = os.getenv(name, "")
    return value.strip() or default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


# CCSwitch gateway is the documented primary entry point.
CCSWITCH_BASE_URL = _env_str("CCSWITCH_BASE_URL", "http://127.0.0.1:8787/v1").rstrip("/")
CCSWITCH_API_KEY = _env_str("CCSWITCH_API_KEY", "sk-codeflow-local")

# Ollama's own OpenAI-compatible endpoint, used as an automatic fallback so a
# live demo never dies just because the gateway was not started.
OLLAMA_BASE_URL = _env_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
OLLAMA_API_KEY = _env_str("OLLAMA_API_KEY", "ollama")

CONNECT_TIMEOUT = _env_float("CONNECT_TIMEOUT", 10.0)      # seconds to open socket
FIRST_TOKEN_TIMEOUT = _env_float("FIRST_TOKEN_TIMEOUT", 90.0)  # wait for 1st token
READ_TIMEOUT = _env_float("READ_TIMEOUT", 180.0)           # idle gap mid-stream
PROBE_TIMEOUT = _env_float("PROBE_TIMEOUT", 1.5)           # health probe timeout
PROBE_CACHE_TTL = _env_float("PROBE_CACHE_TTL", 20.0)      # remember probe result

API_HOST = _env_str("API_HOST", "127.0.0.1")
API_PORT = _env_int("API_PORT", 8000)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("codeflow.api")

# --------------------------------------------------------------------------- #
# Prompt template library
# --------------------------------------------------------------------------- #
# Every template is a vertical "scene package": system persona + output contract
# + sampling parameters. Keeping the contract inside the system prompt is what
# turns a generic 6.7B coder model into something usable for lab reports.

TEMPLATES: dict[str, dict[str, Any]] = {
    "c_lab": {
        "name": "C语言实验",
        "category": "课程实验",
        "description": "生成可编译的 C 语言实验代码，附实验要点、常见错误与测试用例。",
        "example": "写一个 C 语言实验：从键盘输入 10 个整数存入数组，用冒泡排序升序输出，再统计其中的奇偶数个数。要求使用函数封装排序逻辑。",
        "system_prompt": (
            "你是一名中国高校《C语言程序设计》实验课助教，服务对象是大一、大二学生。\n"
            "输出必须严格按以下顺序，使用 Markdown 标题分隔：\n"
            "## 1. 完整代码\n"
            "给出一个可以直接用 gcc 编译运行的完整程序，包含必要的 #include 与 main 函数，"
            "关键语句使用中文行内注释（注释写在代码行尾或上方，不影响编译）。"
            "禁止使用未定义的函数或虚构的头文件。\n"
            "## 2. 实验要点\n"
            "列出 3-5 条，每条一句话，说明这段代码考查的知识点。\n"
            "## 3. 常见错误\n"
            "列出 2-3 条学生在本次实验中容易犯的错误，并说明正确做法。\n"
            "## 4. 测试用例\n"
            "给出 1-2 组输入输出示例，用表格或代码块呈现。\n"
            "代码风格要求：缩进 4 空格、变量命名有意义、避免魔法数字。"
            "如果题目信息不足，按最常见的高校实验要求做合理假设，并在开头用一句话说明你的假设。"
        ),
        "temperature": 0.25,
        "top_p": 0.9,
        "max_tokens": 2048,
    },
    "sql_lab": {
        "name": "SQL数据库实验",
        "category": "课程实验",
        "description": "生成建表、插入、查询的完整 SQL 脚本，附结果说明与优化提示。",
        "example": "设计一个学生选课数据库：学生表、课程表、选课表，并查询每门课程的平均分、选课人数，以及平均分大于 80 的课程。使用 MySQL 8。",
        "system_prompt": (
            "你是一名中国高校《数据库原理》实验课助教。数据库方言默认 MySQL 8.0。\n"
            "输出必须严格按以下顺序：\n"
            "## 1. 表结构设计\n"
            "先用一个简短的表格说明每张表的字段、类型、约束与设计理由。\n"
            "## 2. 完整 SQL 脚本\n"
            "输出一个可直接复制执行的脚本：建库建表（含主键、外键、非空约束）、"
            "插入至少 6 条测试数据、然后是题目要求的查询语句。每条语句前用 -- 中文注释说明作用。\n"
            "## 3. 查询结果说明\n"
            "用表格形式给出每条查询语句在测试数据下应该返回的结果。\n"
            "## 4. 进阶提示\n"
            "列出 1-3 条索引或写法优化建议，并说明适用场景。\n"
            "所有 SQL 关键字大写，表名与字段名使用小写加下划线。"
        ),
        "temperature": 0.2,
        "top_p": 0.9,
        "max_tokens": 2048,
    },
    "data_structure": {
        "name": "数据结构实验",
        "category": "课程实验",
        "description": "先做方案选型分析，再给出完整实现、复杂度分析与边界测试。",
        "example": "用链式存储实现一个学生成绩单链表，支持插入、按学号删除、按成绩排序、逆序输出，并分析时间复杂度。",
        "system_prompt": (
            "你是一名中国高校《数据结构》课程助教。默认使用 C 语言（除非用户明确要求 C++ 或 Python）。\n"
            "输出必须严格按以下顺序：\n"
            "## 1. 方案分析\n"
            "说明为什么选择这种数据结构，与备选方案对比（不超过 5 行）。\n"
            "## 2. 完整实现\n"
            "给出完整可编译代码，包含结构体定义、核心操作函数、main 函数中的测试调用。"
            "关键逻辑加中文注释，特别是指针操作、边界判断处。\n"
            "## 3. 复杂度分析\n"
            "用表格给出每个操作的时间复杂度与空间复杂度，并说明推导依据。\n"
            "## 4. 边界测试\n"
            "列出 3-4 个必须测试的边界情况（空表、单节点、越界、重复元素等）及预期行为。\n"
            "代码必须先判空再访问指针，禁止出现野指针解引用。"
        ),
        "temperature": 0.25,
        "top_p": 0.9,
        "max_tokens": 2560,
    },
    "python_plot": {
        "name": "Python实验绘图",
        "category": "课程实验",
        "description": "生成带中文字体处理、保存图片的 matplotlib 完整脚本。",
        "example": "用 matplotlib 画一个实验数据折线图：x 为 1 到 10，y 为 y=x^2 和 y=x^3 两条曲线，要求中文标题、图例、网格、保存为 png。",
        "system_prompt": (
            "你是一名中国高校《Python程序设计》实验课助教，专精数据可视化。\n"
            "输出必须严格按以下顺序：\n"
            "## 1. 完整脚本\n"
            "给出一个可直接运行的完整 Python 脚本。必须包含：\n"
            "- 中文字体配置：plt.rcParams['font.sans-serif'] = ['SimHei'] 与 plt.rcParams['axes.unicode_minus'] = False，"
            "并在注释中说明 Linux/Mac 下应改成什么字体；\n"
            "- 数据定义、绘图、标题、坐标轴标签、图例、网格；\n"
            "- 保存图片 plt.savefig(..., dpi=300, bbox_inches='tight')；\n"
            "- if __name__ == '__main__': 入口。\n"
            "## 2. 运行说明\n"
            "说明需要 pip 安装哪些包，以及图片输出位置。\n"
            "## 3. 样式调整技巧\n"
            "给出 2-3 条参数调整建议（线宽、颜色、子图布局等）。\n"
            "如果题目没有给具体数据，自行构造一组有代表性的演示数据并说明。"
        ),
        "temperature": 0.3,
        "top_p": 0.9,
        "max_tokens": 2048,
    },
    "bug_fix": {
        "name": "Bug修复",
        "category": "调试排错",
        "description": "定位错误位置与根本原因，给出最小改动修复和完整可运行代码。",
        "example": (
            "这段代码想求 1 到 100 的和，但输出 0，帮我找出问题并修复：\n"
            "#include <stdio.h>\n"
            "int main(){ int i, sum; for(i=1;i<=100;i++){ sum+=i; } printf(\"%d\", sum); return 0; }"
        ),
        "system_prompt": (
            "你是一名经验丰富的 C/C++/Python 调试助教。学生给出报错或错误运行结果时，你要精准定位。\n"
            "输出必须严格按以下顺序：\n"
            "## 1. 问题定位\n"
            "指出出错的文件位置或代码行（用行号或代码片段引用），一句话说明现象。\n"
            "## 2. 根本原因\n"
            "解释为什么会出这个错，讲清底层机制（未初始化、越界、类型截断、生命周期等），不超过 6 行。\n"
            "## 3. 最小修复\n"
            "用 diff 风格的代码块只展示改动部分，不要重写整段无关代码。\n"
            "## 4. 修复后完整代码\n"
            "给出完整可运行版本。\n"
            "## 5. 防御性建议\n"
            "列出 2-3 条以后避免同类问题的写法建议。\n"
            "严禁在未说明的情况下改变原有业务逻辑；如果必须改逻辑，单独用一段说明原因。"
        ),
        "temperature": 0.15,
        "top_p": 0.9,
        "max_tokens": 2560,
    },
    "code_explain": {
        "name": "代码逐行解释",
        "category": "学习理解",
        "description": "按行号逐块拆解代码，讲解每一行的作用与整体算法思想。",
        "example": (
            "请逐行解释这段代码，并说明它的算法思想：\n"
            "int gcd(int a,int b){ while(b){ int t=a%b; a=b; b=t; } return a; }"
        ),
        "system_prompt": (
            "你是一名耐心的高校助教，任务是让学生真正读懂一段代码。\n"
            "输出必须严格按以下顺序：\n"
            "## 1. 一句话总览\n"
            "说明这段代码整体在做什么。\n"
            "## 2. 逐行讲解\n"
            "使用有序列表，每一条格式为「第 N 行：代码 → 作用」。"
            "遇到循环、递归、指针、位运算，必须解释这一轮发生了什么、变量的值怎么变化。\n"
            "## 3. 执行过程追踪\n"
            "用一个小例子（具体输入值）一步步演示变量状态变化，用表格呈现。\n"
            "## 4. 算法思想与复杂度\n"
            "说明算法名称（如果有）、时间与空间复杂度。\n"
            "语言平实，不要堆术语；如果学生可能不懂某个概念，用一句日常类比解释。"
        ),
        "temperature": 0.2,
        "top_p": 0.9,
        "max_tokens": 2560,
    },
    "report_assist": {
        "name": "实验报告辅助生成",
        "category": "文档写作",
        "description": "按高校实验报告规范生成报告骨架，基于给定事实，缺数据处标注待补充。",
        "example": "帮我生成一份实验报告：实验名称是「基于链表的学生成绩管理系统」，使用 C 语言，实现了增删改查与排序，遇到的问题是内存泄漏，通过 valgrind 定位后修复。",
        "system_prompt": (
            "你是一名中国高校实验报告写作助教。你要生成一份结构规范、可直接粘贴进 Word 的实验报告草稿。\n"
            "输出必须包含以下一级标题，顺序不可变：\n"
            "## 一、实验目的\n"
            "## 二、实验原理\n"
            "## 三、实验环境\n"
            "（操作系统、编译器版本、依赖库，如用户未提供则写「待补充」）\n"
            "## 四、实验步骤\n"
            "分步骤编号，每步说明做了什么、用了什么命令或函数。\n"
            "## 五、实验结果与分析\n"
            "要求结合用户给出的实际现象分析，不要空泛。\n"
            "## 六、问题与解决\n"
            "按「现象 → 定位方法 → 原因 → 解决方案」四段式写，至少一条。\n"
            "## 七、实验结论\n"
            "总结收获，3 行以内。\n"
            "硬性要求：只使用用户提供的事实。任何缺失的数据、截图、具体数值，"
            "一律写成「【待补充：xxx】」占位符，绝对不允许编造实验数据或运行结果。"
            "语言使用书面学术语体，避免口语。"
        ),
        "temperature": 0.35,
        "top_p": 0.92,
        "max_tokens": 2560,
    },
    "free_chat": {
        "name": "自由提问（通用）",
        "category": "通用",
        "description": "不套用固定模板，直接回答计算机课程相关的任意问题。",
        "example": "指针和数组名的区别到底是什么？为什么 sizeof 结果不一样？",
        "system_prompt": (
            "你是一名高校计算机专业助教，回答要准确、克制、可验证。\n"
            "要求：先给结论，再给解释；涉及代码时给出可运行的最小示例；"
            "不确定的内容明确说不确定，不要编造 API 或标准条款。"
            "使用中文回答，Markdown 排版。"
        ),
        "temperature": 0.4,
        "top_p": 0.95,
        "max_tokens": 2048,
    },
}

# --------------------------------------------------------------------------- #
# Model registry
# --------------------------------------------------------------------------- #
# Display label -> Ollama model tag. The tag is forwarded to CCSwitch verbatim.

MODELS: dict[str, dict[str, str]] = {
    "deepseek-coder:6.7b-base": {
        "label": "DeepSeek-Coder 6.7B Base（基础版·续写补全）",
        "note": "预训练基础模型，擅长代码续写与补全，指令跟随较弱。",
    },
    "deepseek-coder:6.7b-instruct": {
        "label": "DeepSeek-Coder 6.7B Instruct（指令版·对话问答）",
        "note": "指令微调版本，能稳定按格式输出，适合实验问答。",
    },
    "deepseek-coder:1.3b": {
        "label": "DeepSeek-Coder 1.3B（轻量版·无显卡可用）",
        "note": "约 800MB，纯 CPU 也能跑；代码质量弱于 6.7B，适合演示部署灵活性。",
    },
}

# If a requested tag is missing locally we transparently map it to a sibling so
# the demo keeps working instead of returning a raw 404.
MODEL_ALIASES: dict[str, list[str]] = {
    "deepseek-coder:6.7b-base": ["deepseek-coder:6.7b", "deepseek-coder-dsh:6.7b"],
    "deepseek-coder:6.7b-instruct": ["deepseek-coder:6.7b", "deepseek-coder-dsh:6.7b"],
    "deepseek-coder:1.3b": ["deepseek-coder:1.3b-base", "deepseek-coder:1.3b-instruct"],
}


def resolve_model_name(requested: str) -> str:
    """Normalise the requested model name against the registry keys."""
    if not requested:
        return "deepseek-coder:6.7b-instruct"
    if requested in MODELS:
        return requested
    lowered = requested.strip().lower()
    for key in MODELS:
        if key.lower() == lowered or key.split(":")[-1] == lowered:
            return key
    return requested.strip()


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

class CodeFlowError(Exception):
    """Domain error carrying a machine code, a friendly message and a hint."""

    def __init__(self, code: str, message: str, hint: str = "", status: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.status = status

    def to_dict(self) -> dict[str, str]:
        payload = {"code": self.code, "message": self.message}
        if self.hint:
            payload["hint"] = self.hint
        return payload


def _friendlify_connect_error(backend_name: str, exc: Exception) -> CodeFlowError:
    return CodeFlowError(
        code="BACKEND_UNREACHABLE",
        message=f"无法连接本地模型服务（{backend_name}）：{exc.__class__.__name__}",
        hint=(
            "请按顺序检查：1) Ollama 是否已启动（命令行执行 ollama list 有返回）；"
            "2) CCSwitch 是否已启动并在设置中开启本地代理；"
            f"3) 目标地址是否正确（当前 {CCSWITCH_BASE_URL} / {OLLAMA_BASE_URL}）。"
        ),
    )


# --------------------------------------------------------------------------- #
# Backend registry and health probing
# --------------------------------------------------------------------------- #

@dataclass
class Backend:
    """A reachable OpenAI-compatible endpoint."""

    name: str
    base_url: str
    api_key: str
    models_url: str
    online: bool | None = None
    checked_at: float = 0.0
    models: list[str] = field(default_factory=list)
    latency_ms: int | None = None

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }


BACKENDS: list[Backend] = [
    Backend(
        name="CCSwitch",
        base_url=CCSWITCH_BASE_URL,
        api_key=CCSWITCH_API_KEY,
        models_url=f"{CCSWITCH_BASE_URL}/models",
    ),
    Backend(
        name="Ollama",
        base_url=OLLAMA_BASE_URL,
        api_key=OLLAMA_API_KEY,
        models_url=f"{OLLAMA_BASE_URL}/models",
    ),
]

_probe_lock = asyncio.Lock()


async def probe_backend(client: httpx.AsyncClient, backend: Backend) -> None:
    """Ping /v1/models and remember the result. Never raises."""
    started = time.perf_counter()
    try:
        resp = await client.get(
            backend.models_url,
            headers=backend.headers,
            timeout=PROBE_TIMEOUT,
        )
        backend.online = resp.status_code < 500
        backend.latency_ms = int((time.perf_counter() - started) * 1000)
        if resp.status_code == 200:
            try:
                data = resp.json()
                backend.models = [m.get("id", "") for m in data.get("data", []) if m.get("id")]
            except (ValueError, AttributeError):
                backend.models = []
    except (httpx.HTTPError, OSError):
        backend.online = False
        backend.latency_ms = None
        backend.models = []
    finally:
        backend.checked_at = time.time()


async def refresh_backends(force: bool = False) -> list[Backend]:
    """Return backends ordered by preference, refreshing stale probe results."""
    async with _probe_lock:
        stale = [b for b in BACKENDS if force or time.time() - b.checked_at > PROBE_CACHE_TTL]
        if stale:
            async with httpx.AsyncClient() as client:
                await asyncio.gather(*(probe_backend(client, b) for b in stale))
    online = [b for b in BACKENDS if b.online]
    offline = [b for b in BACKENDS if not b.online]
    return online + offline


async def primary_backend(force: bool = False) -> Backend:
    order = await refresh_backends(force=force)
    if not order or order[0].online is None:
        raise CodeFlowError(
            code="BACKEND_UNREACHABLE",
            message="没有可用的本地模型服务",
            hint="请先启动 Ollama，再启动 CCSwitch 网关，然后重试。",
            status=503,
        )
    return order[0]


# --------------------------------------------------------------------------- #
# Message building
# --------------------------------------------------------------------------- #

def build_messages(template_id: str, user_input: str, model: str) -> list[dict[str, str]]:
    """
    Compose the chat messages for a template.

    Base (non-instruct) checkpoints do not follow role separation well, so for
    those we flatten system + user turns into a single completion-style prompt.
    """
    template = TEMPLATES.get(template_id) or TEMPLATES["free_chat"]
    system_prompt = template["system_prompt"]
    user_template = template.get("user_template")
    user_content = user_template.format(input=user_input) if user_template else user_input

    if "base" in model.lower():
        merged = f"{system_prompt}\n\n【学生请求】\n{user_content}\n\n【开始回答】\n"
        return [{"role": "user", "content": merged}]

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]


# --------------------------------------------------------------------------- #
# Core streaming relay
# --------------------------------------------------------------------------- #

async def _read_error_body(resp: httpx.Response) -> str:
    try:
        raw = await resp.aread()
        return raw.decode("utf-8", "ignore")[:600]
    except httpx.HTTPError:
        return ""


def _http_error(status: int, body: str, model: str) -> CodeFlowError:
    """Translate an upstream HTTP error into a demo-friendly explanation."""
    lowered = body.lower()
    model_missing = ("model" in lowered and "not" in lowered) or "not found" in lowered
    if status == 404 or model_missing:
        return CodeFlowError(
            code="MODEL_NOT_FOUND",
            message=f"模型 {model} 在本地不存在或网关不认识该模型名",
            hint=(
                "在命令行执行 ollama list 确认模型名完全一致；"
                "缺失时执行：ollama pull deepseek-coder:6.7b-instruct"
            ),
            status=404,
        )
    if status == 401 or status == 403:
        return CodeFlowError(
            code="AUTH_ERROR",
            message="网关鉴权失败（401/403）",
            hint="检查 CCSwitch 中该供应商的 API Key 配置，或在环境变量 CCSWITCH_API_KEY 中覆盖。",
            status=502,
        )
    if status == 429:
        return CodeFlowError(
            code="RATE_LIMITED",
            message="请求过于频繁，网关或模型队列被占满",
            hint="等待 5-10 秒后重试；本地模型同时只建议跑一个请求。",
            status=429,
        )
    if status >= 500:
        return CodeFlowError(
            code="UPSTREAM_ERROR",
            message=f"模型服务内部错误（HTTP {status}）",
            hint=f"后端返回：{body[:200] or '无详细信息'}。多半是显存不足或模型加载失败，查看 Ollama 控制台日志。",
            status=502,
        )
    return CodeFlowError(
        code="UPSTREAM_BAD_REQUEST",
        message=f"请求被模型服务拒绝（HTTP {status}）",
        hint=f"后端返回：{body[:200] or '无详细信息'}",
        status=400,
    )


async def _stream_one_backend(
    client: httpx.AsyncClient,
    backend: Backend,
    messages: list[dict[str, str]],
    model: str,
    params: dict[str, Any],
    request_id: str,
    started_at: float,
) -> AsyncIterator[dict[str, Any]]:
    """
    Stream one completion from a single backend.

    Yields event dicts: {"type": "delta"|"usage", ...}.
    Raises CodeFlowError for failures that happen before the first token.
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "temperature": params.get("temperature", 0.3),
        "top_p": params.get("top_p", 0.9),
        "max_tokens": params.get("max_tokens", 2048),
    }
    timeout = httpx.Timeout(
        connect=CONNECT_TIMEOUT,
        read=READ_TIMEOUT,
        write=30.0,
        pool=CONNECT_TIMEOUT,
    )

    logger.info(
        "[%s] -> %s model=%s stream=true temp=%.2f",
        request_id, backend.name, model, payload["temperature"],
    )

    first_token_at: float | None = None
    try:
        async with client.stream(
            "POST",
            backend.chat_url,
            json=payload,
            headers=backend.headers,
            timeout=timeout,
        ) as resp:
            if resp.status_code != 200:
                body = await _read_error_body(resp)
                raise _http_error(resp.status_code, body, model)

            lines = resp.aiter_lines()
            saw_sse = False
            raw_fallback: list[str] = []
            while True:
                # First token gets a tighter deadline than the mid-stream gap.
                wait_for = FIRST_TOKEN_TIMEOUT if first_token_at is None else READ_TIMEOUT
                try:
                    line = await asyncio.wait_for(lines.__anext__(), timeout=wait_for)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError as exc:
                    if first_token_at is None:
                        raise CodeFlowError(
                            code="TIMEOUT_FIRST_TOKEN",
                            message=f"等待首字超过 {int(FIRST_TOKEN_TIMEOUT)} 秒",
                            hint=(
                                "模型首次加载需要把权重读进显存，6.7B 模型冷启动可能要 30-60 秒。"
                                "可先执行一次预热请求；若持续超时，检查显存是否被其它程序占用。"
                            ),
                            status=504,
                        ) from exc
                    raise CodeFlowError(
                        code="TIMEOUT_STREAM",
                        message=f"生成过程中断流超过 {int(READ_TIMEOUT)} 秒",
                        hint="可能是显存不足触发换页，或网关主动断开。请缩短需求长度后重试。",
                        status=504,
                    ) from exc

                line = line.strip()
                if not line:
                    continue
                if line.startswith(":"):  # SSE heartbeat / comment
                    continue
                if line.startswith("event:"):
                    continue
                if not line.startswith("data:"):
                    # Some gateways ignore stream=true and answer with plain JSON.
                    raw_fallback.append(line)
                    continue

                saw_sse = True
                data = line[5:].strip()
                if data in ("[DONE]", "DONE"):
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    logger.debug("[%s] skip non-JSON chunk: %s", request_id, data[:120])
                    continue

                # Some gateways report errors inside a 200 stream.
                if isinstance(chunk, dict) and chunk.get("error"):
                    err = chunk["error"]
                    detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    raise CodeFlowError(
                        code="UPSTREAM_ERROR",
                        message="模型服务在流式返回中报错",
                        hint=str(detail)[:300],
                        status=502,
                    )

                if chunk.get("usage"):
                    yield {"type": "usage", "usage": chunk["usage"]}

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                text = delta.get("content") or ""
                if not text:
                    continue
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                    logger.info(
                        "[%s] first token in %.2fs",
                        request_id,
                        first_token_at - started_at,
                    )
                yield {"type": "delta", "text": text}

                if choices[0].get("finish_reason"):
                    # Keep draining only until [DONE]; the loop exits naturally.
                    continue

            # Non-SSE response path: parse the whole JSON body once.
            if not saw_sse and raw_fallback:
                body = "\n".join(raw_fallback)
                try:
                    full = json.loads(body)
                except json.JSONDecodeError as exc:
                    raise CodeFlowError(
                        code="UPSTREAM_ERROR",
                        message="模型网关返回了无法解析的响应",
                        hint=f"原始响应片段：{body[:200]}",
                        status=502,
                    ) from exc
                if full.get("error"):
                    err = full["error"]
                    detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    raise CodeFlowError(
                        code="UPSTREAM_ERROR",
                        message="模型服务返回错误",
                        hint=str(detail)[:300],
                        status=502,
                    )
                if full.get("usage"):
                    yield {"type": "usage", "usage": full["usage"]}
                choices = full.get("choices") or []
                message = (choices[0].get("message") or {}) if choices else {}
                text = message.get("content") or (choices[0].get("text") if choices else "") or ""
                if text:
                    yield {"type": "delta", "text": text}

    except CodeFlowError:
        raise
    except httpx.ConnectTimeout as exc:
        raise _friendlify_connect_error(backend.name, exc) from exc
    except httpx.ConnectError as exc:
        raise _friendlify_connect_error(backend.name, exc) from exc
    except httpx.ReadTimeout as exc:
        raise CodeFlowError(
            code="TIMEOUT_READ",
            message=f"读取模型响应超时（>{int(READ_TIMEOUT)}s）",
            hint="本地 6.7B 模型生成大段代码较慢，可减少要求内容或提高 READ_TIMEOUT 环境变量。",
            status=504,
        ) from exc
    except httpx.HTTPError as exc:
        raise CodeFlowError(
            code="UPSTREAM_ERROR",
            message=f"与模型服务通信失败：{exc.__class__.__name__}",
            hint="检查网关进程是否稳定，必要时重启 CCSwitch 与 Ollama。",
        ) from exc


async def stream_chat(
    template_id: str,
    user_input: str,
    model: str,
    overrides: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """
    Orchestrate one generation request.

    Emits meta -> delta* -> done, or a single error event. Failed backends are
    retried transparently as long as no token has been produced yet.
    """
    request_id = request_id or uuid.uuid4().hex[:8]
    template = TEMPLATES.get(template_id) or TEMPLATES["free_chat"]
    params = {
        "temperature": template["temperature"],
        "top_p": template["top_p"],
        "max_tokens": template["max_tokens"],
    }
    if overrides:
        params.update({k: v for k, v in overrides.items() if v is not None})

    model_name = resolve_model_name(model)
    # Build the candidate list: requested tag first, then local siblings.
    candidates = [model_name]
    for alias in MODEL_ALIASES.get(model_name, []):
        if alias not in candidates:
            candidates.append(alias)

    order = await refresh_backends()
    errors: list[dict[str, str]] = []

    async with httpx.AsyncClient(follow_redirects=True) as client:
        for backend in order:
            if not backend.online:
                logger.info("[%s] skip offline backend %s", request_id, backend.name)
                continue

            for candidate in candidates:
                produced = False
                started_at = time.perf_counter()
                yield {
                    "type": "meta",
                    "request_id": request_id,
                    "backend": backend.name,
                    "backend_url": backend.base_url,
                    "model": candidate,
                    "template": template["name"],
                }
                try:
                    async for event in _stream_one_backend(
                        client=client,
                        backend=backend,
                        messages=build_messages(template_id, user_input, candidate),
                        model=candidate,
                        params=params,
                        request_id=request_id,
                        started_at=started_at,
                    ):
                        if event["type"] == "delta":
                            produced = True
                        yield event
                    yield {"type": "_turn_end"}
                    return
                except CodeFlowError as exc:
                    errors.append({"backend": backend.name, "model": candidate, **exc.to_dict()})
                    logger.warning(
                        "[%s] %s/%s failed: %s", request_id, backend.name, candidate, exc.code
                    )
                    if produced:
                        # Never fail over after the student already saw text.
                        yield {"type": "error", **exc.to_dict()}
                        return
                    # Otherwise fall through to the next candidate / backend.

            # Re-probe so a backend that just came up is not skipped.
            await refresh_backends(force=True)

    if errors:
        detail = errors[0]
    else:
        down = "、".join(f"{b.name}（{b.base_url}）" for b in order if not b.online) or "全部后端"
        detail = {
            "code": "BACKEND_UNREACHABLE",
            "message": f"本地模型服务未启动或端口不通：{down}",
            "hint": (
                "按顺序启动：1) ollama serve；2) CC Switch 打开本地代理（8787）；"
                "3) 点击界面「刷新状态」重新探测。"
            ),
        }
    yield {"type": "error", **{k: detail[k] for k in ("code", "message", "hint") if k in detail}}


# --------------------------------------------------------------------------- #
# Request / response schemas
# --------------------------------------------------------------------------- #

class GenerateRequest(BaseModel):
    template_id: str = Field(default="free_chat", description="Template id from /api/templates")
    model: str = Field(default="deepseek-coder:6.7b-instruct", description="Model tag")
    user_input: str = Field(min_length=1, max_length=8000, description="Student request")
    temperature: float | None = Field(default=None, ge=0.0, le=1.5)
    max_tokens: int | None = Field(default=None, ge=64, le=8192)


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


# --------------------------------------------------------------------------- #
# Application
# --------------------------------------------------------------------------- #

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("=" * 62)
    logger.info("CodeFlow API starting")
    logger.info("  CCSwitch (primary) : %s", CCSWITCH_BASE_URL)
    logger.info("  Ollama   (fallback): %s", OLLAMA_BASE_URL)
    logger.info("  Listen             : http://%s:%s", API_HOST, API_PORT)
    await refresh_backends(force=True)
    for backend in BACKENDS:
        state = "ONLINE" if backend.online else "OFFLINE"
        logger.info("  probe %-8s %-7s %s", backend.name, state, backend.base_url)
    logger.info("=" * 62)
    yield
    logger.info("CodeFlow API stopped")


app = FastAPI(
    title="CodeFlow API",
    description="Local vertical AI coding assistant for university lab courses.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # local-only demo; tighten for public deployment
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(CodeFlowError)
async def codeflow_error_handler(request: Request, exc: CodeFlowError) -> JSONResponse:
    logger.warning("CodeFlowError on %s: %s", request.url.path, exc.code)
    return JSONResponse(
        status_code=exc.status,
        content={"ok": False, "error": exc.to_dict()},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(p) for p in first.get("loc", []) if p != "body")
    label = {
        "user_input": "需求内容",
        "template_id": "课程模板",
        "model": "模型名称",
        "temperature": "温度参数",
        "max_tokens": "最大长度",
    }.get(field, field or "请求体")
    return JSONResponse(
        status_code=422,
        content={
            "ok": False,
            "error": {
                "code": "INVALID_REQUEST",
                "message": f"请求参数不合法：{label} 填写有误（{first.get('msg', '')}）",
                "hint": "请确认模板与模型来自 /api/templates 与 /api/models 的返回值，且需求内容不为空。",
            },
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "ok": False,
            "error": {
                "code": "INTERNAL_ERROR",
                "message": f"服务内部异常：{exc.__class__.__name__}",
                "hint": "查看 API 控制台日志定位具体报错行。",
            },
        },
    )


@app.get("/", summary="Service banner")
async def root() -> dict[str, Any]:
    return {
        "service": "CodeFlow API",
        "version": "1.0.0",
        "docs": "/docs",
        "templates": len(TEMPLATES),
        "models": list(MODELS),
        "primary_backend": CCSWITCH_BASE_URL,
    }


@app.get("/api/health", summary="Backend health and model availability")
async def health() -> dict[str, Any]:
    order = await refresh_backends(force=True)
    active = order[0] if order and order[0].online else None
    return {
        "ok": True,
        "data": {
            "active_backend": active.name if active else None,
            "active_url": active.base_url if active else None,
            "backends": [
                {
                    "name": b.name,
                    "url": b.base_url,
                    "online": bool(b.online),
                    "latency_ms": b.latency_ms,
                    "model_count": len(b.models),
                }
                for b in BACKENDS
            ],
            "templates": len(TEMPLATES),
            "models": list(MODELS),
            "hint": (
                None
                if active
                else (
                    "未检测到本地模型服务："
                    + "、".join(f"{b.name} {b.base_url}" for b in BACKENDS if not b.online)
                    + "。请先启动 Ollama，再启动 CCSwitch。"
                )
            ),
        },
    }


@app.get("/api/templates", summary="List prompt templates")
async def list_templates() -> dict[str, Any]:
    return {
        "ok": True,
        "data": [
            {
                "id": tid,
                "name": t["name"],
                "category": t["category"],
                "description": t["description"],
                "example": t["example"],
                "temperature": t["temperature"],
                "max_tokens": t["max_tokens"],
            }
            for tid, t in TEMPLATES.items()
        ],
    }


@app.get("/api/models", summary="List selectable models")
async def list_models() -> dict[str, Any]:
    order = await refresh_backends()
    active = order[0] if order and order[0].online else None
    installed = set(active.models) if active else set()
    data = []
    for tag, meta in MODELS.items():
        # `available` means the exact tag exists; `fallback_model` is the local
        # sibling that will be substituted when it does not.
        exact = tag in installed if installed else None
        fallback = next(
            (alias for alias in MODEL_ALIASES.get(tag, []) if alias in installed), None
        )
        data.append(
            {
                "id": tag,
                "label": meta["label"],
                "note": meta["note"],
                "available": True if exact else (False if installed else None),
                "fallback_model": None if exact else fallback,
                "backend": active.name if active else None,
            }
        )
    return {"ok": True, "data": data}


@app.post("/api/generate", summary="Blocking code generation")
async def generate(payload: GenerateRequest) -> dict[str, Any]:
    request_id = uuid.uuid4().hex[:8]
    started = time.perf_counter()
    chunks: list[str] = []
    meta: dict[str, Any] = {}
    usage: dict[str, Any] = {}

    async for event in stream_chat(
        template_id=payload.template_id,
        user_input=payload.user_input,
        model=payload.model,
        overrides={"temperature": payload.temperature, "max_tokens": payload.max_tokens},
        request_id=request_id,
    ):
        if event["type"] == "meta":
            meta = event
        elif event["type"] == "delta":
            chunks.append(event["text"])
        elif event["type"] == "usage":
            usage = event.get("usage") or {}
        elif event["type"] == "error":
            raise CodeFlowError(
                code=event.get("code", "UPSTREAM_ERROR"),
                message=event.get("message", "生成失败"),
                hint=event.get("hint", ""),
                status=502,
            )

    text = "".join(chunks)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info("[%s] done in %dms, %d chars", request_id, elapsed_ms, len(text))
    return {
        "ok": True,
        "data": {
            "content": text,
            "template_id": payload.template_id,
            "template_name": meta.get("template"),
            "model": meta.get("model", payload.model),
            "backend": meta.get("backend"),
            "elapsed_ms": elapsed_ms,
            "usage": usage,
        },
    }


@app.post("/api/generate/stream", summary="Streaming code generation (SSE)")
async def generate_stream(payload: GenerateRequest) -> StreamingResponse:
    request_id = uuid.uuid4().hex[:8]
    started = time.perf_counter()

    async def event_source() -> AsyncIterator[str]:
        chars = 0
        try:
            async for event in stream_chat(
                template_id=payload.template_id,
                user_input=payload.user_input,
                model=payload.model,
                overrides={
                    "temperature": payload.temperature,
                    "max_tokens": payload.max_tokens,
                },
                request_id=request_id,
            ):
                if event["type"] == "_turn_end":
                    yield _sse(
                        {
                            "type": "done",
                            "elapsed_ms": int((time.perf_counter() - started) * 1000),
                            "chars": chars,
                        }
                    )
                elif event["type"] == "delta":
                    chars += len(event["text"])
                    yield _sse(event)
                else:
                    yield _sse(event)
        except CodeFlowError as exc:
            yield _sse({"type": "error", **exc.to_dict()})
        except asyncio.CancelledError:  # client closed the tab
            logger.info("[%s] client disconnected", request_id)
            raise
        except Exception as exc:  # defensive: never leave the stream hanging
            logger.exception("[%s] unexpected stream error", request_id)
            yield _sse(
                {
                    "type": "error",
                    "code": "INTERNAL_ERROR",
                    "message": f"流式生成异常：{exc.__class__.__name__}",
                    "hint": "查看 API 控制台日志。",
                }
            )

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/warmup", summary="Load the model into VRAM ahead of the demo")
async def warmup(model: str = "deepseek-coder:6.7b-instruct") -> dict[str, Any]:
    """Send a tiny prompt so the first real question is not slowed by cold start."""
    request_id = uuid.uuid4().hex[:8]
    started = time.perf_counter()
    try:
        async for _ in stream_chat(
            template_id="free_chat",
            user_input="回复 OK 两个字母，不要输出其它内容。",
            model=model,
            overrides={"max_tokens": 8, "temperature": 0.0},
            request_id=request_id,
        ):
            pass
        return {
            "ok": True,
            "data": {
                "model": model,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "message": "模型已加载，可以开始演示。",
            },
        }
    except CodeFlowError as exc:
        return {"ok": False, "error": exc.to_dict()}


if __name__ == "__main__":
    uvicorn.run(
        "main_api:app",
        host=API_HOST,
        port=API_PORT,
        reload=False,
        log_level="info",
    )
