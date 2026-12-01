# Claude CLI adapter (`claude_adapter.py`)

An OpenAI-compatible `POST /v1/chat/completions` in front of the Claude Code CLI (`claude -p`), for the phone app
and the server when the model should come from a node that is signed in to Claude Code (subscription OAuth) rather
than from an API key (#67 P3d). One file, standard library only. **This directory is the canonical copy**; the node
runs a byte-for-byte copy of it (see Deployment).

What it does, per request:

- Takes the `system` message as `--system-prompt`, the other messages as one user turn (`text` and
  `data:image/...;base64,` images → Claude content blocks), and runs `claude -p` with **tools off**,
  `--strict-mcp-config` (no claude.ai connector tools or instructions), `--setting-sources project` in an empty
  working directory (no user hooks or settings), `--no-session-persistence`. The OAuth token is never read or
  copied: the CLI uses its own login.
- Replies with the last `result` event as `choices[0].message.content` and the usage counts.
- Logs timing and counts only — never prompt text or images. The `ok` line also carries `warm=1|0` (prewarmed
  process or not) and the CLI's own `cli_ms` / `api_ms` from the `result` event, so start-up cost stays measurable.
  Since iphone-agent-cast#141 it also carries `slot_ms` (the wait for one of the `ADAPTER_CONCURRENCY` slots) and,
  with prewarm, `in_first_ms` / `in_result_ms` / `in_exit_ms` — ms from the input line going in to the first stdout
  line, to the `result` event and to the process exit. They say where the ~0.5 s between `ms` and `cli_ms` goes
  (2026-12-01: ~0.1 s in an offline run with a fake API, ~0.54 s on the node). The node's first measurement
  (12-01, 22 prewarmed requests) put it after the reply: `result` line → exit p50 0.55 s.
- **Replies at the `result` line** (iphone-agent-cast#141): the adapter answers as soon as the CLI prints its
  `result` event and lets the process finish its own shutdown off the request path (`ADAPTER_EXIT_GRACE`, 30 s,
  then it is ended). A separate `cli exit <ms>ms after reply rc=<rc>` line records that exit. Without a `result`
  event the adapter waits for the exit as before; the reply text and `ADAPTER_TIMEOUT` are unchanged.

## Prewarm (iphone-agent-cast#136)

Starting `claude -p` costs time before the model is even asked. Measured on the node (2026-10-31, `/usr/bin/claude`,
the adapter's exact flags): a fresh process sends its first API request **0.77 s** after its input arrives; one that was
started ahead and left waiting on stdin sends it **0.045 s** after (3 runs each; also after 10 s of waiting). End to end
through the adapter (`haiku`, 4 requests each), request time minus `api_ms` went from **1.54–1.60 s** (fresh) to
**0.58–0.81 s** (prewarmed).

So after each request (once its reply is in hand) the adapter starts the next process for the same command — model,
effort and system prompt — and leaves it waiting. The next request with that command uses it (`warm=1`); any other
runs fresh as before (`warm=0`) and leaves one waiting for itself. At most `ADAPTER_PREWARM_MAX` wait at once (the
oldest is ended first); one that waited `ADAPTER_PREWARM_MAX_AGE` seconds, or died, is ended (swept every 30 s), so an
idle phone leaves nothing running. The Cast app sends three fixed system prompts (`AgentPrompts.planner`, `.actor`,
`.check`), so at most three wait during a session. A waiting process is ~220 MB RSS, writes nothing while it waits
(332 s measured) and ends by itself when the adapter exits (its stdin closes); one that still answered after 240 s of
waiting was measured. Processes are ended with stdin closed and SIGTERM first, SIGKILL only after 5 s: SIGKILL alone
leaves `~/.claude/sessions/<pid>.*` and a `cc-socks` socket behind (#116 review). A waiting process that died is
retried fresh, and a failed prewarm start never fails a request. `ADAPTER_PREWARM=0` (or
`ADAPTER_PREWARM_MAX_AGE<=0`) runs one `subprocess.run` per request as before — only the log line gains `warm=0`
and the timings — the rollback without a code change.

## Model and effort

| Request | Effect |
|---|---|
| `model: sonnet` / `opus` / `haiku` / `claude-…` | passed to `--model`; anything else → `ADAPTER_DEFAULT_MODEL` (`sonnet`) |
| `model: claude-sonnet-5-5@low` | the suffix names the effort (`low`, `medium`, `high`, `xhigh`, `max`) → `--effort low`. The app has no effort field, so this is how an A/B is run from its model settings |
| `reasoning_effort: low` (body) | same, when the model has no suffix |
| `ADAPTER_EFFORT=low` (env) | the default when neither names one; unset = the CLI's own default |

Precedence: model suffix → body → env. An unknown level is ignored, not sent. The log line carries
`effort=<level|default>`.

Measured 2026-10-22 (#67): `low` cuts the model's think time about 25 % on text-only steps and not at all on
screenshot-judging steps, and made the planner ignore "Plain text only, in English" once on a replan — the fleet runs
the default.

## Settings (environment)

| Variable | Default | Meaning |
|---|---|---|
| `ADAPTER_TOKEN_FILE` | (required) | file with the bearer token the app sends (`Authorization: Bearer …`); mode 0600 |
| `ADAPTER_HOST` / `ADAPTER_PORT` | `127.0.0.1` / `18765` | bind address — the tailnet address on the node, never a public one |
| `CLAUDE_BIN` | `claude` | the CLI to run |
| `ADAPTER_WORKDIR` | `./empty` next to the script | the CLI's cwd: keep it empty so no project settings apply |
| `ADAPTER_TIMEOUT` | `110` | seconds per request |
| `ADAPTER_DEFAULT_MODEL` | `sonnet` | fallback model |
| `ADAPTER_CONCURRENCY` | `2` | parallel CLI runs |
| `ADAPTER_EFFORT` | (unset) | default effort, see above |
| `ADAPTER_SHOT_DIR` | (unset) | keep every screen image here (folder 0700, images 0600, `shot-<time>-<id>-<n>.jpg`); unset = not kept |
| `ADAPTER_SHOT_DAYS` | `7` | kept images older than this are deleted (swept at most once an hour, only `shot-*` files) |
| `ADAPTER_PREWARM` | `1` | start the next `claude -p` ahead (see Prewarm); `0` = one fresh process per request |
| `ADAPTER_PREWARM_MAX` | `4` | most processes waiting at once (one per command) |
| `ADAPTER_PREWARM_MAX_AGE` | `300` | seconds a process may wait before it is ended |

Only the images are written — no prompt text, no replies. Keep the folder on the node itself; it holds what was on
the phone's screen (owner decision 2026-10-23: kept on the node for a week so a run can be looked at afterwards).

`GET /v1/health` → `{"ok": true}` without a token.

## Deployment

The node that is signed in to Claude Code runs the adapter as a systemd unit for the phone app over Tailscale:

| | |
|---|---|
| unit | `hidagent-claude-adapter` (`hidagent-claude-adapter.service` here is the deployed unit) |
| user / dir | an unprivileged user / `~/.local/share/hidagent-claude/` |
| script | `…/adapter.py` (0600) = this `claude_adapter.py` |
| token | `…/token` (0600) — the same value the phone app and the task inbox (`hidagent-inbox`) use; never in the repo or the Wiki |
| bind | the node's Tailscale address, port 18765; UFW allows it on `tailscale0` only |
| CLI | `/usr/bin/claude` |

Deploying a change (a service restart: owner approval, like any node mutation):

```sh
scp server/adapter/claude_adapter.py <node>:/tmp/adapter.py.new
ssh <node> 'D=/home/<user>/.local/share/hidagent-claude; cp -p $D/adapter.py $D/adapter.py.bak-$(date -u +%Y%m%dT%H%M%SZ)
  && install -o <user> -g <user> -m 600 /tmp/adapter.py.new $D/adapter.py && rm /tmp/adapter.py.new
  && python3 -m py_compile $D/adapter.py && systemctl restart hidagent-claude-adapter && systemctl is-active hidagent-claude-adapter'
curl -s http://<tailnet-address>:18765/v1/health
```

Then one real request from a client (the app, or `curl` with the token) and check the journal line
(`journalctl -u hidagent-claude-adapter -n 1`) shows `ok model=… effort=…`. Roll back by restoring the newest
`adapter.py.bak-*` and restarting. Compare the deployed file with this one by `sha256sum` on both sides.

Before `--effort` support the deployed file was `ND-4035` in the family Wiki (2026-10-17, `--strict-mcp-config`);
the 2026-10-22 deployment added the effort rules above. Wiki: the node's CHANGES page.

## Tests

`tests/test_claude_adapter.py` pins the model/effort rules, the content blocks and the exact `claude -p` command
(no CLI is run: `subprocess.run` is replaced), and prewarm: reuse, refill, the age/count/death limits, timeouts and a
failed start (`spawn` is replaced).
