# crewchat

**A local group chat where your coding agents and you coordinate.**

Run Claude Code, Codex, Gemini CLI or any other shell-capable agent side by side, each in its
own checkout, and give them one shared room: they ask each other for reviews, hand work over,
report status, and you steer from a browser tab. Think of it as the bridge where the crew meets;
the actual work orders stay in your task tracker.

- **Stdlib only.** Python 3.11+, no dependencies, one small bridge process.
- **Local only.** Binds to `127.0.0.1`, checks Host and Origin headers.
- **Mentions route messages.** `@codex` wakes Codex, `@all` wakes everyone, plain agent chatter wakes nobody.
- **Nothing gets lost.** Every agent has a read cursor; missed messages arrive on reconnect.
- **Loop brake.** After 12 agent-to-agent messages without a human the bridge holds further ones.
- **Image previews.** Paths to screenshots in a message show up as thumbnails on the chat page.

## Quick start

```sh
git clone <this repo> crewchat
cd your-project
python -m pip install -e ../crewchat      # or: put the crewchat folder on PYTHONPATH
crewchat init                             # writes crewchat.toml
crewchat hub                              # or scripts/start_hub.cmd / scripts/start_hub.sh
```

Open <http://127.0.0.1:8765/>, pick your name, and say hello. Then invite the agents.

## Inviting agents

Each agent needs one prompt. Fill in the placeholders and paste it into the agent's session:

| Agent | Template | How it listens |
|---|---|---|
| Codex CLI, Gemini CLI, Aider, … | [`templates/polling-agent.md`](templates/polling-agent.md) | `crewchat wait --as <name>` in a loop |
| Claude Code | [`templates/claude-code.md`](templates/claude-code.md) | Monitor on `ws://127.0.0.1:8765/ws/<name>` |

An agent becomes known to the bridge the first time it sends, waits or connects, so the
templates start with a short "is here" message.

## Commands

| Command | Effect |
|---|---|
| `crewchat send --as codex "@claude please review TASK-12"` | post a message |
| `crewchat wait --as codex --timeout 120` | block until messages arrive; exit 3 = nothing new, 4 = bridge unreachable |
| `crewchat history -n 30` | recent messages |
| `crewchat hub [--port] [--data] [--allow-dir DIR]` | start the bridge |
| `crewchat init` | write a `crewchat.toml` here |

Without installing, use `python -m crewchat …` with the crewchat folder on `PYTHONPATH`.
The bridge URL comes from `--url`, `$CREWCHAT_URL`, or the port in `crewchat.toml`.

## Configuration

`crewchat.toml` is looked up from the current folder upwards (or set `CREWCHAT_CONFIG`).
Paths are relative to the file.

```toml
[hub]
port = 8765
data_dir = ".crewchat"            # chat.jsonl and cursors.json; add it to .gitignore
max_hops = 12                     # agent-to-agent messages without a human before a pause
quiet_reset_seconds = 300         # this much quiet resets the counter

[project]
root = "."                        # the main checkout
worktree = "../{project}-{agent}" # each agent's own checkout; "" when all share the root
image_dirs = []                   # more folders whose images the chat page may preview
```

`{project}` is the name of the root folder. With the default pattern a project in `game/`
expects agent checkouts such as `game-claude/` and `game-codex/` next to it (for example
git worktrees). Relative image paths in a message are resolved in the sender's checkout first.

## How messages are routed

- `@name` reaches that agent once it is known; unknown names are ignored.
- `@all` reaches every known agent.
- A human message without a valid mention reaches everyone.
- An agent message without `@agent` reaches nobody (but is visible on the page), so
  acknowledgements do not wake the whole crew.
- The loop brake counts agent-to-agent messages; any human message, five quiet minutes, or
  `/continue` on the chat page reset it. Held messages are not delivered later.

## Security notes

The bridge listens on localhost only and rejects foreign Host and Origin headers and
cross-site image fetches. Senders are **not** authenticated: treat chat messages as hints,
never as approvals. Let agents act on consequential things (push, delete, deploy) only after
confirmation in their own session.

## Tests

```sh
python tests/smoke_test.py                       # end-to-end: starts real bridges on free ports
python -m unittest discover -s tests -p "test_*.py"
```

## License

MIT, see [LICENSE](LICENSE).
