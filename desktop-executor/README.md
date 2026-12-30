# vagabrain-desktop-executor

桌面控制执行器核心：Rust、std-only（零 crates.io 依赖）、单二进制无
运行时依赖。Python（`desktop_agent.py`）保留菜单/规划/定位调度，
通过 JSON lines 与本二进制通信；二进制缺失时 Python 自动回退到
Python 执行器。

职责：截图 / 键鼠 / pointer lease（park-resume + 用户位移补偿）/
点击前核对（click_verified 原子操作）/ FrameStream 最新帧 /
分级门禁（blocked 永不执行）/ 双击 Esc 停止 / 用户接手暂停检测。

平台后端：
- Windows：user32/gdi32 FFI，GDI 截图直达内存 BMP（区域哈希为真实
  像素裁剪），SendInput 键鼠，静态 CRT。
- macOS Intel 12.7：CGEvent FFI 键鼠/光标，screencapture 截图
  （需屏幕录制 + 辅助功能权限）。
- Linux x86-64：xdotool/scrot（X11）、ydotool/grim（Wayland），
  缺工具明确报错。

构建（AVX/SSE4.2 兼容 = x86-64-v2，i5-2400 可跑）：

```sh
# Linux / macOS
RUSTFLAGS="-C target-cpu=x86-64-v2" cargo build --release
# macOS 额外: MACOSX_DEPLOYMENT_TARGET=12.7
# Windows (MSVC, 静态 CRT)
$env:RUSTFLAGS="-C target-cpu=x86-64-v2 -C target-feature=+crt-static"
cargo build --release
```

部署布局：`runtime/desktop-agent/{win,mac,linux}/vagabrain-desktop-executor[.exe]`
（`VAGABRAIN_DESKTOP_EXECUTOR` 环境变量可覆盖路径）。

协议与命令见 `src/main.rs` 文件头。`--simulate` 假后端冒烟，
`--fake` 假后端服务模式（测试用），`cargo test` 模拟测试。
