# Agent Office

> Watch your multi-tool AI agents work together. Know what every token costs. *(Formerly Codex Office)*

[中文](README.md) · English · [User guide](docs/usage.en.md) · [Releases](https://github.com/kjwlegend/agent-office/releases) · [MIT](LICENSE)

**See AI collaboration across tools, spot tasks that need your attention, and track token spend in one local workspace.**

Agent Office automatically discovers default local, read-only records from **Codex, Claude Code, Gemini CLI, Antigravity, Cursor, OpenCode, Oh My Pi, pi, DeepSeek Harness, Grok, and ZCode**, brings every agent, chat, and subagent into an interactive **2D Pixel Studio** and **3D Office**, and breaks down tokens, cache hits, and API-equivalent estimates across tools, projects, **9 model families (GPT / Claude / Gemini / Grok / Step / DeepSeek / GLM / Kimi / Qwen)**, models, and time.

## Supported AI Agent Tools

Local telemetry is automatically discovered at startup from default directories in strict read-only mode (no extra API keys, no sign-in, no cloud uploads, and conversation bodies are never stored):

| Agent Tool | Auto-discovered Path | Usage & Pricing Telemetry | Visual Office / Subagent Graph |
| --- | --- | --- | --- |
| **Codex** (OpenAI) | `~/.codex` (supports `CODEX_HOME`) | Tokens, cache reads, API-equivalent cost | Main agents, subagents, business delegation & `codex://` links |
| **Claude Code** (Anthropic) | `~/.claude`, `~/.config/claude` | Tokens, cache reads/writes, stream dedup & pricing | Main chats, subagents & role metadata |
| **Gemini CLI** (Google) | `~/.gemini` | Tokens, cache reads & pricing | Session activity & project mapping |
| **Antigravity** (Google) | `~/.gemini/antigravity`, `~/.gemini/antigravity-cli` | Tokens, cache reads, Neon/Hydrogen model pricing | Main sessions, subagent orchestration & live status |
| **Cursor** | `~/.cursor` | Local agent transcripts & tracking stats | Session activity & project mapping |
| **OpenCode** | `~/.local/share/opencode` | Local SQLite session & token telemetry | Session activity & project mapping |
| **Oh My Pi** | `~/.omp` | JSONL sessions, cache reads/writes, reasoning tokens & multi-provider pricing | Session activity, parent-child links & project mapping |
| **pi** | `~/.pi` | JSONL sessions, `usage`/`compaction` events & multi-provider pricing | Session activity, parent-child links & project mapping |
| **DeepSeek Harness** | `~/.dsh` | Multi-frame `.jsonl.zstd` / `.jsonl` streaming & projection caches | Session activity, reasoning effort & project mapping |
| **Grok** (xAI) | `~/.grok` | Session streams, `signals.json` & deduplicated `unified.jsonl` | Session activity & project mapping |
| **ZCode** (Zhipu) | `~/.zcode` | Session & CLI execution JSON/JSONL records with GLM & multi-model pricing | Session activity & project mapping |

## New 2D Pixel Studio: Multi-Agent Workspace & Character Conversations

![Agent Office 2D Pixel Studio (Cozy Studio) with fictional projects and multi-tool agents](docs/images/pixel-cozy.en.png)

The new **2D Pixel Studio** puts agents from every tool into color-coded outfits working side by side inside a lively pixel studio:

- **Three switchable pixel art themes:**
  - **Cozy Studio:** warm wood floor planks, Edison fairy string lights, drifting window clouds, steaming espresso bar, and a retro arcade cabinet.
  - **Cyber Night:** deep navy neon LED strips, starry skyline windows, glowing cyber effects, and a matching dark frosted HUD.
  - **Garden Loft:** light timber tiles, hanging botanical ivy with blossoms, and gently falling pixel petals.
- **Paired character dialogues & Office Radio:** coworkers spark bilingual paired banter grounded in real projects, models, and cross-tool handoffs (complete with golden signal arcs). Trigger new chats anytime with **Spark chat**, or open **Office dialogue radio** to browse live banter and click any entry to focus that character.
- **Playful studio details & effects:** floating anti-gravity halos for Antigravity agents, dual-monitor desks for main agents, customizable human/cow/horse pixel characters, live wall clocks, blinking server racks, flowing cable data packets, and an interactive roaming **office tabby cat**.
- **Multi-tool filter pills:** filter the studio floor by Codex, Claude Code, Gemini CLI, Antigravity, Cursor, or OpenCode in one click.

![Agent Office 2D Pixel Studio (Cyber Night with Office Dialogue Radio) using fictional data](docs/images/pixel-cyber.en.png)

## 3D Office, Single Cells & 2D Relationship Graph

![Agent Office 3D virtual office with fictional projects and multi-tool agents](docs/images/office.en.png)

Alongside Pixel Studio, the workspace continues to ship upgraded **3D Office**, **Single cells (Prison)**, and **2D Graph** views—now enhanced with color-coded multi-tool chips, warmer studio lighting, adaptive quality, active-branch link tracing, a **Needs my attention** queue, and per-character visual customization.

## Modern Usage Analytics: Clear Multi-Tool Token Accounting

![Agent Office usage overview with fictional multi-tool data](docs/images/overview.en.png)

Refined through three full layout and aesthetic iterations, all six pages (Overview, Agent canvas, Projects, Models, Explore, Data & methodology) share a cohesive modern studio design, semantic provider colors, and synchronized date, tool, project, and model filters:

| Page | What it helps you do |
| --- | --- |
| **Overview** | Track API-equivalent cost, total tokens (with cached/uncached/output split bar), continuations, cache hit ring, **multi-agent tool breakdown** cards, and a spline-enhanced daily trend chart. |
| **Subscriptions & quotas** | Auto-reads Codex `rate_limits` and official Antigravity CLI (`agy`) quotas with multi-window reset countdowns, empirical cycle-calibrated remaining-token estimates, and an S3 / R2 / Aliyun OSS multi-device aggregation panel. |
| **Agent canvas** | Switch seamlessly between 2D Pixel Studio, 3D Office, Single cells, and 2D Graph to inspect cross-tool work, character banter, and items needing attention. |
| **Projects & details** | Review active project summaries, multi-tool pill badges, and sparklines, then drill down into per-project daily trends and model mix. |
| **Models** | Inspect **9 model families (GPT / Claude / Gemini / Grok / Step / DeepSeek / GLM / Kimi / Qwen)** via an interactive breakdown bar and family filter pills, plus per-model cards and main vs. subagent shares. |
| **Explore** | Start from 9 presets including **Tool comparison**, **Model family**, and **Device comparison**, or combine **20 dimensions** (device, agent tool, model family, provider, reasoning effort, weekday × hour heatmap, and more) across charts and tables. |
| **Data & methodology** | Check connection status and default local paths for all 11 agent tools, pricing coverage, unpriced models, and exact calculation formulas. |

*All preview screenshots use fictional projects (Coffee Shop / Orbit Notes), invented agents, and synthetic usage data.*

## What's New in v0.5.0

- **Rebranded as Agent Office:** updated product branding, icons, bilingual guides, and repository links to **Agent Office** (`kjwlegend/agent-office`) while keeping existing local databases, R2 sync prefixes, and browser preferences seamlessly compatible.
- **11 AI Agent Tools Supported Out of the Box:** expanded beyond Codex, Claude Code, Gemini CLI, Antigravity, Cursor, and OpenCode with read-only default-path collectors, live office observation, and dedicated 2D Pixel Studio & 3D Office styling for **Oh My Pi (`~/.omp`), pi (`~/.pi`), DeepSeek Harness (`~/.dsh`, including multi-frame `.jsonl.zstd` streaming), Grok (`~/.grok`), and ZCode (`~/.zcode`)**.
- **9 Model Families & Upgraded 2026 Pricing Engine:**
  - Unified classification and color palettes across **GPT, Claude, Gemini, Grok, Step, DeepSeek, GLM, Kimi, and Qwen**;
  - Added an interactive **Model Family Breakdown** bar and clickable family filter pills on the Models page, plus a **`Model family`** dimension and preset in Explore;
  - Upgraded `PriceBook` route-prefix/tag/effort normalization and per-model long-context thresholds (200K for Claude & Grok, 272K for OpenAI), covering 2026 releases including Grok 4.7, DeepSeek V4, GLM-5.3, Kimi K3.1, Qwen 3.8, and Step 5.
- **Built on v0.4.x:** includes v0.4.4's change-gated indexed incremental cache & SSE push stream (eliminating multi-GB full-table scan CPU spikes), the Blender 5.2 resculpted 3D Office with Daylight/Cyber Night lighting, docked Studio Inspector, 3-column Subscriptions & Quotas dashboard (`agy` CLI probe), and S3 / Cloudflare R2 / Aliyun OSS multi-device cloud sync.

## Quick start

You need **Python 3.10+**, available timezone data, and a modern browser. Startup automatically scans local records from installed agent tools in read-only mode. 3D scenes use WebGL2, while the default 2D Pixel Studio and 2D Graph work cleanly without WebGL2.

```bash
git clone https://github.com/kjwlegend/agent-office.git
cd agent-office
cp config.example.json config.json
python3 codex_usage.py serve --port 8766
```

Open [http://127.0.0.1:8766/codex-usage-report.html](http://127.0.0.1:8766/codex-usage-report.html). Startup incrementally scans usage and generates a 30-day report before serving the local workspace. Keep the terminal running and press `Ctrl+C` to stop.

The example uses the `Asia/Shanghai` timezone; adjust it as needed and reuse your existing `config.json` on later launches. After configuration, macOS users can also double-click `run-workspace.command` to open the office or `run-dashboard.command` to generate an offline report.

## Development and contributions

The project uses Python's standard library, plain HTML / CSS / JavaScript, and locally bundled Three.js, with fully portable offline HTML snapshots. Contributions to multi-tool adapters, pixel/3D visuals, analytics, and localization are welcome.

[Tests and preview generation](tests/README.md) · [Blender asset authoring](assets/blender/README.md) · [Three.js build](dashboard/vendor/README.md)

## License

[MIT License](LICENSE). Three.js uses its [upstream MIT license](dashboard/vendor/three-LICENSE.txt). Agent Office is an independent community project with no official affiliation with OpenAI, Anthropic, or Google.
