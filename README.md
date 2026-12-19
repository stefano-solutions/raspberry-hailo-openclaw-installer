# OpenClaw Raspberry Pi 5 GenAI Kit Installer

Automated installer for local AI assistants on Raspberry Pi 5 + Hailo-10H (AI HAT+ 2), with selectable flavor: OpenClaw, PicoClaw, ZeroClaw, Nanobot, Moltis, IronClaw, or NullClaw.

## Quick navigation

- [What this repo does](#what-this-repo-does)
- [Supported flavors](#supported-flavors)
- [Target hardware and prerequisites](#target-hardware-and-prerequisites)
- [Quick start](#quick-start)
  - [Online install](#online-install-recommended)
  - [Offline install](#offline-install)
- [Installer phases](#installer-phases)
- [Service architecture and ports](#service-architecture-and-ports)
- [Configuration flags (`.env.example`)](#configuration-flags-envexample)
- [Unified chat facade](#unified-chat-facade)
- [Testing](#testing)
- [Qwen3.5 script quick guide](#qwen35-script-quick-guide)
- [Troubleshooting](#troubleshooting)
- [Project layout](#project-layout)
- [Side project: xG-Elo Bundesliga](#side-project-xg-elo-bundesliga)
- [License](#license)

## What this repo does

This project installs and configures a local assistant stack on Raspberry Pi:

1. System/runtime dependencies (Node, a JRE for Signal, etc. — Docker is optional)
2. Hailo GenAI stack (`hailo-ollama`) and optional sanitizing proxy
3. Selected assistant flavor (`openclaw`, `picoclaw`, `zeroclaw`, `nanobot`, `moltis`, `ironclaw`, or `nullclaw`)
4. Optional OpenClaw-only extras (molt_tools, channel setup, RAG)
5. Validation and SSH test scripts

For the main entrypoint see [`install-openclaw-rpi5.sh`](./install-openclaw-rpi5.sh).

### No venv, no Docker (update-friendly)

The whole default stack runs **without Python virtualenvs and without Docker**, so
it stays simple and benefits from normal system updates:

- **Python**: the proxy and facade use the system `python3` (stdlib only). Optional
  Python add-ons (Nanobot, RAG) install system-wide via `pip install --break-system-packages`
  instead of a venv, so `pip install --break-system-packages -U <pkg>` keeps them current.
- **Signal**: runs as a **native `signal-cli` JSON-RPC daemon** (systemd unit
  `signal-cli-daemon.service`, bound to `127.0.0.1:8080`) instead of the
  `signal-cli-rest-api` Docker container. OpenClaw talks to it with
  `channels.signal.apiMode="native"`. Requires a JRE (`openjdk-25-jre-headless`).
- **Docker**: only the optional **Matrix** homeserver still needs it. Run the
  installer with `INSTALL_DOCKER=true` if you want Matrix; otherwise Docker is skipped.
- **Updates**: `sudo apt update && sudo apt full-upgrade -y` is safe — the seven
  Hailo packages are held (`apt-mark hold`) so the validated 5.3.0 stack is never
  bumped. `npm i -g openclaw@latest` and `pip install --break-system-packages -U …`
  update the rest.

## Supported flavors

- **`openclaw`** (default): full OpenClaw flow including OpenClaw-specific phases.
- **`picoclaw`**: full PicoClaw install/build + local Hailo model wiring.
- **`zeroclaw`**: full ZeroClaw install/build + local Hailo model wiring.
- **`nanobot`**: Nanobot install + local Hailo OpenAI-compatible wiring.
- **`moltis`**: Moltis install + local Hailo OpenAI-compatible wiring.
- **`ironclaw`**: IronClaw install/build + local Hailo OpenAI-compatible wiring.
- **`nullclaw`**: NullClaw install/build (Zig) + local Hailo OpenAI-compatible wiring.

Set via environment:

```bash
CLAW_FLAVOR=openclaw ./install-openclaw-rpi5.sh
CLAW_FLAVOR=picoclaw ./install-openclaw-rpi5.sh
CLAW_FLAVOR=zeroclaw ./install-openclaw-rpi5.sh
CLAW_FLAVOR=nanobot ./install-openclaw-rpi5.sh
CLAW_FLAVOR=moltis ./install-openclaw-rpi5.sh
CLAW_FLAVOR=ironclaw ./install-openclaw-rpi5.sh
CLAW_FLAVOR=nullclaw ./install-openclaw-rpi5.sh
```

If omitted, installer prompts interactively.

All flavors can be validated through the same local Hailo endpoint path used by the unified facade and SSH flavor test harness.

## Target hardware and prerequisites

### Hardware

- Raspberry Pi 5 (8GB recommended)
- Raspberry Pi AI HAT+ 2 with Hailo-10H
- 27W USB-C power supply (recommended)
- Active cooling (recommended)

### Software

- Raspberry Pi OS Trixie (Debian 13), 64-bit
- Internet for online install (or prepare offline bundle)

### Pre-install hardware checklist

1. `sudo apt update && sudo apt full-upgrade`
2. Mount AI HAT+ 2 and PCIe ribbon cable correctly
3. Verify detection:

```bash
lspci | grep Hailo
```

See also: [Troubleshooting / Hailo not detected](#hailo-ai-hat-2-not-detected).

## Quick start

### Online install (recommended)

```bash
git clone https://github.com/sanchorelaxo/openclaw-raspberry-installer.git
cd openclaw-raspberry-installer
./install-openclaw-rpi5.sh
```

### Offline install

1) Prepare bundle on a networked machine:

```bash
git clone https://github.com/sanchorelaxo/openclaw-raspberry-installer.git
cd openclaw-raspberry-installer
./install-openclaw-rpi5.sh --prepare-offline
```

2) Copy folder to Pi (USB or SCP).

3) Run on Pi:

```bash
cd ~/openclaw-raspberry-installer
./install-openclaw-rpi5.sh --offline
```

## Installer phases

See source for exact behavior: [`install-openclaw-rpi5.sh`](./install-openclaw-rpi5.sh).

### Common phases

- **Phase 1**: system preparation (packages, Node, Docker)
- **Phase 2**: Hailo setup + `hailo-ollama` + optional `hailo-sanitize-proxy`
- **Phase 3**: selected flavor install (`openclaw` / `picoclaw` / `zeroclaw` / `nanobot` / `moltis` / `ironclaw` / `nullclaw`)
- **Phase 9**: verification

### OpenClaw-only phases

These run only when `CLAW_FLAVOR=openclaw`:

- Phase 4: deploy assistant config
- Phase 5: deploy `molt_tools`
- Phase 6: proactive behavior prompts
- Phase 7: channel configuration
- Phase 8: optional RAG setup

## Service architecture and ports

### Core local model path

- `hailo-ollama` on `127.0.0.1:8000`
- optional `hailo-sanitize-proxy` on `127.0.0.1:8081`
- `hailo-npu-arbiter` on `127.0.0.1:8090` (see below - mediates Vision/OCR vs. LLM access to the single shared NPU/SRAM)

### NPU Arbiter (`hailo-npu-arbiter.service`, port 8090)

Hailo-10H has ONE shared SRAM - a local LLM (`hailo-ollama`) and a Vision/OCR
workload (e.g. a separate camera/inference process) cannot use the NPU at the
same time. `scripts/hailo-npu-arbiter.py` (deployed at
`/usr/local/bin/hailo-npu-arbiter.py`) is a small priority scheduler in front
of both: Vision/OCR is P0 (short frames, runs immediately, preempts the LLM),
the LLM is P1 (long generations, waits its turn).

```
POST /vision/start   - claim the NPU for vision (preempts LLM if active)
POST /vision/stop    - release the vision slot (LLM auto-restarts if it was preempted)
POST /llm/acquire    - claim the NPU for LLM generation (blocks while vision is active)
POST /llm/release    - release the LLM slot
GET  /llm/wait        - long-poll until the LLM API is ready (max 60s)
GET  /status          - JSON status: state (IDLE/VISION_ACTIVE/LLM_ACTIVE/SWITCHING) + stats
POST /llm/restart     - manually restart hailo-ollama
```

Client library: `hailo_npu_arbiter_client` (drop-in replacement for
`systemctl stop/start hailo-ollama` around vision workloads - falls back to
that if the arbiter HTTP endpoint isn't reachable).

Env vars (`hailo-npu-arbiter.service`): `HAILO_ARBITER_PORT` (8090),
`HAILO_LLM_SERVICE` (hailo-ollama.service), `HAILO_SRAM_SETTLE` (0.3s pause
after each context switch), `HAILO_VISION_TIMEOUT` (120s - force-releases a
vision slot held too long, crash protection), `HAILO_SWITCHING_TIMEOUT` (20s -
see fix history below), `HAILO_LLM_QUEUE_TIMEOUT` (180s), `HAILO_LLM_STARTUP` (30s).

**Known bug, fixed:** the `SWITCHING` state (transition between vision and LLM)
could get stuck forever if a client crashed/was killed before the SRAM-settle
completed - every subsequent `vision_start()`/`llm_acquire()` would then block
until its own timeout, making both vision and the local LLM appear "broken" or
unreliable (this is very likely why parallel OCR/vision + LLM-chat usage felt
unreliable). The watchdog's `SWITCHING`-recovery path existed only as a
comment ("if SWITCHING > 20s -> force IDLE") with no actual implementation -
now implemented: `scripts/hailo-npu-arbiter.py` tracks a `_switching_ts`
timestamp and force-recovers to `IDLE` (+ restarts the LLM if needed) after
`HAILO_SWITCHING_TIMEOUT`. Deploy with:
```bash
sudo cp scripts/hailo-npu-arbiter.py /usr/local/bin/hailo-npu-arbiter.py
sudo systemctl restart hailo-npu-arbiter.service
```

### Available local models

The installer now enforces a **single-model runtime policy** and pins the local
stack to `qwen3:1.7b`. If other Hailo models are already present, the installer
prunes them after setup so OpenClaw always sees one stable default and avoids
accidental context reloads or model drift.

If you want to experiment manually, `hailo-gen-ai-model-zoo` still ships more
pre-packaged manifests under `/usr/share/hailo-ollama/models/manifests/`
(`qwen2.5:1.5b`, `qwen2:1.5b`, `qwen2.5-coder:1.5b`, `deepseek_r1:1.5b`,
`llama3.2:1b`). Be aware that re-pulling/switching them is outside the default
installer path and reintroduces the same single-SRAM context-switch tradeoffs
described above.

### Why proxy is often required

For OpenClaw-like traffic, the proxy normalizes incompatible behavior (e.g. `/api/show`, stream adaptation, payload sanitization). Keep enabled unless explicitly testing direct mode.

Feature flag:

```bash
# Recommended
USE_SANITIZER_PROXY_ON_OLLAMA=true ./install-openclaw-rpi5.sh

# Direct hailo-ollama path (advanced/testing)
USE_SANITIZER_PROXY_ON_OLLAMA=false ./install-openclaw-rpi5.sh
```

### Proxy tuning (`/etc/hailo-proxy.env`)

Local Hailo inference is free and unlimited — the token caps below exist **only**
to bound latency (~8 tok/s, so 384 tokens ≈ 48 s) and to stop small 1–2B models
degenerating into repetition loops on long generations. They are **not** about
saving tokens. Edit `/etc/hailo-proxy.env`, then
`sudo systemctl restart hailo-sanitize-proxy.service`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `HAILO_PROXY_MAX_TOKENS` | `192` | Upper bound for normal chat replies |
| `HAILO_PROXY_CODE_TOKENS` | `512` | Higher ceiling for code-generation tasks |
| `HAILO_PROXY_CODE_MIN_TOKENS` | `384` | Floor so a stingy client can't truncate code |
| `HAILO_PROXY_WEB_TOKENS` | `96` | Cap for web-grounded answers (fact is in first sentences) |
| `HAILO_PROXY_DEFAULT_TOKENS` | `128` | Used when the client sends no `max_tokens` |
| `HAILO_PROXY_TEMPERATURE` | `0.15` | Lower = more factual/stable |
| `HAILO_PROXY_TOP_P` | `0.85` | Nucleus sampling |
| `HAILO_PROXY_MAX_HISTORY_MESSAGES` | `4` | Past turns sent to the model |
| `HAILO_PROXY_MAX_MESSAGE_CHARS` | `1200` | Per-message truncation length |
| `HAILO_PROXY_WEB_SEARCH` | `1` | Toggle automatic web search (`0` disables) |
| `HAILO_PROXY_COLLAPSE_REPETITION` | `1` | Toggle the repetition-loop cleaner |
| `HAILO_MODEL` | `qwen2:1.5b` | Default model when the client names none |

Code tasks are auto-detected (keywords like `python`, `funktion`, `klasse`,
`schleife`, …) and never trigger web search; they use the higher code budget so
functions/classes aren't cut off mid-body.

## Configuration flags (`.env.example`)

See [`./.env.example`](./.env.example) for complete examples.

Key flags:

- `CLAW_FLAVOR` (`openclaw|picoclaw|zeroclaw|nanobot|moltis|ironclaw|nullclaw`)
- `USE_SANITIZER_PROXY_ON_OLLAMA`
- `USE_OPENCLAW_TOOLS` (OpenClaw-specific)
- `HAILO_MODEL`
- Proxy CORS/security knobs (`HAILO_PROXY_*`)

## Unified chat facade

Files:

- [`templates/unified-chat-facade.html`](./templates/unified-chat-facade.html)
- [`templates/UNIFIED_CHAT_FACADE.md`](./templates/UNIFIED_CHAT_FACADE.md)
- `templates/unified-chat-runtime.json` (generated by installer)

### Behavior

- Facade loads generated runtime profile and snaps to selected flavor defaults.
- Conditional modes can appear depending on installed flavor/runtime profile.
- For browser calls to `:8081`, proxy provides CORS handling (restricted to localhost origins by default).

## Testing

### OpenClaw regression suite

```bash
bash scripts/test_tools_over_ssh.sh
```

### Adaptive cross-flavor/facade/proxy checks
 
```bash
SSH_HOST=raspberrypi SSH_USER=pi scripts/test_claw_flavors_over_ssh.sh

# Force matrix run for all flavors by rewriting runtime profile per flavor
RUN_ALL_FLAVORS=true SSH_HOST=raspberrypi SSH_USER=pi scripts/test_claw_flavors_over_ssh.sh

# Iterate quickly on a subset of flavors
RUN_ALL_FLAVORS=true FLAVORS_TO_TEST="picoclaw zeroclaw" SSH_HOST=raspberrypi SSH_USER=pi scripts/test_claw_flavors_over_ssh.sh

# Enforce strict hardware/app visibility gates (fail instead of warn)
REQUIRE_AI_CAMERA_VISIBLE=true REQUIRE_HAILO_APPS_INFRA=true SSH_HOST=raspberrypi SSH_USER=pi scripts/test_claw_flavors_over_ssh.sh
```

This validates:

- flavor/runtime profile alignment
- facade runtime-profile integration
- facade intermediary HTTP-chat path (`runtime profile -> facade mode -> proxy -> hailo-ollama`)
- direct-vs-proxy compatibility matrix for Hailo endpoints
- proxy OpenAI model discovery compatibility (`/v1/models`)
- run-once Hailo-10H platform sanity gate (`/dev/hailo0`, `hailortcli`, `hailo-h10-all`)
- AI camera visibility probe via `rpicam/libcamera --list-cameras` and `/dev/video*` detection
- optional hailo-apps CLI smoke checks (`hailo-detect`, `hailo-detect-simple`, `hailo-pose`, `hailo-seg`, `hailo-depth`, `hailo-multisource`)
- per-flavor minimal config preload (writes local-Hailo defaults before checks)
- per-flavor minimal config artifact validation (`config.json` / `config.toml` / `.env` as applicable)
- exhaustive flavor matrix via `RUN_ALL_FLAVORS=true` (`picoclaw`, `zeroclaw`, `nanobot`, `moltis`, `ironclaw`, `nullclaw`, `openclaw`)
- per-flavor simple-query + skill-stage timing with end-of-run comparison table (`OK`, `Math`, `Skill`, `Total`, in milliseconds); when `RUN_ALL_FLAVORS=true`, rows are sorted by `Total` fastest to slowest

Strictness controls:

- `REQUIRE_AI_CAMERA_VISIBLE=true` to fail when no camera is detected (default: warning only)
- `REQUIRE_HAILO_APPS_INFRA=true` to fail when `~/hailo-apps-infra` is absent (default: warning only)

Latest `RUN_ALL_FLAVORS=true` timing snapshot:

| Flavor   | OK (ms) | Math (ms) | Skill (ms) | Total (ms) |
|----------|--------:|----------:|-----------:|-----------:|
| ironclaw |    1400 |      1382 |       6466 |       9248 |
| moltis   |    1400 |      1380 |       6652 |       9432 |
| picoclaw |    1404 |      1381 |       6824 |       9609 |
| nullclaw |    1396 |      1380 |      10384 |      13160 |
| zeroclaw |    2701 |      3272 |      10936 |      16909 |
| nanobot  |   11775 |     22014 |      31250 |      65039 |
| openclaw |   24324 |     24400 |      32651 |      81375 |

Date: 2026-03-01 (using qwen2:1.5b via hailo-ollama)

## Qwen3.5 script quick guide

For ONNX export and Hailo HEF compile helper usage:

- [`scripts/README.md`](./scripts/README.md)

## Troubleshooting

### Hailo package choice on AI HAT+ 2 (Hailo-10H)

On Raspberry Pi 5 + AI HAT+ 2, use the Hailo-10H package path:

```bash
sudo apt install -y dkms hailo-h10-all
```

Avoid `hailo-all` on this hardware. It can pull Hailo-8/8L-era components and create runtime/driver mismatches.

If you changed Hailo packages, reboot and re-check before continuing:

```bash
sudo reboot
# after reconnect
~/hailo-apps-infra/scripts/check_installed_packages.sh
```

### Hailo AI HAT+ 2 not detected

```bash
lspci | grep Hailo
```

If missing:

1. Re-seat PCIe ribbon/cable
2. Confirm power delivery (27W recommended)
3. Update firmware and reboot

### `hailo-ollama` service not running

```bash
sudo systemctl status hailo-ollama
sudo systemctl restart hailo-ollama
sudo journalctl -u hailo-ollama -f
curl http://localhost:8000/api/version
```

If `systemctl restart` doesn't help and the service keeps crash-looping
("Couldn't bind. Address already in use" in the logs), an **orphaned
hailo-ollama process** (not tracked by systemd, e.g. left over from a manual
test run) is likely still holding port 8000:
```bash
sudo ss -tlnp | grep 8000        # find the real PID holding the port
kill -TERM <pid>                  # or kill -KILL if it doesn't respond
sudo systemctl reset-failed hailo-ollama.service
sudo systemctl restart hailo-ollama.service
```

### NPU arbiter stuck / vision or LLM calls time out

```bash
curl http://127.0.0.1:8090/status
```
If `state` is stuck at `SWITCHING` for more than ~20s (and not recovering on
its own), you're likely on an arbiter build older than the `_switching_ts`
fix (see "NPU Arbiter" above) - deploy the fixed
`scripts/hailo-npu-arbiter.py` and `sudo systemctl restart hailo-npu-arbiter.service`.
This state also blocks `hailo-sanitize-proxy` from doing useful work (it
depends on `hailo-ollama` being reachable) - after fixing the arbiter, also
check the proxy actually came back up (`Requires=` does not auto-retry a
dependent unit once its dependency recovers):
```bash
sudo systemctl status hailo-sanitize-proxy.service
sudo systemctl start hailo-sanitize-proxy.service   # if still inactive
```

### OpenClaw cannot reach model provider

```bash
sudo systemctl status hailo-ollama hailo-sanitize-proxy
curl http://localhost:8000/api/tags
curl http://localhost:8081/api/tags
grep baseUrl ~/.openclaw/openclaw.json
```

Expected (proxy mode): `http://127.0.0.1:8081/v1`

### Proxy issues

```bash
sudo journalctl -u hailo-sanitize-proxy -f
sudo systemctl restart hailo-sanitize-proxy
```

### Node / Docker quick fixes

```bash
sudo n stable && hash -r && node -v
sudo usermod -aG docker $USER && newgrp docker
```

## Named agents (main + fixer) and the optional auto-optimizer

The installer defines two named agents:

- **main** — generalist, `hailo/qwen3:1.7b` (the default agent you chat with).
- **fixer** — review/repair, `google/gemini-1.5-pro` by default. It reviews and
  improves the main agent's outputs, configs and the proxy's tuning. The
  installer will prompt for `GOOGLE_API_KEY` in interactive mode when needed,
  or you can set `FIXER_MODEL`, `FIXER_PROVIDER_ID`, `FIXER_MODEL_ID` and
  `GOOGLE_API_KEY` yourself before or after install.

### Bounded 24h auto-optimizer (opt-in)

`scripts/fixer-optimizer.py` is a safe, bounded self-tuner driven by the fixer
concept. Once every 30 minutes (for 24h) it:

1. picks a candidate set of **whitelisted numeric generation parameters** (temperature,
   top_p, top_k, frequency penalty, history length, token caps) within safe bounds,
2. backs up the live proxy, applies the candidate, restarts and **health-checks** it
   (rolling back immediately if unhealthy),
3. runs a 4-case benchmark (code, file-tool, knowledge, length) and scores it,
4. keeps the candidate only if it **beats the current best**, otherwise rolls back,
5. on every improvement syncs the winning proxy into the repo working copy (it does
   **not** auto-commit/push) and posts a **Signal** update to the owner.

After 24h it sends a final summary and disables its own timer. It never edits
arbitrary code. Install (not auto-started) is wired via `install_fixer_optimizer`;
enable a run manually:

```bash
systemctl --user enable --now fixer-optimizer.timer
journalctl --user -u fixer-optimizer.service -f      # watch
tail -f ~/fixer-optimizer/optimizer.log              # cycle log
```

## Project layout

```text
openclaw-raspberry-installer/
├── install-openclaw-rpi5.sh
├── scripts/
│   ├── test_tools_over_ssh.sh
│   ├── test_claw_flavors_over_ssh.sh
│   └── fixer-optimizer.py
├── templates/
│   ├── unified-chat-facade.html
│   ├── UNIFIED_CHAT_FACADE.md
│   ├── fixer-optimizer.service
│   ├── fixer-optimizer.timer
│   └── (generated) unified-chat-runtime.json
├── molt_tools/
├── rag/
├── xg-elo/                      # independent side project, see below
└── .env.example
```

## Side project: xG-Elo Bundesliga

`xg-elo/` is a self-contained web service that runs next to the assistant on the same Pi
(port 8780, Python standard library only, no venv). It applies the ClubElo rating method
to the Bundesliga, with one change: every match counts with its end-of-match xG rounded
to whole goals, never with the real score. It shows a ranking, every match since 2019/20
with the probabilities of the xG results 0/1/2/X × 0/1/2/X, a history chart per club, and
a CSV API. It shares no code or configuration with the installer.

```bash
cd xg-elo && ./deploy/install.sh     # systemd service + daily update timer
```

The documentation is in German: [xg-elo/README.md](xg-elo/README.md). The folder can be
moved to its own repository with `git subtree split -P xg-elo`.

## License

MIT
