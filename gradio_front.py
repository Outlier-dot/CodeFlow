"""
CodeFlow - Gradio front end.

A deliberately plain, presentation-friendly UI for the defence demo:
two dropdowns (course template / model), one requirement box, one large
streaming output panel and a one-click copy button.

STARTUP ORDER (do not change):
    1) Start Ollama                     -> ollama serve
    2) Start CCSwitch gateway           -> http://127.0.0.1:8787/v1/chat/completions
    3) Start the backend API            -> python main_api.py       (:8000)
    4) Start this front end             -> python gradio_front.py   (:7860)

This file only talks to the local FastAPI service; it never calls the model
directly, which keeps the layering clean for the judging panel.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import gradio as gr
import httpx

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

API_BASE = os.getenv("CODEFLOW_API", "http://127.0.0.1:8000").rstrip("/")
UI_HOST = os.getenv("UI_HOST", "127.0.0.1")
UI_PORT = int(os.getenv("UI_PORT", "7860"))

# The launcher script waits for the port to accept connections and then opens
# the browser itself, so it sets UI_INBROWSER=0 to avoid a duplicate tab.
UI_INBROWSER = os.getenv("UI_INBROWSER", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)

# Share the local UI through a temporary Gradio tunnel so people on another
# network can use the demo without installing anything on their own machine.
# Inference NEVER leaves this computer: the tunnel only relays the web UI.
UI_SHARE = os.getenv("UI_SHARE", "0").strip().lower() in ("1", "true", "yes", "on")

# The launcher polls this file to display the public URL in its own console.
SHARE_URL_FILE = Path(__file__).resolve().with_name(".codeflow_public_url")

DEFAULT_MODEL = "deepseek-coder:6.7b-instruct"

# Local fallbacks so the page still renders if the API is momentarily down.
FALLBACK_TEMPLATES = [
    ("C语言实验", "c_lab"),
    ("SQL数据库实验", "sql_lab"),
    ("数据结构实验", "data_structure"),
    ("Python实验绘图", "python_plot"),
    ("Bug修复", "bug_fix"),
    ("代码逐行解释", "code_explain"),
    ("实验报告辅助生成", "report_assist"),
    ("自由提问（通用）", "free_chat"),
]

FALLBACK_MODELS = [
    ("DeepSeek-Coder 6.7B Instruct（指令版·对话问答）", "deepseek-coder:6.7b-instruct"),
    ("DeepSeek-Coder 6.7B Base（基础版·续写补全）", "deepseek-coder:6.7b-base"),
    ("DeepSeek-Coder 1.3B（轻量版·无显卡可用）", "deepseek-coder:1.3b"),
]

# Ready-to-demo prompts. Clicking one fills template + input in a single move.
EXAMPLES = [
    [
        "c_lab",
        "写一个 C 语言实验：从键盘输入 10 个整数存入数组，用冒泡排序升序输出，"
        "再统计其中的奇偶数个数。要求使用函数封装排序逻辑，并在 main 中完成输入输出。",
    ],
    [
        "sql_lab",
        "设计一个学生选课数据库，包含学生表、课程表、选课表。要求："
        "1) 建表时设置主键与外键；2) 插入不少于 6 条测试数据；"
        "3) 查询每门课程的平均分与选课人数；4) 查询平均分大于 80 的课程。数据库用 MySQL 8。",
    ],
    [
        "bug_fix",
        "这段代码想求 1 到 100 的和，但运行输出 0，帮我找出问题并修复：\n"
        "#include <stdio.h>\n"
        "int main() {\n"
        "    int i, sum;\n"
        "    for (i = 1; i <= 100; i++) {\n"
        "        sum += i;\n"
        "    }\n"
        '    printf("%d", sum);\n'
        "    return 0;\n"
        "}",
    ],
    [
        "python_plot",
        "用 matplotlib 绘制实验数据折线图：x 取 1 到 10，y 分别是 x^2 和 x^3。"
        "要求中文标题与图例、网格线、坐标轴标签，最后保存为 exp_plot.png（300 dpi）。",
    ],
]

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

COPY_JS = """
(text) => {
    if (!text) {
        return text;
    }
    const fallback = () => {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); } catch (e) {}
        document.body.removeChild(ta);
    };
    if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).catch(fallback);
    } else {
        fallback();
    }
    return text;
}
"""

CSS = """
.gradio-container { max-width: 1180px !important; margin: 0 auto !important; }

#cf-title h1 {
    font-size: 30px;
    font-weight: 700;
    margin-bottom: 4px;
    letter-spacing: 0.5px;
}
#cf-sub { color: var(--body-text-color-subdued); font-size: 15px; margin-bottom: 6px; }
#cf-status {
    font-size: 14px;
    padding: 8px 14px;
    border-radius: 10px;
    background: var(--background-fill-secondary);
    border: 1px solid var(--border-color-primary);
}
#cf-output {
    min-height: 380px;
    max-height: 66vh;
    overflow-y: auto;
    padding: 16px 18px;
    border-radius: 12px;
    border: 1px solid var(--border-color-primary);
    background: var(--background-fill-primary);
    font-size: 15px;
    line-height: 1.7;
}
#cf-output pre {
    font-size: 13.5px !important;
    line-height: 1.55 !important;
}
#cf-output table { font-size: 14px; }
#cf-generate { min-height: 46px; font-size: 16px; font-weight: 600; }
#cf-copy, #cf-clear { min-height: 46px; }
#cf-meta { font-size: 13px; color: var(--body-text-color-subdued); min-height: 20px; }
"""


def _api_get(path: str, timeout: float = 5.0) -> dict | None:
    """Best-effort GET against the local API; returns None when unreachable."""
    try:
        resp = httpx.get(f"{API_BASE}{path}", timeout=timeout)
        if resp.status_code != 200:
            return None
        return resp.json()
    except (httpx.HTTPError, ValueError):
        return None


def _render_markdown(text: str, streaming: bool) -> str:
    """
    Render partial markdown safely.

    While generating, an unterminated code fence would swallow the rest of the
    page, so we close open fences and append a caret to signal "still typing".
    """
    if not text:
        return "_等待生成…_"
    if streaming:
        if text.count("```") % 2 == 1:
            return text + "\n```\n\n▌"
        return text + " ▌"
    return text


def _friendly_failure(title: str, detail: str, hint: str) -> str:
    return f"### ⚠️ {title}\n\n{detail}\n\n> 💡 **怎么办**：{hint}"


def check_health() -> tuple[str, gr.update, gr.update]:
    """Probe the API, then refresh both dropdowns from the live catalog."""
    health = _api_get("/api/health", timeout=6.0)
    if not health or not health.get("ok"):
        return (
            "🔴 **后端未连接** — 请先在终端运行 `python main_api.py`（默认 127.0.0.1:8000）",
            gr.update(),
            gr.update(),
        )

    data = health.get("data", {})
    backends = {b["name"]: b for b in data.get("backends", [])}
    active = data.get("active_backend")
    if not active:
        status = "🔴 **有网络但无可用模型服务** — 请启动 Ollama（11434）与 CCSwitch（8787）"
    else:
        parts = []
        for name in ("CCSwitch", "Ollama"):
            info = backends.get(name)
            if not info:
                continue
            icon = "🟢" if info.get("online") else "⚪"
            tag = "（主链路）" if name == active else ""
            parts.append(f"{icon} {name}{tag} `{info['url'].replace('/v1', '')}`")
        status = " &nbsp;·&nbsp; ".join(parts) + f" &nbsp;→&nbsp; 当前生效：**{active}**"

    template_update = gr.update()
    templates = _api_get("/api/templates")
    if templates and templates.get("ok"):
        template_update = gr.update(
            choices=[(t["name"], t["id"]) for t in templates["data"]],
        )

    model_update = gr.update()
    models = _api_get("/api/models")
    if models and models.get("ok"):
        choices = []
        for m in models["data"]:
            label = m["label"]
            if m.get("available") is False:
                fallback = m.get("fallback_model")
                label += f"（本机未安装，自动用 {fallback} 代替）" if fallback else "（本机未安装）"
            choices.append((label, m["id"]))
        model_update = gr.update(choices=choices)

    return status, template_update, model_update


# --------------------------------------------------------------------------- #
# Streaming generation
# --------------------------------------------------------------------------- #

def stream_generate(template_id: str, model_id: str, user_input: str):
    """
    Consume the backend SSE stream and yield (markdown, raw_text, meta).

    Yields progressively so the audience sees the model "typing", which is the
    whole point of the live demo.
    """
    if not user_input or not user_input.strip():
        yield (
            _friendly_failure(
                "还没有输入内容",
                "请先在「你的需求」里写下实验题目、要求，或者粘贴要调试的代码。",
                "也可以点击页面下方的示例，一键填入一个完整题目。",
            ),
            "",
            "",
        )
        return

    payload = {
        "template_id": template_id or "free_chat",
        "model": model_id or DEFAULT_MODEL,
        "user_input": user_input.strip(),
    }

    started = time.perf_counter()
    buffer: list[str] = []
    meta_line = "⏳ 正在唤醒本地模型（首次加载约 20-60 秒，之后每次 2-5 秒）…"
    yield ("_⏳ 正在连接本地模型服务…_", "", meta_line)

    last_render = 0.0
    first_token_at: float | None = None
    backend_name = ""
    template_name = ""
    served_model = payload["model"]

    try:
        timeout = httpx.Timeout(connect=10.0, read=600.0, write=60.0, pool=10.0)
        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "POST", f"{API_BASE}/api/generate/stream", json=payload
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", "ignore")
                    try:
                        err = json.loads(body).get("error", {})
                    except ValueError:
                        err = {}
                    yield (
                        _friendly_failure(
                            err.get("message", f"后端返回 HTTP {resp.status_code}"),
                            f"```\n{body[:500]}\n```",
                            err.get("hint", "检查后端控制台日志。"),
                        ),
                        "",
                        "",
                    )
                    return

                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue

                    kind = event.get("type")

                    if kind == "meta":
                        backend_name = event.get("backend", "")
                        served_model = event.get("model", served_model)
                        template_name = event.get("template", template_name)
                        continue

                    if kind == "delta":
                        if first_token_at is None:
                            first_token_at = time.perf_counter()
                        buffer.append(event.get("text", ""))
                        now = time.perf_counter()
                        # Throttle UI updates to ~12 fps to keep Gradio smooth.
                        if now - last_render >= 0.08:
                            last_render = now
                            elapsed = now - started
                            meta_line = (
                                f"🧩 {template_name} &nbsp;·&nbsp; "
                                f"🤖 `{served_model}` &nbsp;·&nbsp; "
                                f"🛰 {backend_name or '本地'} &nbsp;·&nbsp; "
                                f"⏱ {elapsed:.1f}s &nbsp;·&nbsp; 📝 {sum(len(b) for b in buffer)} 字"
                            )
                            yield (
                                _render_markdown("".join(buffer), streaming=True),
                                "",
                                meta_line,
                            )
                        continue

                    if kind == "error":
                        partial = "".join(buffer)
                        msg = _friendly_failure(
                            event.get("message", "生成失败"),
                            (f"已生成的内容如下（可能不完整）：\n\n{partial[:1200]}" if partial else ""),
                            event.get("hint", "请检查本地模型服务状态后重试。"),
                        )
                        yield (msg, partial, f"❌ {event.get('code', 'ERROR')}")
                        return

                    if kind == "done":
                        elapsed = event.get("elapsed_ms", int((time.perf_counter() - started) * 1000)) / 1000
                        chars = event.get("chars", len("".join(buffer)))
                        speed = chars / elapsed if elapsed > 0 else 0
                        ttft = (first_token_at - started) if first_token_at else 0
                        meta_line = (
                            f"✅ 完成 &nbsp;·&nbsp; 🧩 {template_name} &nbsp;·&nbsp; "
                            f"🤖 `{served_model}` &nbsp;·&nbsp; 🛰 {backend_name} &nbsp;·&nbsp; "
                            f"⏱ 总耗时 {elapsed:.1f}s &nbsp;·&nbsp; ⚡ 首字 {ttft:.1f}s &nbsp;·&nbsp; "
                            f"📝 {chars} 字 &nbsp;·&nbsp; 🚀 {speed:.1f} 字/秒"
                        )
                        text = "".join(buffer)
                        if not text.strip():
                            yield (
                                _friendly_failure(
                                    "模型没有返回任何内容",
                                    "请求成功但响应为空。",
                                    "换一个模板或缩短问题后重试；base 模型对格式指令不敏感，建议切到 instruct 版。",
                                ),
                                "",
                                meta_line,
                            )
                            return
                        yield (_render_markdown(text, streaming=False), text, meta_line)
                        return

    except httpx.ConnectError:
        yield (
            _friendly_failure(
                "连不上后端接口",
                f"无法连接 `{API_BASE}`。",
                "先启动后端：`python main_api.py`，确认终端出现 `Uvicorn running on http://127.0.0.1:8000`。",
            ),
            "",
            "",
        )
        return
    except httpx.ReadTimeout:
        yield (
            _friendly_failure(
                "等待模型超时",
                "后端 10 分钟内没有返回数据。",
                "本地 6.7B 模型在 8GB 显存上生成大段代码较慢，请缩短需求；或查看 Ollama 日志确认是否卡在加载。",
            ),
            "",
            "",
        )
        return
    except Exception as exc:  # noqa: BLE001 - demo must never crash silently
        yield (
            _friendly_failure(
                "前端出现未预期错误",
                f"`{exc.__class__.__name__}: {exc}`",
                "把这段信息发给开发者；同时检查后端控制台是否有对应报错。",
            ),
            "",
            "",
        )
        return


def copy_notice(text: str) -> None:
    """Runs after the JS clipboard write; gives the audience a visual confirmation."""
    if not text:
        raise gr.Error("还没有可复制的内容，请先生成结果。")
    gr.Info("已复制到剪贴板，可以直接粘贴到实验报告里。")


def clear_all():
    return "", "", "", ""


# --------------------------------------------------------------------------- #
# UI
# --------------------------------------------------------------------------- #

def build_ui() -> gr.Blocks:
    with gr.Blocks(
        title="CodeFlow 本地AI代码助手 | 课程实验专用",
        theme=gr.themes.Soft(
            primary_hue="blue",
            neutral_hue="slate",
            # System fonts only: the demo must look right with no internet access.
            font=["system-ui", "Segoe UI", "Microsoft YaHei", "sans-serif"],
            font_mono=["Consolas", "Courier New", "monospace"],
        ),
        css=CSS,
        analytics_enabled=False,
    ) as demo:
        gr.Markdown(
            "# CodeFlow 本地AI代码助手 | 课程实验专用",
            elem_id="cf-title",
        )
        gr.Markdown(
            "面向高校计算机专业学生的**本地垂直代码助手**：全部推理在本机完成，代码与题目不出内网。"
            "本系统不训练模型，负责**提示词封装 + 模型调度 + 场景化输出**。",
            elem_id="cf-sub",
        )

        with gr.Row():
            status_md = gr.Markdown("正在检测本地模型服务…", elem_id="cf-status")
            refresh_btn = gr.Button("刷新状态", size="sm", scale=0, min_width=110)

        with gr.Row():
            template_dd = gr.Dropdown(
                choices=FALLBACK_TEMPLATES,
                value="c_lab",
                label="① 课程模板选择",
                info="不同模板对应不同的提示词与输出结构",
                scale=3,
            )
            model_dd = gr.Dropdown(
                choices=FALLBACK_MODELS,
                value=DEFAULT_MODEL,
                label="② 模型切换",
                info="base 偏续写补全，instruct 偏指令对话",
                scale=3,
            )

        user_input = gr.Textbox(
            label="③ 你的需求 / 题目 / 代码",
            placeholder=(
                "例如：写一个 C 语言实验，输入 10 个整数用冒泡排序升序输出并统计奇偶数个数。\n"
                "或者直接粘贴报错的代码，选择「Bug修复」模板。"
            ),
            lines=8,
            max_lines=18,
        )

        with gr.Row():
            generate_btn = gr.Button("🚀 开始生成", variant="primary", elem_id="cf-generate", scale=3)
            copy_btn = gr.Button("📋 一键复制输出内容", elem_id="cf-copy", scale=1)
            clear_btn = gr.Button("🧹 清空", elem_id="cf-clear", scale=1)

        meta_md = gr.Markdown("", elem_id="cf-meta")
        output_md = gr.Markdown("_生成结果会显示在这里…_", elem_id="cf-output")

        raw_state = gr.State("")

        with gr.Accordion("纯文本视图（便于手动复制或保存到实验报告）", open=False):
            raw_box = gr.Textbox(
                label="模型原始输出",
                lines=12,
                interactive=False,
                show_copy_button=True,
            )

        gr.Examples(
            examples=EXAMPLES,
            inputs=[template_dd, user_input],
            label="答辩演示示例（点击任意一行，自动填入模板与题目）",
            examples_per_page=4,
        )

        with gr.Accordion("这个 Demo 的技术边界（评委常问）", open=False):
            gr.Markdown(
                "- **不训练、不微调模型**：权重来自公开的 DeepSeek-Coder 6.7B，"
                "本项目做的是上层工程化。\n"
                "- **三层解耦**：Gradio 前端 → FastAPI 调度层 → CCSwitch 网关 → Ollama 推理底座。\n"
                "- **垂直价值在提示词**：7 套课程模板把「实验要求」转成「结构化输出」，"
                "包括代码、要点、常见错误、测试用例。\n"
                "- **工程鲁棒性**：首字超时保护、断流保护、模型别名兜底、"
                "网关不可用时自动切到 Ollama 直连。"
            )

        # ---- wiring ----
        demo.load(
            fn=check_health,
            outputs=[status_md, template_dd, model_dd],
        )
        refresh_btn.click(
            fn=check_health,
            outputs=[status_md, template_dd, model_dd],
        )
        generate_btn.click(
            fn=stream_generate,
            inputs=[template_dd, model_dd, user_input],
            outputs=[output_md, raw_state, meta_md],
        )
        # Keep the plain-text panel in sync with the streamed result.
        raw_state.change(fn=lambda t: t, inputs=[raw_state], outputs=[raw_box])
        copy_btn.click(
            fn=copy_notice,
            inputs=[raw_state],
            outputs=None,
            js=COPY_JS,
        )
        clear_btn.click(
            fn=clear_all,
            outputs=[user_input, output_md, raw_state, meta_md],
        )

    return demo


if __name__ == "__main__":
    ui = build_ui()
    ui.queue(default_concurrency_limit=4, max_size=16)
    result = ui.launch(
        server_name=UI_HOST,
        server_port=UI_PORT,
        inbrowser=UI_INBROWSER,
        share=UI_SHARE,
        show_error=True,
        quiet=False,
    )
    if UI_SHARE:
        try:
            public_url = (
                result[2] if isinstance(result, (tuple, list))
                else getattr(result, "share_url", None)
            )
            if public_url:
                SHARE_URL_FILE.write_text(str(public_url), encoding="utf-8")
                print(f"* Public URL written to: {SHARE_URL_FILE.name}")
        except Exception as exc:
            print(f"* Could not record the public URL: {exc}")
