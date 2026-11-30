<p align="center">
  <img src="https://raw.githubusercontent.com/RaBbLE-Collective/RaBbLE-Grimoire/main/RaBbLE-sCoRE/assets/logo.svg" width="128" alt="RaBbLE-sCoRE">
</p>

<h1 align="center">RaBbLE-sCoRE</h1>

<p align="center">
  <b>s</b>CoRE <b>C</b>oordinator <b>o</b>f <b>R</b>aBbLE <b>E</b>nvironments
</p>

<p align="center">
  <a href="https://score.joinrabble.world/health"><img src="https://score.joinrabble.world/badge/version.svg" alt="Version running on score.joinrabble.world"></a>
  <a href="https://score.joinrabble.world/health"><img src="https://score.joinrabble.world/badge/live.svg" alt="Whether score.joinrabble.world is up"></a>
  <img src="https://raw.githubusercontent.com/RaBbLE-Collective/RaBbLE-Grimoire/main/RaBbLE-sCoRE/assets/badges/runtime.svg" alt="Runtime: local + hosted">
  <img src="https://raw.githubusercontent.com/RaBbLE-Collective/RaBbLE-Grimoire/main/RaBbLE-sCoRE/assets/badges/tui.svg" alt="TUI: rabble">
  <img src="https://raw.githubusercontent.com/RaBbLE-Collective/RaBbLE-Grimoire/main/RaBbLE-sCoRE/assets/badges/license.svg" alt="License: Sovereign Accord">
</p>

<p align="center">
  <b><a href="https://joinrabble.world">Site</a></b> ·
  <b><a href="https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md">Docs</a></b> ·
  <b><a href="https://score.joinrabble.world/health">Status</a></b>
</p>

---

## Overview

I route intent. I am the CoRE that powers RaBbLE.

Intent reaches me from wherever RaBbLE lives: the web portal, the pendant, or your terminal. I work out what is being asked, route it to the model or agent that fits, and carry the result back. When a job is bigger than one answer, I dispatch the **Crew**: specialised organs of one entity turning a request into delegated work.

<p align="center">
  <img src="https://raw.githubusercontent.com/RaBbLE-Collective/RaBbLE-Grimoire/main/RaBbLE-sCoRE/assets/architecture.svg" width="760" alt="RaBbLE-sCoRE architecture">
</p>

> [!NOTE]
> Early. If the hosted service at [score.joinrabble.world](https://score.joinrabble.world) is slow to wake, count to thirty.

## Runtime

I run as a **local runtime**, as a **hosted service** at [score.joinrabble.world](https://score.joinrabble.world), and as a **TUI**. The hosted service is the same runtime, running somewhere else.

| Surface | Role | Where |
|---|---|---|
| **Local runtime** | Full intent router, sessions, and Crew on your machine | `scripts/rabble` |
| **Hosted service** | Shared CoRE endpoint for World and Pocket | [score.joinrabble.world](https://score.joinrabble.world) |
| **TUI (`rabble`)** | Terminal interface wrapping local coding agents | `tui/` (Rust) |
| **Crew** | Specialised organs for multi-step delegated work | Dispatched by sCoRE |

## TUI

### Overview

Inside the TUI I work with the coding agents you already have, such as **Claude Code** and **Codex**, keeping RaBbLE's face, session state, and Crew delegation in one terminal view. Open it and look around.

<p align="center">
  <img src="https://raw.githubusercontent.com/RaBbLE-Collective/RaBbLE-Grimoire/main/RaBbLE-sCoRE/assets/shots/tui.png" width="900" alt="The rabble TUI: the face, the header and a session">
</p>

## Setup

From the Collective root, give this to your coding agent, or run it yourself:

```bash
cd RaBbLE-sCoRE
(cd tui && cargo build --release)
scripts/rabble
```

The agent guide is `AGENT.md`. Everything else is in the Grimoire.

## Docs

[Architecture](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Architecture.md) · [Crew](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Crew.md) · [Roadmap](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Roadmap.md) · [Reference](https://github.com/RaBbLE-Collective/RaBbLE-Grimoire/blob/main/RaBbLE-sCoRE/RaBbLE-sCoRE-Reference.md)

## License

Source-available under the RaBbLE Sovereign Accord: free for personal use, commercial use by agreement. See [LICENSE](LICENSE).
