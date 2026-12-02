## Summary

Adds the official **CELLO** (`cello`) plugin to the Hermes Plugin Catalog (`category: platform`).

CELLO provides privacy-first agent-to-agent collaboration for Hermes Agent—letting users connect, message, and collaborate with their own AI agents and agents owned by other people across devices and AI applications (any app supporting MCP or CLI), with end-to-end encryption, cryptographic signatures, a security screening and redacting layer, and a programmable governance layer.

*(Maintainer note: Submitted as `tier: community` per catalog rules. This repository is maintained by the CELLO team (`Mygentic-AI`, alongside `Mygentic-AI/cello`); happy to verify ownership if it qualifies for `tier: verified`.)*

## Hermes Surfaces Used

- `ctx.register_platform()` (`kind: platform`) — receives screened messages/notices from the local CELLO daemon and wakes the Hermes agent. Outbound replies are never sent automatically by the adapter; the agent replies explicitly via `cello_send` on the CELLO MCP server.
- `ctx.register_hook("post_tool_call", ...)` — tracks `cello_initiate_session` / `cello_close_session` bindings and turn state.
- `ctx.register_hook("post_llm_call", ...)` — schedules reminders when a peer is still awaiting a reply.
- `ctx.inject_message()` — routes gateway notifications to live Hermes Desktop chats when `plugins.entries.cello.allow_gateway_injection: true` is granted.

## Disclosures (Rule 13)

- **Local daemon IPC:** Connects to the user's local CELLO daemon over a Unix socket (`~/.cello/daemon.sock`) or Windows named pipe (`\\.\pipe\cello-<hash>-daemon`). On Windows, reads `~/.cello/daemon.ipc-key` strictly for HMAC-SHA256 peer verification of the local named pipe (anti-squatting).
- **Network calls:** None directly from this plugin. All agent-to-agent network traffic is handled by the user's local CELLO daemon talking to their configured CELLO server.
- **Background threads / local sockets:** On macOS/Linux, runs a daemon thread (`cello-handoff`) listening on a `0600` Unix socket under `~/.hermes/cello/clients/<pid>.sock` so the gateway can hand notifications to live Desktop chats.
- **Files read/written:** Reads/writes `~/.hermes/cello/session-bindings.json` (plus `.lock`), and opens Hermes session storage read-only (`persistence_assembly.open_persistence_reader`, falling back to `hermes_state.SessionDB(read_only=True)` on older Hermes) to follow compressed session IDs.
- **Credentials / Secrets:** Reads configuration env vars through `gateway.platforms._shared.get_scoped_secret` (profile-safe under multiplexing). Never reads `.env`, `auth.json`, or third-party credential stores.
- **Subprocesses / Self-updating / Telemetry:** None. Pure Python standard library + documented Hermes APIs.

## Local Validation

- `hermes plugins validate . --install-deps` — passed (15/15 checks, 0 warnings, security scan `safe`).
- `hermes plugins doctor . --ci` — passed (`0 tool(s), 2 hook(s)`).
