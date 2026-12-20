# AI 分区 Windows 10/11 版说明

## 双平台原则
- Linux：原样运行 `./ai`（bash 菜单）、`firstrun.py`、`setup.sh`、`run-image.sh`、`run-model.sh`，本次未修改这些文件。
- Windows 10/11：运行分区根目录 `ai-win.cmd`（或 `ai-win.ps1`）。兼容 Windows 10 与 Windows 11、PowerShell 5.1，不使用 Win11 专有 API/终端特性；UTF-8/ANSI 做降级（`chcp 65001` 失败不阻断，菜单为 ASCII 安全文本）。
- 分区通过 Pengwin（WinFsp）挂载，例如 `C:\mnt\ai`，读写挂载用 `--rw`。挂载进程需保持运行；计划任务方式可避免 SSH 会话结束时被杀。

## 新增文件
- `ai-win.cmd`：Windows 入口，调用 PowerShell 5.1 执行 `ai-win.ps1`。
- `ai-win.ps1`：菜单。文本 1-3、图像 4-11、放大 12、F 首次校验、P 密码、E 独占模式说明、13 卸载提示、Q 退出。启动先做密码门（共用 `config/password.json`，与 Linux 同格式 pbkdf2），再做只读 `--menu-check`。
- `firstrun-win.py`：Windows 版首次校验。`--check/--menu-check` 只读；无参数写 Windows 专属 `config/host-profile-win.json` 与 `config/firstrun-win-state.json`，不写 fstab、不改 Linux 状态；`--dry-run` 只打印；`--password-gate/--password-set/--password-status` 与 Linux 共用密码配置。校验目录、可写性、空间、manifest、文本/图像/放大/翻译模型文件大小、Windows 运行时存在性。
- `win11/run-image-win.py`：图像/放大启动器，参数与 `run-image.sh` 对齐（8 个 tier 的默认步数、CFG、采样器、scheduler、params-backend disk、mmap、vae-tiling、seed/negative/dry-run/upscale 环境变量）。
- `win11/README-win11.md`：本说明。

## Windows 运行时缺口（明确标注，不伪造）
- 图像：需要 Windows 版 `sd-cli.exe`。查找顺序：环境变量 `AI_SD_CLI`、`runtime/sd-cpp-win/sd-cli.exe`、`runtime/sd-cpp/sd-cli.exe`、PATH。分区内 `runtime/sd-cpp/sd-cli` 是 Linux ELF，不能在 Windows 运行。缺失时菜单/启动器明确报错，`IMAGE_DRY_RUN=1` 可打印将执行的命令。
- 文本：需要 Windows 版文本引擎（bmoe/llama server `.exe`，环境变量 `AI_TEXT_ENGINE` 或 `runtime/bmoe-win/`、`runtime/llama-win/`）。分区内 `runtime/bmoe-cli-v0.56.0-linux-x86_64/bmoe-server` 是 Linux 版，不能在 Windows 运行；菜单 1-3 会明确提示并做模型文件校验，不伪造对话。
- 独占模式 E、卸载/关机 13/14 是 NAS/Linux 语义，Windows 版只给说明/卸载提示，不停 NAS 服务、不关 Windows。
- chafa 终端预览、llama 翻译运行时为 Linux 版，Windows 版未接；图像生成本身不依赖它们。

## 使用
1. 用 Pengwin 读写挂载 AI 分区到 `C:\mnt\ai`（或任意目录/盘符）。
2. 双击或在终端运行 `C:\mnt\ai\ai-win.cmd`。
3. 首次先选 F 或运行 `python firstrun-win.py --check`；确认无误后可运行 `python firstrun-win.py` 写 Windows 档案。不要在 Windows 上运行 Linux 版 `firstrun.py` 做初始化。
4. 构建 Windows sd-cli 后，把 `sd-cli.exe` 放到 `runtime\sd-cpp-win\` 或设置 `AI_SD_CLI`，图像 4-11 与放大 12 即可用。

## 备份与校验
- 部署前备份原文件清单与哈希记录在 `win11/backup-manifest-20261219.txt`（原文件未改动，仅记录）。
- 静态校验：Python `py_compile`、PowerShell 语法解析、`firstrun-win.py --check`、`IMAGE_DRY_RUN=1` 图像命令打印。

## 自动 swap / mmap（两个独立开关，与独占模式同区）
- 菜单 SYSTEM OPTIONS 区：`E` 独占模式（NAS/Linux）、`S` 自动 swap/pagefile、`M` mmap，S/M 独立开关，持久化到 `config/win-settings.json`（默认均 ON），作用于所有文本、图像与放大模型。
- 自动 swap：按物理内存推荐 pagefile：8GB→32GB、16GB→32GB、32GB 及以上→16GB。`firstrun-win.py --pagefile-status` 检测 RAM/commit limit 并警告不足；`--apply-pagefile` 需管理员权限，用 Win32_PageFileSetting 设置 C:\pagefile.sys，**重启后生效**。菜单开启 S 时自动尝试设置（非管理员只提示不改）。
- mmap：默认 ON。文本引擎参数 `--mmap --moe-stream --overlap --cache-mb <按RAM>`（8GB→2000、16GB→6000、32GB→12000、更大→16000），关时 `--no-mmap`；图像/放大 `--params-backend disk` + `--mmap`/`--no-mmap`。大模型靠 mmap 文件映射 + pagefile 运行，不整载入内存。
- 文本启动：`win11/run-text-win.py fast|balanced|max`，引擎 `runtime/bmoe-win/bmoe-server.exe`（BigMoeOnEdge v0.56.0 Windows x86_64，与 Linux 版同版本）或 `AI_TEXT_ENGINE`。
- 图像引擎：`runtime/sd-cpp-win/sd-cli.exe`（sd-cpp-windows 源码 CPU 编译）。


## Update 2026-12-19: self-built llama.cpp text engine
- Text 1-3 now use runtime/llama-win/llama-server.exe, self-built on Surface from llama.cpp b13393 (commit e3ddd01), MSYS2 UCRT64 GNU 16.2.0, CPU AVX+SSE4.2, no AVX2/FMA/F16C/BMI2. See runtime/llama-win/BUILD-INFO.txt.
- mmap switch ON (default) -> --load-mode mmap; OFF -> --load-mode none. This build has no --mmap/--moe-stream/--cache-mb flags; those bmoe flags were removed from run-text-win.py.
- Server: http://127.0.0.1:8765, ctx 16384. Engine is staged to %LOCALAPPDATA%\ai-win-runtime\llama-win\ before exec (Pengwin mount cannot exec .exe).
- bmoe-win remains only as fallback candidate after llama-win.

## Update 2026-12-19: fresh Win10/11 firstrun dependencies
- Wizard (python firstrun-win.py) items all default ON: shortcut, UTF-8 (PYTHONUTF8 current user), font (per-user Fonts + registry), dependencies, hardware record, RAM-sized pagefile (UAC elevation, restart required). Each step reports rc; final SETUP RESULT lists failures.
- --download-deps: Python version check; winget detection (WindowsApps fallback); WinFsp via winget WinFsp.WinFsp if missing (manual: https://winfsp.dev/); Pengwin staged from runtime/pengwin-win/pengwin.exe to %LOCALAPPDATA%\ai-win-runtime\, AI device auto-detected (largest Unknown partition), PengwinAI scheduled task created if missing; chafa via winget hpjansson.Chafa; sd-cli/text engine verified on partition; bootstrap firstrun-win.cmd staged locally + win11/.
- Fresh machine chicken-and-egg: partition is unreadable until WinFsp+Pengwin mount it, and .cmd cannot exec from the Pengwin mount. First mount manually (install WinFsp, run pengwin.exe mount --rw \\.\Harddisk1Partition1 C:\mnt\ai as admin), install Python (winget Python.Python.3.12 or python.org), then run python C:\mnt\ai\firstrun-win.py. After that the desktop shortcut auto-mounts.
- Launcher now checks/installs Python via winget, uses staged local pengwin.exe + pengwin-device.txt, runs python ai-win.py directly (not ai-win.cmd from mount).

## Host storage and transfer

Default Windows data folder: `%USERPROFILE%\localai`. First run shows the current and default paths and an unchecked **Change storage location** row. A custom parent creates `<parent>\localai`; an existing `localai` folder is used directly. The pointer is `%LOCALAPPDATA%\ai-win-runtime\storage.json`. Changing the location copies existing host data and refuses a nonempty destination.

The menu has **I Import** and **X Export**. Export confirms, prompts for a ZIP file or directory, and includes all host data under `localai/` plus a manifest. Import validates the ZIP, confirms replacement, stages it, and keeps the former folder as a sibling `localai-rollback-*` for recovery. The SSD retains models, launchers, manifests, runtime and downloads; memory, history, images, logs, password, UI language and host state live on the Windows computer. See the SSD root `README.md` for CLI options and transfer details.
