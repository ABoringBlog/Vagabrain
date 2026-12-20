# Vagabrain

![Vagabrain icon](icon.png)

Author: Xiangping Yin. Developed with Muse.

Portable USB local AI: put the program on any USB drive, deploy/download a model from the menu, then chat/generate from the command-line menu. Source is in this repository; runtime binaries are in the [vagabrain-v0.1.0 release](https://github.com/ABoringBlog/Vagabrain/releases/tag/vagabrain-v0.1.0) (`vagabrain-runtime.zip`, unzip into the same folder). The ext4 installer is in the [installer-v0.1.0 release](https://github.com/ABoringBlog/Vagabrain/releases/tag/installer-v0.1.0).

Icon: generated locally with RealVisXL Lightning (fast tier, 2026-12-16 circle test image `circle2.png`), post-processed to a white background keeping only black and pink lines.

---

# Portable USB program / U 盘便携版

This folder is a self-contained program: copy the whole folder to any USB
drive, disk, or folder (any drive letter/path). No ext4 partition, Pengwin,
OmniMount, or SSD UUID is required. The menu is generated **only from
deployed models** (`config/custom-models.json`); with no models deployed it
shows system operations only. Press **D** to deploy/download a model into
`./models/custom/<id>/`; it then appears in the menu automatically and can
be selected to chat/generate. **R** deletes a model (confirm, then choose
whether to delete its files). Conversation memory/history/outputs stay on
the host computer in `localai` (see below), not on the USB drive.

- Windows: double-click `ai-win.cmd` (Python 3.8+ required; first run
  installs dependencies/shortcut and asks about the storage location).
- Linux: `./ai` (first run: `python3 firstrun.py`, then `./ai`).
- macOS: `python3 mac/ai-mac.py` (first run: `python3 mac/firstrun-mac.py --wizard`).
- If a desktop shortcut breaks after the USB drive letter/path changes,
  re-run first run or open the entry point inside the program folder.

本文件夹是自包含程序：整文件夹可复制到任意 U 盘/磁盘/目录（任意盘符/路径），
不需要 ext4 分区、Pengwin、OmniMount 或 SSD UUID。菜单**只根据已部署模型**
（`config/custom-models.json`）自动生成；无模型时只显示系统操作。按 **D**
部署/下载模型到 `./models/custom/<id>/`，之后自动出现在菜单中，选中即可
对话/生成。**R** 删除模型（先确认，再选择是否删除文件）。记忆/历史/输出
保存在主机 `localai`，不存 U 盘。Windows 双击 `ai-win.cmd`；Linux 运行
`./ai`；macOS 运行 `python3 mac/ai-mac.py`。U 盘盘符/路径变化导致桌面
快捷方式失效时，重跑首次部署或直接打开程序文件夹内的入口。首次部署先查默认
`localai` 文件夹：有文件则先询问是否使用其中文件（y 使用，n 不使用并新建/另选
位置），等回应后才显示安装选择界面；没有则正常进入。

---

# Portable Local AI storage

The SSD holds launchers, model files, model manifests and registry, runtime binaries, wheels, and deployment archives. Conversations, memory, images, logs, UI language, launch password, swap/mmap preferences, and host setup state live on the computer using the SSD.

On Windows the default is `%USERPROFILE%\localai`; on macOS and Linux it is `~/localai`. First run first checks whether that default `localai` folder already exists with files: if so it asks **Use the files in this folder? [y/n]** and waits for the answer before showing the install-selection screen. **y** uses those files in place; **n** does not use them and goes through the create-new / choose-location flow for a fresh `localai` elsewhere. If no such folder exists, first run enters normally and shows this path and an unchecked **Change storage location** option. Enter a parent folder to create `<parent>/localai`; entering a folder already named `localai` uses it directly. The selected path is recorded only on that host: Windows `%LOCALAPPDATA%\ai-win-runtime\storage.json`, macOS `~/Library/Application Support/localai/storage.json`, Linux `~/.config/localai/storage.json`. `LOCALAI_HOME` can override the path for testing.

Rerunning first run with a new location copies existing host data before switching the pointer. It refuses a nonempty destination to avoid overwriting it. Existing data remains at the former location. `--show-storage`, `--storage-parent PATH`, and `--storage-dir PATH` are available on the first-run scripts; `local_storage.py show` also reports the resolved path.

Menu **I Import** and **X Export** use the same ZIP format on all three systems. Export shows the host folder, count and size, asks for confirmation and a ZIP file or directory, asks before overwriting, and verifies the ZIP. It contains `localai/` and `localai-manifest.json`; models and scripts are excluded. Import validates archive integrity and paths, displays a summary, then asks for confirmation. It stages files before replacing current `localai`. The former folder is retained in a sibling `localai-rollback-*` directory for manual recovery. Imported history paths are updated for the new host folder, and stale host identity/setup markers are discarded so first run can verify this computer. Import and export cancellation leave data unchanged.

To use this USB copy on another computer, run first run there and import a ZIP if you want the previous computer's conversations and settings. The SSD itself carries none of them. Stop any running dialog before import.
