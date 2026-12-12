<p align="center">
  <img src="docs/media/brand/covey-mark.svg" width="56" alt="Covey">
</p>

<h1 align="center">Covey</h1>

<p align="center">One person, a team of coding agents.</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="https://ericxk.github.io/covey/">Live demo</a> ·
  <a href="#docs">Docs</a> ·
  <a href="README.md">中文</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/hero-dark.png">
    <img src="docs/media/showcase/hero-light.png" width="100%" alt="Left: the web workbench board on a desktop, listing what needs you, running topics, scheduled revisits and machine status. Right: a topic on a phone with a question card answered in one tap">
  </picture>
</p>

<p align="center"><sub>Demo data. One question, twice: queued on the desk board, answered with one tap on the phone. The interface is in Chinese.</sub></p>

Run a few coding agents at once and the busiest one turns out to be you: switching terminals, copying context between sessions, checking back to see whether anything stopped. Covey runs on your own dev machine. Say one line in the web workbench—or from optional channels like Feishu or WeChat—and the butler picks it up and hands it to topics that each work on their own. It only stops to ask you about things like deploying, deleting or spending money.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/brand/workflow-en-dark.svg">
    <img src="docs/media/brand/workflow-en-light.svg" width="100%" alt="Three layers: the web workbench and optional messaging channels (Feishu, WeChat, etc.) on top; the butler, project leads and topics in the middle, with memory and revisits beside them; engines, this machine, remote devices and plugins underneath">
  </picture>
</p>

## What it does

### The butler takes it, a lead sees it through

Small things go straight to one topic. Work that spans days and several threads becomes a project, run by a read-only lead that splits it up, follows up and wraps it up.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/project-dark.png">
  <img src="docs/media/showcase/project-light.png" width="100%" alt="Project page: the project and its topics on the left, the conversation with the lead in the middle">
</picture>

### One home directory, every machine

Every topic starts from the same home directory and finds repositories on this machine and others through the repo map. Code changes get their own worktree automatically. Remote machines need no agent installed, yet topics can still read and write files and run commands there.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/workspace-dark.png">
  <img src="docs/media/showcase/workspace-light.png" width="100%" alt="Workspace page: load trends for this machine and a remote training box, with each machine's repositories and worktrees below">
</picture>

### Memory that cites its source and grows on its own

Say "do it this way from now on" and Covey writes it down, along with the line it came from. Rules it infers for everything, and anything that grants permission, wait in review until you approve them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/memory-dark.png">
  <img src="docs/media/showcase/memory-light.png" width="100%" alt="Memory page: suggestions waiting for review, each marked with where it came from">
</picture>

### Hand it off and walk away

Waiting on CI or a training run? The topic sets a time to come back and stays quiet if nothing changed. It can also watch a condition and wake up early once it holds. Schedules are written in plain Chinese, such as `工作日 09:00` for weekdays at 9:00.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/schedules-dark.png">
  <img src="docs/media/showcase/schedules-light.png" width="100%" alt="Schedules page: plain-language rules and one task that fires only when its condition holds">
</picture>

### Plugin center and messaging channels

In the web workbench's plugin center, you can browse catalogs, install, upgrade, roll back or uninstall plugins in one click, edit schema-driven config forms, and complete QR sign-in directly on the page.

- **Multiple channels, no Feishu lock-in**: run stand-alone in the web workbench, connect Feishu when you want it, or install the official [WeChat 1:1 plugin](plugins/wechat-ilink/) from the plugin center and scan to sign in (sharing the same butler, topics and memory by default).
- **Standard capability slots and workbench apps**: the process-isolated v1 plugin protocol covers messaging channels, model gateways and quota sources, ACP agents, declarative skills and stdio MCP tools, background monitors with system alerts, and native workbench apps (chat, list/detail, dashboard or external links) mounted in the sidebar. See [Plugins](docs/plugins.md) and [Plugin protocol](docs/plugin-protocol.md).

Covey isn't tied to one vendor. Claude Code, Codex, Antigravity and DeepSeek Harness can each act as butler or lead, and other agents plug in over ACP. A topic can switch engines halfway and keep its context. Every turn runs in its own process, so restarting or upgrading Covey doesn't cut it off.

## Quick start

You need Linux or macOS, Python 3.10+, Node.js 22+, and one of Claude Code, Codex or Antigravity signed in on this machine. No Feishu account is required—you can start with the self-hosted web workbench alone and add Feishu or WeChat later.

```bash
git clone https://github.com/ericxk/covey.git && cd covey
./install --no-feishu    # web-only mode: skips Feishu and self-hosts the web workbench
# ./install --web        # connect Feishu alongside the self-hosted web workbench
```

- **Web-only (no Feishu)**: `./install --no-feishu` skips Feishu and `lark-cli`, builds and starts the self-hosted web workbench, and prints a 24-hour one-time login link (or approve a browser sign-in from your terminal with `covey web approve <code>`). Add `--web-public <ip-or-domain|auto>` for direct public HTTPS access.
- **With Feishu or WeChat**: run `./install --web` (or run `./install` again later) to set up Feishu with a phone QR scan. For WeChat, install the official WeChat 1:1 plugin from the web plugin center and scan to link.
- No Claude Code? The butler and leads automatically use whichever of Codex or Antigravity works on this machine.

Next, read the [five-minute guide](docs/quickstart.md). All options are in [Install](docs/install.md).

## In Feishu

If you also connect Feishu, here is how it looks in chat. Try it before installing: open the [live demo](https://ericxk.github.io/covey/), or the [local demo page](docs/demo/index.html) in a clone.

<details>
<summary>Show the Feishu walkthrough and six cards</summary>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/demo/flow-en-dark.gif">
    <img src="docs/media/demo/flow-en-light.gif" width="640" alt="One line in a Feishu chat, the butler opens a topic, one question answered, the result comes back">
  </picture>
</p>

<p align="center">
  <img src="docs/media/screenshots/02-task-card.png" width="32%" alt="Task card: live progress, add a note, switch engines or open the web page">
  <img src="docs/media/screenshots/06-question-card.png" width="32%" alt="Question card: tap an option to answer; there is no default">
  <img src="docs/media/screenshots/03-answer-card.png" width="32%" alt="Answer card: conclusion, outputs and a summary of changes">
</p>
<p align="center"><sub>Task · Question · Answer</sub></p>

<p align="center">
  <img src="docs/media/screenshots/07-stopped-card.png" width="32%" alt="Stopped: why it stopped and what to do next, with a one-tap model switch when quota runs out">
  <img src="docs/media/screenshots/08-switch-card.png" width="32%" alt="Switch: change engine or model mid-topic without losing context">
  <img src="docs/media/screenshots/09-board.png" width="32%" alt="Board: what is waiting on you, what stopped, what has results">
</p>
<p align="center"><sub>Stopped · Switch · Board</sub></p>

<sub>Rendered from Covey's real card data with demo content. Cards are in Chinese, as in the product.</sub>

</details>

## Safety

In a private chat the bot serves only the person who deployed it. Add it to a group and anyone there can put it to work, using your machine, credentials and quota, so only add it to groups you trust. Deploying, deleting, spending money, sending anything outward and tying up a machine always wait on a question card for you to confirm; nothing is approved by default. Credentials and personal paths stay on your machine. Plugins are verified by SHA-256 and preview declared hosts, paths and permissions before install; isolated plugin subprocesses never inherit host secret environment variables, and plugin credentials stay encrypted locally. Covey never works around an official safety refusal: the turn stops, and for a couple of categories it retries once on an older model, as Anthropic recommends. See [SECURITY.md](SECURITY.md).

## Docs

The docs are in Chinese. [Five-minute guide](docs/quickstart.md) · [Install](docs/install.md) · [Usage](docs/usage.md) · [Butler](docs/butler.md) · [Projects](docs/projects.md) · [Web workbench](docs/web.md) · [Plugins](docs/plugins.md) · [Plugin protocol](docs/plugin-protocol.md) · [Troubleshooting](docs/troubleshooting.md) · [Glossary](docs/glossary.md) · [Architecture](docs/architecture.md) · [All docs](docs/)

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Covey is released under the [MIT License](LICENSE).

<sub>A covey is a small flock of quail.</sub>
