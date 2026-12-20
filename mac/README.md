# macOS AI menu

Designed for macOS 12.7 and Python 3.9+. Copy this whole `mac/` directory to
`~/Documents/ai-mac/`. Mount the ext4 AI partition with OmniMount and set
`AI_ROOT` to its mount path. All model, history, language, mmap, swap, and
password files remain on that partition.

```bash
AI_ROOT="/Volumes/AI" bash ~/Documents/ai-mac/bootstrap-ai-mac.command
```

`bootstrap-ai-mac.command` also checks common `/Volumes/AI` mount names. To
inspect without starting a model, add `--preview` or `--dry-run-launch`.
`python3 "$AI_ROOT/mac/firstrun-mac.py" --check` checks the dependencies.

Native engines are searched in this order:

| Engine | Environment override | Default location |
| --- | --- | --- |
| `sd-cli` | `AI_SD_CLI` | `~/Documents/sd-cpp-mac/build/bin/sd-cli`, then `$AI_ROOT/runtime/sd-cpp-mac/sd-cli` |
| `llama-server` | `AI_TEXT_ENGINE` | `~/Documents/llama-cpp-mac/build/bin/llama-server`, then `$AI_ROOT/runtime/llama-cpp-mac/llama-server` |
| `llama-cli` (Chinese prompt translation) | `AI_LLAMA_CLI` | `~/Documents/llama-cpp-mac/build/bin/llama-cli`, then `$AI_ROOT/runtime/llama-cpp-mac/llama-cli` |
| `chafa` (inline thumbnails and `/view`) | `AI_CHAFA` | `chafa` on PATH, then `$AI_ROOT/runtime/chafa-mac/chafa` |

The menu opens the original shared `chat.py`, `image_chat.py`, and
`upscale_chat.py` dialogs. The three dialogs use shared `memory/` and
`images/history.jsonl` history. The text SQLite database is operated on a
local temporary copy while running, then each committed version is written
back to the AI partition. `config/memory-settings.json` holds mmap and auto
swap; `memory/settings.json` holds language and chat settings;
`config/password.json` holds the common password. `config/mac-setup.json`
records which Mac completed first-run checks. Windows-specific pagefile
details remain on the Windows host; macOS manages swap dynamically, and the
menu only reports memory/swap state and advice. Exclusive mode only displays
an advisory on macOS, since NAS services are controlled from Linux.

For terminal images, install `chafa` if it is not already available. A
terminal that supports Sixel, Kitty, or iTerm graphics displays images;
other terminals use the original character-render fallback.

No image or text generation runs during `--preview`, `--render-preview`,
`--dry-run`, or `--check`.

## Host storage and transfer

Default macOS data folder: `~/localai`. First run shows the current and default paths and asks whether to change the storage location; **No** is the default. A custom parent creates `<parent>/localai`; an existing `localai` folder is used directly. The pointer is `~/Library/Application Support/localai/storage.json`. Changing location copies current host data and refuses a nonempty destination.

Menu **I Import** and **X Export** transfer all host data in a verified ZIP under `localai/`. Import confirms replacement and keeps a sibling `localai-rollback-*` folder for recovery. The SSD retains models, launchers, manifests, runtime and downloads; memory, images, logs, password, UI language and host state live on this Mac. See the SSD root `README.md` for CLI options and transfer details.
