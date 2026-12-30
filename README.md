# Vagabrain

![Vagabrain icon](icon.png)

**作者 / Author: Xiangping Yin**

> **本项目全部使用 Muse 和 Codex 开发。**
> **This project was developed entirely with Muse and Codex.**

图标由本机部署的模型生成：RealVisXL Lightning（快速档，2026-12-16 圆圈测试图 `circle2.png`），后处理为白底、只保留黑色和粉色线条。
Icon generated locally with RealVisXL Lightning (fast tier, 2026-12-16 circle test image `circle2.png`), post-processed to a white background keeping only black and pink lines.

[English](#english) · [中文](#中文) · [License: PolyForm Noncommercial 1.0.0](LICENSE)

---

## 中文

Vagabrain 是便携式本地 AI：把程序放在 U 盘 / 移动硬盘上，插到哪台电脑就在哪台运行。菜单只根据已部署模型自动生成；没有模型时只显示系统操作。按 **D** 部署 / 下载模型，部署完自动出现在菜单里，选中即可在命令行图形化对话框里对话、生成图片或放大图片。

对话记忆、历史、生成图片、日志和设置保存在主机电脑的 `localai` 文件夹里，不跟 U 盘走；换电脑时可用菜单 **I 导入 / X 导出** ZIP 迁移。

### 下载

- 源码：本仓库 `main` 分支，或 Release 里的 `vagabrain-source.zip`
- Runtime（llama.cpp / stable-diffusion.cpp 等引擎）：[vagabrain-v0.1.0](https://github.com/ABoringBlog/Vagabrain/releases/tag/vagabrain-v0.1.0) 的 `vagabrain-runtime.zip`，解压到与源码相同的文件夹
- ext4 安装程序：[installer-v0.1.0](https://github.com/ABoringBlog/Vagabrain/releases/tag/installer-v0.1.0)（Windows 为 `Vagabrain-Installer.exe`）

### 两种用法

**1. ext4 安装程序（正式部署）**

选 U 盘 → 阅读警告并二次确认 → 下载源码和 runtime 并预检工具 → 格式化为 ext4（卷标 `ai`）→ 部署 → 运行 firstrun → 打开菜单。

> ⚠️ 格式化会清空 U 盘全部数据，请先备份。系统盘 / 启动盘会被自动拒绝，小于 8GB 的盘也会被拒绝。格式化工具缺失时会在格式化前中止，不会清空 U 盘。

- Windows：图形界面，双击 `Vagabrain-Installer.exe`（格式化需管理员权限及 `mke2fs.exe`、`pengwin.exe` 工具）
- Linux：命令行图形化 TUI，`sudo python3 linux/vagabrain_installer_tui.py`（需 `parted`、`mkfs.ext4`）
- macOS：图形界面（格式化需 `brew install e2fsprogs`，挂载用 OmniMount；只在 macOS 12.7 测试编译）

**2. 便携文件夹（不格式化）**

把源码 + runtime 解压到任意 U 盘 / 磁盘 / 文件夹（任意盘符、路径），不需要 ext4、Pengwin、OmniMount 或 SSD UUID：

- Windows：双击 `ai-win.cmd`
- Linux：先 `python3 firstrun.py`，之后 `./ai`
- macOS：先 `python3 mac/firstrun-mac.py --wizard`，之后 `python3 mac/ai-mac.py`

U 盘盘符 / 路径变化导致桌面快捷方式失效时，重跑 firstrun 或直接打开程序文件夹内的入口。

### 首次部署 firstrun

- 先检查默认 `localai` 文件夹（Windows `%USERPROFILE%\localai`，macOS / Linux `~/localai`）：已有文件时先询问是否使用其中文件（y 使用，n 不使用并新建 / 另选位置），等回应后才显示安装选择界面；没有则正常进入。
- 可选择更改存储位置：输入父文件夹后在其下创建 `localai`；不选则用默认位置。
- 检查 / 下载缺失依赖，记录硬件，安装桌面快捷方式（可选）。已有快捷方式说明 firstrun 已运行过，之后打开直接进菜单。

### 菜单

| 按键 | 功能 |
|---|---|
| 数字 / ↑↓ + 回车 | 选择模型进入对话 / 图像 / 放大对话框 |
| D | 部署新模型（本地文件 / URL / Hugging Face，自动识别文本 / 图像 / 放大类型，可选是否进菜单、mmap、swap、独占模式） |
| R | 删除模型（确认后选择是否同时删除模型文件；选 n 只删菜单项） |
| I / X | 导入 / 导出主机 `localai` 数据 ZIP |
| E | 独占模式（NAS / Linux） |
| S | 自动 swap / pagefile 开关（按内存大小自动计算，默认开，作用于全部模型） |
| M | mmap 开关（默认开，作用于全部模型；关掉则整模型载入内存） |
| G | 最高内存占用（图像模型：自动 / 4GB / 8GB / 16GB / 自定义；实际预算取上限与实际可用内存的较小值） |
| C | 编译器常驻（指令编译小模型常驻开关与状态） |
| K | Skills 管理（24 个内置 skills，含 TokenEconomizer；可添加自定义 skill 并指定适用模型） |
| P | 启动密码 |
| F | 重新运行首次部署 / 依赖检查 |
| L | 中文 / English 切换 |
| Q | 退出 |

对话框为全屏命令行图形界面：支持命令、Tab 补全、历史、进度 / 预计剩余显示，生成中仅 `/cancel` 可取消，中文提示词可自动译英。

主要功能：

- **指令编译器**：内置小模型（Huihui-Qwen3-4B abliterated Q6_K）把一句口语化指令按目标模型方言改写成专业提示词，双语预览（英文发送、中文对照），y 发送 / n 用原指令 / c 编辑后重译；每个图像 / 视频模型有专属 profile（原生尺寸、步数、负面词策略）。
- **Skills**：24 个内置 skills（文本 12，含 TokenEconomizer 无损压缩长文本；图像 7；视频 5），对话框内 `/skill` 手动选择或按关键词自动匹配，可添加自定义 skill 并指定适用模型。
- **常驻服务**：图像引擎与编译器常驻内存、看门狗自动重启，连续生成不重复加载模型。
- **文件输入与图生图**：对话中 `@路径` 引用本地文件进上下文；图像对话框 `/init` 图生图。
- **视频模型**：支持部署视频模型（多文件组件自动识别注册），1080p 目标档位。
- **桌面控制**：本地桌面控制模块（截图理解 + 鼠标键盘执行，发送 / 删除 / 付款类动作需确认）。

### 配套仓库：stable-diffusion.cpp 极限内存 fork（推荐一起安装）

Vagabrain 的图像 / 视频生成引擎是单独发布的 **[stable-diffusion.cpp fork](https://github.com/ABoringBlog/stable-diffusion.cpp)**（基于上游 [leejet/stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)，MIT）。它在上游基础上增加了极限内存模式：

- CPU 分段执行 + `--max-ram` 进程内存预算（权重、工作区与激活一起计入），权重按预算常驻缓存、其余从存储流式读取；
- VAE 逐层分段精确解码（中间特征可溢出到主机 scratch），不用重叠混合 tiling，不损失画质；
- latent 逐步 checkpoint / 续跑：中断后可从主机 `localai` 里的 checkpoint 继续，参数不一致会拒绝续跑；
- 按实际可用内存自动规划：内存充足时用满，内存紧张时把权重流式从存储读取；不降量化、不剪枝、不减步数、不降分辨率、不做近似缓存。

Vagabrain 本体负责菜单、模型部署 / 管理、内存规划器（按实际可用内存与菜单 **G 最高内存占用** 设置生成引擎参数）、skills、指令编译与三平台（Windows / Linux / macOS Intel）入口；fork 只负责推理引擎。**推荐两个仓库一起安装**：把 fork 构建出的 `sd-cli` / `sd-server` 放进 Vagabrain 的 runtime 目录（或直接使用 Vagabrain Release 的 runtime 包，其中已包含该 fork 的构建），菜单即可自动按机器内存规划生成。只装 Vagabrain 而没有 runtime 时，文本对话可用，图像 / 视频生成不可用；只装 fork 则需自己写命令行参数，没有菜单、模型管理和内存规划。

### 说明与限制

- 大模型对内存要求高：mmap + swap 能让大模型在小内存机器上跑起来，但速度会很慢；8GB 机器跑 1024×1024 高量化 FLUX 可能内存不足，建议降尺寸或换低量化模型，16GB 更合适。
- Windows / macOS 的独占模式为说明提示，不控制 NAS 服务；真正的独占模式在 Linux / NAS 上。
- 本仓库不含任何模型文件、对话记录或个人配置；模型由用户自行部署下载，请遵守各模型自身的许可证。
- 第三方组件（llama.cpp、stable-diffusion.cpp、chafa、Pengwin、字体等）遵循其各自许可证。

### 许可证

本项目以 [PolyForm Noncommercial 1.0.0](LICENSE) 发布。超出许可证允许用途的商业使用须另行取得版权方授权。

---

## English

Vagabrain is portable local AI: put the program on a USB drive, plug it into any computer, and run it there. The menu is generated only from deployed models; with no models deployed it shows system operations only. Press **D** to deploy/download a model — it then appears in the menu automatically, ready for chat, image generation, or upscaling in a full-screen command-line dialog.

Conversation memory, history, generated images, logs, and settings stay on the host computer in a `localai` folder, not on the USB drive. Use menu **I Import / X Export** (ZIP) to move them to another computer.

### Download

- Source: this repository's `main` branch, or `vagabrain-source.zip` from the release
- Runtime (llama.cpp / stable-diffusion.cpp engines): `vagabrain-runtime.zip` from [vagabrain-v0.1.0](https://github.com/ABoringBlog/Vagabrain/releases/tag/vagabrain-v0.1.0), unzip into the same folder as the source
- ext4 installer: [installer-v0.1.0](https://github.com/ABoringBlog/Vagabrain/releases/tag/installer-v0.1.0) (`Vagabrain-Installer.exe` on Windows)

### Two ways to use it

**1. ext4 installer (full deployment)**

Select a USB drive → read the warning and confirm twice → download source/runtime and pre-check tools → format as ext4 (label `ai`) → deploy → run firstrun → open the menu.

> ⚠️ Formatting erases everything on the drive — back up first. System/boot drives are rejected automatically, as are drives under 8GB. If formatting tools are missing, the installer aborts before formatting and does not erase the drive.

- Windows: GUI, double-click `Vagabrain-Installer.exe` (formatting needs admin rights plus `mke2fs.exe` / `pengwin.exe` tools)
- Linux: command-line TUI, `sudo python3 linux/vagabrain_installer_tui.py` (needs `parted`, `mkfs.ext4`)
- macOS: GUI (formatting needs `brew install e2fsprogs`, mounting via OmniMount; compile-tested on macOS 12.7 only)

**2. Portable folder (no formatting)**

Unzip source + runtime onto any USB drive, disk, or folder (any drive letter/path). No ext4, Pengwin, OmniMount, or SSD UUID required:

- Windows: double-click `ai-win.cmd`
- Linux: `python3 firstrun.py` first, then `./ai`
- macOS: `python3 mac/firstrun-mac.py --wizard` first, then `python3 mac/ai-mac.py`

If a desktop shortcut breaks after the drive letter/path changes, re-run firstrun or open the entry point inside the program folder.

### First run (firstrun)

- Checks the default `localai` folder first (Windows `%USERPROFILE%\localai`, macOS/Linux `~/localai`): if it already contains files, it asks whether to use them (y = use in place, n = create/choose a fresh location) and waits for the answer before showing install options; otherwise it proceeds normally.
- Optional storage-location change: enter a parent folder and `localai` is created inside it; leave unselected for the default.
- Checks/downloads missing dependencies, records hardware, optionally installs a desktop shortcut. If a shortcut exists, firstrun has already run and opening it goes straight to the menu.

### Menu

| Key | Action |
|---|---|
| Number / ↑↓ + Enter | Open a model dialog (chat / image / upscale) |
| D | Deploy a new model (local file / URL / Hugging Face; auto-detects text/image/upscale; choose menu entry, mmap, swap, exclusive mode) |
| R | Delete a model (confirm, then choose whether to delete its files; n removes only the menu entry) |
| I / X | Import / export host `localai` data as ZIP |
| E | Exclusive mode (NAS / Linux) |
| S | Auto swap / pagefile toggle (sized by RAM, on by default, applies to all models) |
| M | mmap toggle (on by default, applies to all models; off loads the whole model into RAM) |
| G | Memory cap for image models (Auto / 4GB / 8GB / 16GB / custom; effective budget is the smaller of the cap and actually available memory) |
| C | Compiler resident toggle/status (instruction-compiler small model) |
| K | Skills manager (24 built-in skills incl. TokenEconomizer; add custom skills with applicable models) |
| P | Startup password |
| F | Re-run first deployment / dependency check |
| L | Chinese / English |
| Q | Quit |

Dialogs are full-screen command-line UIs with commands, Tab completion, history, progress/ETA display; during generation only `/cancel` works, and Chinese prompts can be auto-translated to English.

Main features:

- **Instruction compiler**: a built-in small model (Huihui-Qwen3-4B abliterated Q6_K) rewrites a plain instruction into a professional prompt in the target model's dialect, with bilingual preview (English sent, Chinese shown), y send / n original / c edit and retranslate; each image/video model has its own profile (native size, steps, negative strategy).
- **Skills**: 24 built-in skills (12 text incl. TokenEconomizer lossless long-text compression; 7 image; 5 video), manual `/skill` selection or keyword auto-matching, custom skills with applicable models.
- **Resident services**: image engine and compiler stay resident with a watchdog that restarts them, so repeated generation does not reload models.
- **File input and img2img**: reference local files with `@path` in chat; `/init` img2img in the image dialog.
- **Video models**: deploy video models (multi-file components auto-detected and registered), 1080p target tiers.
- **Desktop control**: local desktop-control module (screenshot understanding + mouse/keyboard execution; send/delete/pay actions require confirmation).

### Companion repository: the stable-diffusion.cpp extreme-memory fork (install together)

Vagabrain's image/video engine is a separately published **[stable-diffusion.cpp fork](https://github.com/ABoringBlog/stable-diffusion.cpp)** (based on upstream [leejet/stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp), MIT). On top of upstream it adds an extreme-memory mode:

- CPU segmented execution with a `--max-ram` process memory budget (weights, workspace, and activations all charged); weights stay resident up to the budget and the rest streams from storage;
- layer-segmented exact VAE decode (intermediate features can spill to host scratch) instead of overlap-blend tiling, with no quality loss;
- per-step latent checkpoint/resume from the host `localai` folder, refusing to resume when parameters do not match;
- plans around actually available memory: fills it when plentiful, streams weights from storage when tight; no quantization downgrade, pruning, fewer steps, lower resolution, or approximate caching.

Vagabrain itself provides the menu, model deployment/management, the memory planner (engine arguments derived from actually available memory and the menu **G memory-cap** setting), skills, instruction compilation, and the three-platform (Windows / Linux / Intel macOS) entry points; the fork is only the inference engine. **Installing both repositories together is recommended**: put the fork's built `sd-cli` / `sd-server` into Vagabrain's runtime directory (or use the Vagabrain release runtime package, which already bundles this fork's build) and the menu plans generation around your machine's memory automatically. Vagabrain without the runtime still does text chat but no image/video generation; the fork alone means hand-writing CLI arguments with no menu, model management, or memory planning.

### Notes and limits

- Large models need RAM: mmap + swap lets them run on small-memory machines, but slowly. 1024×1024 high-quantization FLUX on 8GB may run out of memory — reduce size or use a lower quantization; 16GB is more suitable.
- Exclusive mode on Windows/macOS is explanatory only and does not control NAS services; real exclusive mode is on Linux/NAS.
- This repository contains no model files, conversations, or personal configuration. Models are deployed/downloaded by the user; follow each model's own license.
- Third-party components (llama.cpp, stable-diffusion.cpp, chafa, Pengwin, fonts, etc.) remain under their own licenses.

### License

Released under the [PolyForm Noncommercial 1.0.0](LICENSE). Commercial use outside the permitted purposes requires separate permission from the copyright holder.
