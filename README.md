# CodeFlow · 本地垂直 AI 代码助手（课程实验专用）

> 面向高校计算机专业学生的**本地离线代码助手** Demo，挑战杯参赛作品。
> 技术栈：**Python FastAPI + Gradio + CCSwitch 网关 + Ollama 推理底座 + DeepSeek-Coder 6.7B**。

## 0. 一句话讲清项目定位

**本项目不训练、不微调任何大模型。** 模型权重来自公开的 DeepSeek-Coder 6.7B，由 Ollama 在本地加载推理。
CodeFlow 做的是**上层工程化**——把「学生的实验题目」翻译成「模型能稳定执行的结构化任务」，具体是四件事：

| 我们做的 | 具体内容 |
|---|---|
| 提示词封装 | 7 套课程模板 + 1 个通用问答，每套内含角色设定 + 输出契约（代码/要点/常见错误/测试用例） |
| 模型调度 | CCSwitch 网关统一入口，支持 base / instruct 双模型热切换 |
| 失败处理 | 首字超时、断流超时、模型别名兜底、网关挂掉自动切 Ollama 直连 |
| 垂直场景 | C 实验、SQL 实验、数据结构、Python 绘图、Bug 修复、逐行解释、实验报告 |

答辩时可以这样一句话概括：**「底座不是我们的，场景是我们的。」**

---

## 1. 文件结构

```
CodeFlow/
├── start_codeflow.bat   # 一键启动：后端 + 前端 + 自动开浏览器
├── stop_codeflow.bat    # 一键停止：释放 8000 / 7860
├── main_api.py          # 后端：模板库 + 模型调度 + SSE 流式接口
├── gradio_front.py      # 前端：Gradio 可视化界面
├── requirements.txt     # Python 依赖
└── README.md            # 本文件（启动顺序 / 演示脚本 / 故障排查）
```

---

## 2. 环境要求

| 组件 | 版本 | 检查命令 |
|---|---|---|
| Python | 3.10 - 3.13 | `python --version` |
| Ollama | ≥ 0.3 | `ollama --version` |
| CC Switch | ≥ 4.0 | 任务栏托盘图标 |
| 显卡 | 6GB+ 显存（6.7B Q4 约需 4-5GB） | `nvidia-smi` |

模型准备（首次需要，共约 7.6GB）：

```bash
ollama pull deepseek-coder:6.7b-instruct
ollama pull deepseek-coder:6.7b-base
```

---

## 3. 安装依赖

```bash
cd F:\CodeFlow

python -m venv .venv
.venv\Scripts\activate                # Windows
# source .venv/bin/activate           # Linux / macOS

pip install -r requirements.txt
```

国内网络慢可以换镜像：

```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

---

## 4. 启动顺序（务必按 1→2→3→4）

> **最省事的方式：双击 `start_codeflow.bat`**
>
> 脚本会按顺序自动完成：检查 Python 与依赖 → 探测 Ollama（没开就尝试拉起）→
> 探测 CC Switch → 启动后端 → 等健康检查通过 → 启动前端 → 浏览器自动打开。
> 后端和前端各占一个独立窗口，报错直接看得到；关掉启动器窗口不影响服务。
>
> 停止服务：双击 `stop_codeflow.bat`（或命令行 `start_codeflow.bat stop`）。
>
> 唯一前置条件是 **Ollama 能跑**。如果你要一步步控制、或者想看清每一步的输出，
> 就继续按下面的 1→2→3→4 手动来。

### 第 1 步：启动 Ollama（推理底座）

```bash
ollama serve
```

保持这个终端窗口不要关。验证：

```bash
ollama list
# 应能看到 deepseek-coder:6.7b-instruct 与 deepseek-coder:6.7b-base
```

> Windows 上 Ollama 装好后通常已开机自启，托盘有羊驼图标就说明在跑，此时直接用即可。

#### ⚠️ 必做调优：把上下文降到 4096（实测速度差 10 倍）

这是本项目在实际机器上踩到的最大的坑，**直接影响答辩能不能流畅演示**。

DeepSeek-Coder 6.7B 是 32 层、32 个 KV 头的模型，**每个 token 的 KV 缓存约 0.5MB**。
默认上下文 16384 时，KV 缓存要 8GB，而 RTX 4060 只有 8GB 显存 —— 模型被迫把一半层放到
CPU 上跑。实测数据（本机 RTX 4060 Laptop 8GB）：

| 配置 | 加载情况 | 显存 | 生成速度 |
|---|---|---|---|
| 默认（num_ctx=16384） | `52%/48% CPU/GPU` | 12 GB（含内存） | **5.6 tok/s**（一段 C 代码要 125 秒） |
| 调优后（num_ctx=4096） | `100% GPU` | 5.0 GB | **54 tok/s**（同样内容约 12 秒） |

**操作步骤**：先退出托盘里的 Ollama（右键 → Quit），然后在终端里执行：

```bat
set OLLAMA_CONTEXT_LENGTH=4096
set OLLAMA_FLASH_ATTENTION=1
set OLLAMA_KV_CACHE_TYPE=q8_0
ollama serve
```

验证是否生效：

```bash
ollama ps
# PROCESSOR 一列应显示 100% GPU，CONTEXT 应为 4096
```

> 想保留更长上下文可以改成 6144（多占约 0.5GB 显存，仍能全量上 GPU）。
> 本项目模板的 `max_tokens` 最大 2560，配合 4096 上下文足够用。
>
> 如果不想每次开终端，把上面三行写进一个 `start_ollama.bat`，以后双击它启动即可。


### 第 2 步：启动 CC Switch 网关（统一模型入口）

1. 双击桌面 **CC Switch**；
2. 打开 **设置 → 本地代理**，把监听端口改成 **8787**，打开开关；
3. 在供应商列表里选中 **Ollama / Local Ollama**（baseURL 指向 `http://127.0.0.1:11434/v1`）；
4. 验证网关是否活着：

```bash
curl http://127.0.0.1:8787/v1/models
```

返回 JSON 里能看到 `deepseek-coder:6.7b-instruct` 就算通了。

> **说明**：如果 CC Switch 的代理端口改不了（部分版本固定 15721），
> 直接设置环境变量后启动后端即可，代码无需修改：
> `set CCSWITCH_BASE_URL=http://127.0.0.1:15721/v1`（Windows）
> `export CCSWITCH_BASE_URL=http://127.0.0.1:15721/v1`（Linux/macOS）
>
> **即使网关没起来，Demo 也不会挂**：后端启动时会探测 8787，不通就自动切到 Ollama 的
> `http://127.0.0.1:11434/v1`，界面状态栏会显示当前生效的是哪条链路。

### 第 3 步：启动后端 API

```bash
cd F:\CodeFlow
.venv\Scripts\activate
python main_api.py
```

看到下面几行就成功了：

```
-----------------------------
CodeFlow API starting
  CCSwitch (primary) : http://127.0.0.1:8787/v1
  Ollama   (fallback): http://127.0.0.1:11434/v1
  probe CCSwitch ONLINE  ...
  probe Ollama   ONLINE  ...
-----------------------------
Uvicorn running on http://127.0.0.1:8000
```

接口文档：<http://127.0.0.1:8000/docs>

### 第 4 步：启动 Gradio 前端

**另开一个终端**（第 3 步的窗口不要关）：

```bash
cd F:\CodeFlow
.venv\Scripts\activate
python gradio_front.py
```

浏览器自动打开 <http://127.0.0.1:7860>，顶部状态栏出现 🟢 就说明全链路打通。

### 建议：答辩前先预热模型

模型首次加载要 30-60 秒，**上台前先打一次预热**，避免第一次提问卡住冷场：

```bash
curl "http://127.0.0.1:8000/api/warmup?model=deepseek-coder:6.7b-instruct"
```

---

## 5. 接口说明

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/api/health` | 网关健康检查，返回当前生效后端与延迟 |
| GET | `/api/templates` | 获取模板列表（7 套实验模板 + 1 个通用问答，含描述与示例） |
| GET | `/api/models` | 获取可选模型，并标注本机是否已安装 |
| POST | `/api/generate` | 阻塞式生成，一次性返回完整结果 |
| POST | `/api/generate/stream` | **SSE 流式生成**，前端使用这个 |
| GET | `/api/warmup` | 预热模型，把权重读进显存 |

请求示例：

```bash
curl -X POST http://127.0.0.1:8000/api/generate ^
  -H "Content-Type: application/json" ^
  -d "{\"template_id\":\"c_lab\",\"model\":\"deepseek-coder:6.7b-instruct\",\"user_input\":\"输入10个整数冒泡排序\"}"
```

统一错误结构（前端会把 `hint` 直接展示给学生）：

```json
{
  "ok": false,
  "error": {
    "code": "TIMEOUT_FIRST_TOKEN",
    "message": "等待首字超过 90 秒",
    "hint": "模型首次加载需要把权重读进显存……"
  }
}
```

---

## 6. 答辩演示脚本（照着念就行）

### 演示 1：C 语言实验（主打垂直场景）

- **模板**：C语言实验
- **模型**：`deepseek-coder:6.7b-instruct`
- **输入**：

```
写一个 C 语言实验：从键盘输入 10 个整数存入数组，用冒泡排序升序输出，
再统计其中的奇偶数个数。要求使用函数封装排序逻辑，并在 main 中完成输入输出。
```

- **讲解词**：模板不是简单拼接 prompt，而是约定了输出契约——先给能直接 `gcc` 编译的完整代码，
  再给实验要点、常见错误、测试用例。学生拿到的不是一段代码，而是一份能交作业的实验材料。
- **预期**：Markdown 四级结构，代码块带语法高亮，约 40-90 行。

### 演示 2：Bug 修复（主打"教学价值"）

- **模板**：Bug修复
- **输入**：

```c
#include <stdio.h>
int main() {
    int i, sum;
    for (i = 1; i <= 100; i++) {
        sum += i;
    }
    printf("%d", sum);
    return 0;
}
```

- **讲解词**：注意它没有直接甩一份新代码，而是先定位（`sum` 未初始化）、
  再讲根本原因（栈上局部变量是随机值）、再给最小 diff、最后才给完整代码，
  并补上防御性建议。这个顺序是提示词里硬约束的。
- **预期**：能准确指出 `int sum;` 未初始化为 0 是根因。

### 演示 3：模型切换对比（主打"可调度"）

- **模板**：代码逐行解释，**输入相同**，先跑 `instruct`，再跑 `base`。
- **讲解词**：同一个问题，instruct 版完整按四段式结构回答；
  base 版是预训练模型，更倾向"续写"而不是"听话执行"。这就是我们做模型路由的意义——
  不同任务匹配不同底座，这个切换只改一个参数，由 CCSwitch 网关完成。
- **预期**：output 结构差异明显，肉眼可见。

### 演示 4（可选）：断网证明本地化

拔掉网线 / 关掉 Wi-Fi，再跑一次演示 1。**照样出结果**——这就是"本地离线"的证据。

---

## 7. 常见故障排查

### ① 端口被占用

**现象**：`[Errno 10048] error while attempting to bind on address ('127.0.0.1', 8000)`

```bash
# 查谁占了 8000
netstat -ano | findstr :8000
# 按 PID 结束（把 12345 换成实际 PID）
taskkill /PID 12345 /F
```

或直接换端口启动：

```bash
set API_PORT=8010 && python main_api.py
set UI_PORT=7861 && python gradio_front.py     # 注意：此时前端要指向新后端
set CODEFLOW_API=http://127.0.0.1:8010
```

7860 被占（常见于上次 Gradio 没退干净）同理处理。

### ② 显存不足

**现象**：生成中途报 `out of memory`、`CUDA error`，或速度突然从 20 字/秒掉到 1 字/秒。

```bash
nvidia-smi                 # 看显存占用，8GB 卡跑 6.7B Q4 应占 4-5GB
ollama ps                  # 看当前加载了哪些模型
```

处理办法（按优先级）：

0. **先把上下文降到 4096**（见第 4 节第 1 步），这一条通常就能解决 90% 的显存问题；
1. 关掉浏览器里吃显存的页面、其它 AI 工具、游戏；
2. 让 Ollama 只加载一个模型、只跑一个并发（重启终端前先设置）：
   ```bat
   set OLLAMA_MAX_LOADED_MODELS=1
   set OLLAMA_NUM_PARALLEL=1
   ollama serve
   ```
3. 换更小的量化版本：`ollama pull deepseek-coder:1.3b`，然后把界面模型名改成它；
4. 演示时把 `max_tokens` 降下来（模板里默认 2048，可改小）。

### ③ CCSwitch 连接失败

**现象**：界面顶部显示 🔴，或者报 `BACKEND_UNREACHABLE`。

逐条排查：

```bash
# 1) CC Switch 进程在不在
tasklist | findstr /I "cc-switch"

# 2) 8787 在不在监听
netstat -ano | findstr :8787

# 3) 网关通不通
curl http://127.0.0.1:8787/v1/models

# 4) 绕过网关，确认 Ollama 本身没问题
curl http://127.0.0.1:11434/v1/models
```

- 第 3 步失败但第 4 步成功 → 网关没起或端口不是 8787，去 CC Switch 设置里打开本地代理 / 改端口，
  或用 `CCSWITCH_BASE_URL` 指向正确端口；
- 第 4 步也失败 → Ollama 没跑，回到第 1 步；
- 401/403 → 检查 CC Switch 里该供应商的 API Key（Ollama 填任意值如 `ollama` 即可）。

> 兜底机制：两分钟后端会自动重探一次；界面点「刷新状态」可立即重探。

### ④ 超时

| 现象 | 原因 | 处理 |
|---|---|---|
| 首字等很久（>90s） | 模型冷启动，权重要从磁盘读进显存 | 提前跑 `/api/warmup`；或调大 `FIRST_TOKEN_TIMEOUT` |
| 生成中途断流 | 显存不足触发换页、网关主动断开 | 见 ②；缩短需求 |
| 报 `TIMEOUT_READ` | 单次读取超过 180 秒 | 调大 `READ_TIMEOUT`，或让模型少写点 |

可调参数（启动前用 `set 变量=值` 设置）：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `CCSWITCH_BASE_URL` | `http://127.0.0.1:8787/v1` | 主网关地址 |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434/v1` | 兜底地址 |
| `CONNECT_TIMEOUT` | 10 | 建连超时（秒） |
| `FIRST_TOKEN_TIMEOUT` | 90 | 首字超时（秒） |
| `READ_TIMEOUT` | 180 | 断流超时（秒） |
| `API_PORT` / `UI_PORT` | 8000 / 7860 | 服务端口 |
| `CODEFLOW_API` | `http://127.0.0.1:8000` | 前端要连的后端地址 |

### ⑤ 前端界面空白 / 下拉框是空的

后端没起来时前端会退化成本地内置模板列表（仍能显示），但生成会报"连不上后端"。
先确认 `python main_api.py` 的窗口还在跑，再点界面上的「刷新状态」。

---

## 8. 与常见开源方案的差异（评委如果问"这有什么难的"）

我们参考了 GitHub 上若干 `gradio + ollama` 代码助手项目（如 `ollama-code-assistant`、
`codeninja` 等），它们普遍是**单文件直连 Ollama 原生 `/api/generate`**，存在三个问题：

1. 没有超时控制，模型卡住时页面会一直转圈；
2. 没有失败兜底，网关一挂整个 Demo 就废；
3. 提示词写在界面里，输出结构完全靠模型自由发挥，实验报告场景不可用。

CodeFlow 的改进：**OpenAI 兼容协议做统一抽象**（换底座不改代码）、
**双后端自动故障转移**、**首字/断流双超时**、**模板内固化输出契约**。

---

## 9. 让别人也能用（答辩 / 分发）

先说清楚一件事：**CC Switch 不是必需的**。后端启动时会探测 8787，连不上就自动
直连 Ollama；所以别人电脑上没装 CC Switch 完全不影响。真正绕不开的只有
"模型跑在谁机器上"，下面三条路线按需选。

### 路线 A：局域网共享（答辩现场推荐，别人零安装）

你的电脑跑全套服务，评委连同一个 WiFi，用浏览器打开你的地址。

```bash
start_codeflow.bat lan
```

脚本会把前端绑到 `0.0.0.0`，并在窗口里打印两行地址：

- `本机地址`：你自己用这个
- `局域网地址`：`http://192.168.x.x:7860`，把这个发给评委

如果评委打不开，多半是防火墙拦了，用**管理员身份**开一个命令行执行：

```bat
netsh advfirewall firewall add rule name=CodeFlow dir=in action=allow protocol=TCP localport=7860
```

答辩结束后想删掉规则：`netsh advfirewall firewall delete rule name=CodeFlow`。

> 这条路上，代码和题目传到**你的**电脑上推理，评委电脑只负责显示网页。
> 讲的时候强调"推理全程在本地完成，局域网只传界面"即可。

### 路线 B：公网临时链接（异地评委也能看）

```bash
start_codeflow.bat share
```

会生成一个 `https://xxxx.gradio.live` 的临时链接，有效期约 72 小时，
复制到任何一台能上网的电脑都能打开。原理和路线 A 一样——**推理仍然在你电脑上**，
隧道只转发网页内容，不上传题目或代码。

注意：这条链路依赖外网隧道，国内网络偶尔连不上 gradio.live。如果窗口里
没有出现公网链接，说明隧道没建立成功，直接改用路线 A，别在答辩现场调它。

### 路线 C：别人自己电脑完整跑（完全离线）

把整个 `CodeFlow` 文件夹拷给别人（**不要拷 `.venv`**，脚本会重建），
然后双击：

```bat
install_on_new_pc.bat
```

安装向导会依次做完：检查 Python → 建虚拟环境装依赖 → 检查/安装 Ollama →
下载模型。模型有两个选项：

| 选项 | 模型 | 体积 | 适用 |
|---|---|---|---|
| 1（默认） | `deepseek-coder:6.7b-instruct` | 约 3.8GB | 6GB+ 独显，效果最好 |
| 2 | `deepseek-coder:1.3b` | 约 800MB | 没独显也能跑，CPU 推理 |
| 3 | 两个都装 | 约 4.6GB | 现场对比"模型切换" |

装完后按窗口提示：先双击 `start_ollama_tuned.bat`（有独显必做，实测快约 10 倍），
再双击 `start_codeflow.bat`。全程不需要 CC Switch，也不需要改任何代码。

### 三种方式的取舍

| | 别人要装什么 | 网络要求 | 推理在哪里 | 适合 |
|---|---|---|---|---|
| A 局域网 | 什么都不装 | 同一 WiFi | 你的电脑 | 现场答辩，最稳 |
| B 公网链接 | 什么都不装 | 你能上外网 | 你的电脑 | 异地评委远程看 |
| C 自己装全套 | Ollama + 模型 | 仅下载时 | 别人的电脑 | 完全离线，评委自己试 |

### 文件清单（拷给别人时要带上的）

```
CodeFlow/
├── main_api.py
├── gradio_front.py
├── requirements.txt
├── README.md
├── start_codeflow.bat        一键启动
├── stop_codeflow.bat         一键停止
├── install_on_new_pc.bat     新电脑安装向导
└── start_ollama_tuned.bat    Ollama 调优启动
```

> 不要把 `.venv`、`.workbuddy`、`__pycache__` 拷给别人，它们要么体积大
> 或者与本机路径绑定，安装向导会重新生成需要的东西。
