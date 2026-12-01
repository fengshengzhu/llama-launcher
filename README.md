# llama.cpp Launcher

一个用 Python + PySide6 编写的跨平台 llama.cpp 图形启动器：选择模型和 `llama-server` 可执行文件，勾选参数即可启动本地 OpenAI 兼容 API 服务。

## 功能

- **跨平台**：macOS / Windows / Linux 同一套代码，自动查找 `llama-server`。
- **现代界面**：渐变应用栏、卡片布局、五组参数标签页、实时命令预览、可拖动侧栏。
- **深色模式**：跟随系统 / 浅色 / 深色三档切换，切换后已有日志会重新着色。
- **参数预设**：5 个内置预设（均衡、低显存、高性能 GPU、长上下文、API 服务），支持另存、覆盖、删除以及 **JSON 导入 / 导出**。
- **自定义启动参数**：每个参数都有开关，未启用的行会置灰；支持按名称 / 说明 / 命令行标志搜索、仅看已启用、一键恢复默认；另有「额外参数」输入框可追加任意 flag，并带引号语法校验。
- **模型库**：扫描本地目录中的 `.gguf`，读取文件头元数据（参数量、量化类型、训练上下文、体积、Chat 模板），一键选用并给出保守的上下文建议；主界面模型状态也会直接显示这些信息。
- **参数同步**：读取当前 `llama-server --help`，标出本地已不被支持的 flag（避免升级 llama.cpp 后启动失败），并列出上游新增参数，可搜索、复制或一键追加到「额外参数」；结果缓存到配置目录 `upstream_params.json`。
- **对话测试**：内置窗口直接向 `/v1/chat/completions` 发流式请求，显示首 token 延迟与近似 tok/s，并可复制脱敏的 curl 接入示例 —— 验证「模型真能推理」，而不只是进程活着。
- **启动前校验**：GGUF 文件头魔数校验、端口占用预检、模型与可执行文件有效性检查。
- **运行管理**：一键启动/停止、带时间戳的分级彩色日志、运行计时、WebUI 快捷入口、`/health` 健康检查、复制启动命令。
- **稳定性**：单实例保护、窗口模式下的全局异常捕获（`crash.log`）、退出前同步停止子进程、损坏配置自动回退。
- **安全加固**：API Key 在命令预览 / 日志 / 剪贴板 / 预设导出中自动脱敏；监听地址校验拒绝 URL 注入；配置与预设文件限制大小、嵌套深度与字段长度。
- **配置持久化**：窗口位置、主题、路径、参数与预设保存在各平台标准配置目录。

## Windows 免安装版（推荐）

直接从 [GitHub Releases](https://github.com/fengshengzhu/llama-launcher/releases/latest) 下载 `LlamaLauncher.exe`，双击即可运行，无需安装 Python。把 `llama-server.exe` 放在 exe 同目录或 `bin/` 下会被自动检测，模型文件在界面中选择。

源码运行方式见下一节。

## macOS 免安装版（推荐）

从 [GitHub Releases](https://github.com/fengshengzhu/llama-launcher/releases/latest) 下载对应芯片的压缩包：

- Apple Silicon（M1/M2/M3/M4）：`LlamaLauncher-mac-arm64.zip`
- Intel Mac：`LlamaLauncher-mac-x86_64.zip`

解压后把 `LlamaLauncher.app` 拖进「应用程序」目录即可。`llama-server` 建议在界面中点击「浏览」手动选择，或设置环境变量 `LLAMA_SERVER_PATH`。

> 应用未经 Apple 签名与公证，首次打开可能提示「无法验证开发者」。可在「系统设置 → 隐私与安全性」中点「仍要打开」，或先执行 `xattr -cr /Applications/LlamaLauncher.app` 再打开。

## 安装与运行（源码）

```bash
cd llama-launcher
python -m pip install -r requirements.txt
python main.py
```

要求 Python 3.10+。首次启动会自动创建配置文件，不会联网。

## 准备 llama-server

启动器本身不包含 llama.cpp 二进制。请自行从 [llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) 下载或编译，然后任选一种方式让启动器找到它：

1. 在界面中点击「浏览」手动选择 `llama-server`（Windows 为 `llama-server.exe`）；
2. 放到项目目录的 `bin/` 下，或项目根目录；
3. 放到系统 `PATH`；
4. 设置环境变量 `LLAMA_SERVER_PATH` 指向可执行文件。

 macOS / Linux 下请确保文件有执行权限：`chmod +x llama-server`。

模型使用 `.gguf` 文件，在「模型文件」一行点击「浏览」选择即可。

## 参数与预设

- 参数定义在 `llama_launcher/params.py` 的 `SPECS` 中，新增一行即可自动生成界面控件并参与命令构建。
- `参数xxx__enabled` 控制该参数是否进入命令行；`flag` 类型直接用复选框表示启用。
- 「同步参数」按钮会异步执行 `llama-server --help`，把本地参数与上游选项做差异对比。界面保留人工维护的精选参数（中文说明、分组、取值范围），只把**当前版本已不认识的 flag** 用 ⚠ 标出，并把**上游新增 flag** 列成可搜索清单；点击「导出快照」可得到完整 JSON，便于开发者更新 `SPECS`。「追加到额外参数」只写入 flag 本身，需要取值的参数请自行补上。
- 「模型库」只顺序读取 GGUF 文件头（不加载权重），对损坏文件和大词表数组都有安全上限；「应用建议参数」只设置上下文长度，GPU 卸载层数与显存强相关，不做自动猜测。
- 「对话测试」是验证工具而非聊天客户端：不做多轮历史持久化。API Key 只进入请求头，不写入界面或日志；显示中的 `tok/s` 按流式分片数估算，仅供粗略比较。
- 「额外参数」使用 shell 风格解析：Linux/macOS 支持引号，Windows 下带空格的路径也请用引号包裹；引号未闭合会在界面提示并阻止启动。
- `-fa on|off|auto`（Flash Attention 带值写法）需要较新版本的 llama.cpp；旧版本只支持 `-fa` 作为开关，可在「额外参数」里直接写 `-fa`。
- API Key 会以明文保存在本地 `settings.json`（仅属主可读写，便于重启后免输入）；命令预览、运行日志、复制的命令和导出的预设中都会显示为 `******`，不会外泄。请勿在其中填写复用的重要密钥。
- 预设保存在配置目录的 `presets.json`，设置在 `settings.json`：
  - Windows：`%APPDATA%\LlamaLauncher`
  - macOS：`~/Library/Application Support/LlamaLauncher`
  - Linux：`~/.config/llama-launcher`（或 `$XDG_CONFIG_HOME/llama-launcher`）

## 目录结构

```
llama-launcher/
├── main.py                     # 入口（含单实例、异常钩子、--self-test）
├── requirements.txt
├── build.bat                   # Windows 一键打包 exe
├── build_mac.sh                # macOS 一键打包 .app
├── .github/workflows/          # GitHub Actions 双架构 macOS 构建
├── assets/                     # 图标与生成脚本
├── tests/smoke_test.py         # 回归测试
├── llama_launcher/
│   ├── params.py               # 参数 schema、类型校验、命令生成
│   ├── config.py               # 配置与预设持久化、导入导出
│   ├── gguf.py                 # GGUF 文件头元数据解析（只读头部）
│   ├── help_sync.py            # --help 解析、差异检测、结果缓存
│   ├── platform_utils.py       # 路径查找、GGUF 校验、端口探测
│   ├── runner.py               # QProcess 进程管理与健康检查
│   ├── theme.py                # 深浅色主题与样式表
│   └── ui/
│       ├── common.py
│       ├── chat_panel.py       # 对话测试窗口与 SSE 流式解析
│       ├── model_library.py    # 模型库对话框
│       ├── sync_dialog.py      # 参数同步对话框
│       ├── param_panel.py      # 参数面板（搜索 / 启用态 / 失效标记）
│       ├── preset_panel.py     # 预设面板（徽章 / 导入导出）
│       └── main_window.py      # 主窗口
```

回归测试：`python tests/smoke_test.py`，输出 `SMOKE_TEST_OK` 即通过。

## 打包为 Windows exe

双击 `build.bat`，或直接运行：

```bash
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name LlamaLauncher ^
  --icon assets/app_icon.ico --distpath dist --workpath build --specpath . main.py
```

产物为 `dist/LlamaLauncher.exe`（单文件，约 45 MB，已内置 Python 与 Qt 运行时，无需目标机器安装 Python）。

验证打包结果：

```bash
set LLAMA_LAUNCHER_SELFTEST_FILE=%TEMP%\launcher-selftest.json
dist\LlamaLauncher.exe --self-test
type %LLAMA_LAUNCHER_SELFTEST_FILE%
```

看到 `{"ok": true, ...}` 即表示 exe 内界面可正常创建。图标可用 `python assets/make_icon.py` 重新生成（需 Pillow）。

把 `llama-server.exe` 放在 exe 同目录或 `bin/` 下即可被自动检测；模型文件仍通过界面选择。单文件模式每次启动需解压到临时目录，首次打开约 1–2 秒属正常现象。

## 打包为 macOS app

在 Mac 上执行：

```bash
python -m pip install -r requirements.txt
bash build_mac.sh
```

脚本会生成 `.icns` 图标、构建 `dist/LlamaLauncher.app`、离屏自检，并压缩为 `dist/LlamaLauncher-mac-<架构>.zip`（`arm64` 或 `x86_64`）。需要 macOS 自带的 `sips` / `iconutil` 工具（Xcode Command Line Tools）。

云端自动构建已配置：推送 `v*` 标签或在 Actions 页面手动运行 `Build macOS App`，两个架构的 zip 会自动附加到对应 Release。

## 已知限制

- 单文件 exe 每次运行会在临时目录解压；若本机安全软件拦截 PyInstaller 打包程序，需添加信任。
- 窗口模式没有控制台，未处理异常会写入配置目录的 `crash.log` 并弹窗提示。
- 端口预检与实际绑定之间存在极小竞态，若服务仍报地址占用，请更换端口后重试。
- 健康检查使用 `/health` 端点，极旧版本的 llama.cpp 可能不提供该端点。
- 「额外参数」允许追加任意 flag，仍可自行写入 `--api-key`；该值不会在界面展示，但实际启动命令与进程参数中包含明文。
- 单实例依赖固定名称的共享内存段，Unix 下异常崩溃后极少数情况可能残留，需重启系统或手动清理才能再次启动。
- 参数同步依赖 `--help` 的排版格式；若上游改用完全不同的输出格式，解析结果可能不完整，此时可点「导出快照」人工核对。短 flag 通过内置别名表匹配，个别构建未编译的功能也可能被标为「可能失效」。
- 对话测试需要 llama-server 支持 OpenAI 兼容的 `/v1/chat/completions` 流式接口；`tok/s` 为分片估算值，不是服务端 `timings` 的精确统计。
- 深色 / 浅色主题切换后，Qt 原生文件对话框仍使用系统外观。
