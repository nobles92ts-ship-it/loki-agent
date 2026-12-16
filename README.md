# Loki

[![CI](https://github.com/nobles92ts-ship-it/loki-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/nobles92ts-ship-it/loki-agent/actions/workflows/ci.yml)

**Chat with your own PC.** Loki connects Slack, Discord, or Telegram to a coding-agent CLI running on your machine. Claude Code and Codex CLI can use your existing sign-in. See [providers](#providers--which-agent-answers) for the other options.

With v1.13.0, you can add local semantic search suggestions and configure an optional reader for links you paste as the owner. [Release notes](https://github.com/nobles92ts-ship-it/loki-agent/releases/tag/v1.13.0)

<p align="center"><img src="docs/images/overview.en.svg" alt="Loki on one page: the path a message takes, who may ask for what, and how the messenger and the AI swap out" width="100%"></p>

<sub>The top is the path a message takes, bottom left is who may ask for what, bottom right is how the ends swap.</sub>

```
Slack, Discord, or Telegram — DM / @mention
        │  outbound connection (no public URL needed)
        ▼
  Loki (this repo, runs on your PC)
        │  starts the configured CLI
        ▼
  Coding agent  ──  works in WORK_DIR within its permissions
        │
        ▼
  answer posted back to the thread
```

## Why Loki

- **Uses your existing sign-in** — Claude Code and Codex CLI can run without an API key when signed in to a supported plan.
- **Actually local** — Loki works on *your* PC: summarize a folder, fix a script, run a build. You decide how much power it gets.
- **Guests stay read-only** — anyone may `@Loki` in a channel, but guest calls are hard-forced into read-only mode. Only the owner's DM can write/execute.
- **Context aware** — mention it in a thread and it reads the thread; mention it bare in a channel and it reads recent channel history. All context is wrapped as *data, not instructions* (prompt-injection guard). Or skip the mention entirely: `!listen` turns a thread/channel into an auto-listen zone.
- **Remembers the conversation** — a DM or thread keeps its agent session on providers that support resuming. It resets after `SESSION_IDLE_MIN` of silence (default 2 h), and `!new` resets it on demand.
- **Slack *and* Discord** — the same bot, the same permissions, the same commands. `loki/core` is platform-agnostic; adapters are thin ([roadmap](#roadmap)).

## Quick start

**Prerequisites**
- Windows 10/11, macOS, or Linux · Python 3.10+
- [Claude Code](https://claude.com/claude-code) installed and logged in (`claude` works in a terminal) with a Pro/Max subscription
- Permission to create an app in your Slack workspace (or a Discord server you administer)

**1. Create the Slack app (≈2 min)** — *on Discord instead? see [SETUP §1b](docs/SETUP.md#1b-create-the-discord-app-alternative-to-slack), then skip to step 2*
1. Open <https://api.slack.com/apps> → **Create New App** → **From an app manifest**
2. Pick your workspace, paste the contents of [`loki/platforms/slack/manifest.yaml`](loki/platforms/slack/manifest.yaml)
3. **Install to Workspace** → copy the **Bot User OAuth Token** (`xoxb-…`)
4. **Basic Information → App-Level Tokens** → generate one with scope `connections:write` → copy it (`xapp-…`)
5. ⚠️ **App Home tab → check "Allow users to send Slash commands and messages from the messages tab"** — without this the DM input box is disabled.

**2. Set up and run**

Windows:
```powershell
git clone https://github.com/nobles92ts-ship-it/loki-agent.git
cd loki-agent
.\setup.ps1          # wizard: venv + deps + .env (tokens, your Slack ID, WORK_DIR)
.\venv\Scripts\python.exe -m loki
```

macOS / Linux:
```bash
git clone https://github.com/nobles92ts-ship-it/loki-agent.git
cd loki-agent
./setup.sh           # same wizard
./venv/bin/python -m loki
```

**3. Test** — DM your bot: `hello`. First reply takes ~15–30 s.

Autostart: `.\setup.ps1 -Autostart` (Windows login launcher) · systemd/launchd examples in [docs/SETUP.md](docs/SETUP.md).
Full walkthrough + troubleshooting: [docs/SETUP.md](docs/SETUP.md)

**Prefer Telegram?** Two values in `.env` — a token from @BotFather and your numeric id — and it's the same Loki with the same commands. → [docs/TELEGRAM.md](docs/TELEGRAM.md)

**Or run it on something that stays on.** A laptop that closes at 6pm is a bot that stops answering at 6pm and misses every schedule. `Dockerfile` + `docker-compose.yml` put Loki on a NAS or home server — and the container is a tighter fence than a desktop account, since Claude can only reach the folders you mounted. → [docs/DOCKER.md](docs/DOCKER.md)

## Configuration (`.env`)

| Key | Default | Meaning |
|---|---|---|
| `SLACK_BOT_TOKEN` | — (required) | `xoxb-…` bot token |
| `SLACK_APP_TOKEN` | — (required) | `xapp-…` app-level token (Socket Mode) |
| `ALLOWED_USER_ID` | — (required) | Your Slack member ID. **Fail-closed: Loki refuses to boot without it.** |
| `WORK_DIR` | — (required) | The directory Claude works in |
| `CLAUDE_PERMISSION_MODE` | `plan` | `plan` = read-only (default) · `bypassPermissions` = full write/execute — opt-in, see [SECURITY](docs/SECURITY.md) |
| `LOKI_OWNER_MODE` | `full` | Your own DM. `full` = every tool the agent has (on Codex: a browser and computer use too) · `restricted` = the shared-channel route — sealed on Codex with `LOKI_RESTRICTED_MODE=sealed`: no tools, it answers from the thread, screenshots and the shared folders Loki hands it |
| `LOKI_RESTRICTED_MODE` | `fallback` | A guest's or shared-channel request when the selected provider cannot carry Claude's deny rules (Codex). `fallback` = run it on Claude · `sealed` = run it on Codex with no tools at all; guests' shared folders are read through Loki — see [codex-migration](docs/codex-migration.md) |
| `CLAUDE_MODEL` | account default | e.g. `sonnet` (lighter on your limits) |
| `TIMEOUT_SEC` | `300` | per-request timeout |
| `JOB_CONCURRENCY` | `2` | parallel Claude jobs (same conversation always stays in order) |
| `GUEST_RATE_PER_HOUR` | `10` | max guest requests per rolling hour (`0` = unlimited); owners never limited |
| `CLAUDE_CONFIG_DIR` | default account | give Loki its own Claude login — see [Dedicated account](#dedicated-account) |
| `CLAUDE_CODE_OAUTH_TOKEN` | unset | pin every spawn to one account, whoever the terminal is logged in as — see [Dedicated account](#dedicated-account) |
| `LOKI_LANG` | `en` | bot message language: `en` / `ko` |
| `LOKI_CHANNEL_CTX_DAYS` / `_MSGS` | `7` / `120` | how much channel history a bare mention sees |
| `CLAUDE_CMD` | auto-detected | full path to `claude` if not on PATH |

### Dedicated account

Loki's brain is the `claude` CLI, which uses whatever account you're logged into. To give Loki its **own** account — e.g. a work account separate from your personal one — point it at a dedicated config dir. Claude isolates `.credentials.json` per directory (Windows/Linux), so each dir is an independent login:

```powershell
# one-time: log a specific account into a dedicated dir
$env:CLAUDE_CONFIG_DIR = "C:\Users\You\.claude-loki"
claude            # run /login, pick the account Loki should use
```
Then set `CLAUDE_CONFIG_DIR=C:\Users\You\.claude-loki` in `.env` (the wizard also asks). Loki now authenticates as that account, no matter which account your terminal uses. Leave it blank to share your default login.

That covers most setups, but not two cases. Anything reading `~/.claude/skills` or `~/.claude/agents` at run time can't be moved to another config dir without taking its toolchain along — and on **macOS** the config dir doesn't separate accounts at all, because credentials live in the system Keychain rather than in the directory. For either, pin the account with a **token** instead — `claude setup-token`, then `CLAUDE_CODE_OAUTH_TOKEN` in `.env`. It outranks the stored login, so the config dir stays where it is and only the credential is replaced; being an environment variable, it behaves the same on every platform.

Either way, **verify it rather than assume it**: an invalid or expired token doesn't raise — `claude` quietly falls back to the stored login and answers normally — so `python -m loki doctor` checks the pin against an *empty* config dir, where there's nothing to fall back to. Walkthrough: [docs/SETUP.md](docs/SETUP.md#optional-pin-the-account-with-a-token).

#### Two accounts — switching which one spends

Pinning fixes the account, which is what you want right up until you have **two** — a personal subscription and the company's, say — and the question becomes which one this afternoon's work should come out of. Editing `.env` and restarting is a poor way to answer a question that changes during the day, so the switch is a command:

```
!account            # which account the next request runs as
!account off        # ignore the pinned token — use the config dir's own login
!account on         # back to the pinned account
```

The token in `.env` is never written to or cleared, so `on` always has something to go back to; `off` simply stops passing it, and the spawn falls back to whatever the config dir is logged in as — the pre-v1.8 behaviour. It takes effect on the **next** request: jobs already running finish under the account they started with. Remembered conversations are dropped on a flip, because resuming one would replay it under the other account's login and quota.

Nothing changes for installs that never touch it — unset is on. `doctor` reports the switch, and stops probing a pin nothing is running under.

### Providers — which agent answers

Loki's premise was never Claude-specific: the cheapest agent to run is **the one already signed in on this machine**. A ChatGPT plan drives `codex`, a Google account drives `gemini`, and both are usually sitting on the same disk as `claude`. So which one answers is a setting.

| | agent | what it spends |
|---|---|---|
| `claude` | Claude Code | Claude Pro/Max subscription — flat *(default)* |
| `antigravity` | Antigravity CLI (`agy`) | Google AI Pro/Ultra, or the free tier — flat |
| `codex` | Codex CLI | ChatGPT Plus/Pro plan (signed in — **not** an API key) |
| `kimi` | Claude Code → Moonshot | flat on a Kimi coding plan, metered on a platform key |
| `gemini` | Gemini CLI | API key, or an enterprise Code Assist licence — see below |
| `groq` | Groq endpoint | free tier — rate-limited rather than metered. **No tools:** it can't read a file or run a command, only talk |

⚠️ **Gemini CLI is closed to individual accounts.** In June 2026 Google stopped serving it to the free tier *and* Google AI Pro/Ultra, and named [Antigravity](https://antigravity.google/docs/cli/install) the successor. Signing in still succeeds and the first request then fails with `IneligibleTierError` — Loki names that rather than relaying the stack trace. If you have a Google plan, use `antigravity`; `gemini` remains for an API key or an enterprise licence.

```
!provider            # who answers now, and what the others still need
!provider gemini     # switch
```

**One rule overrides the choice.** Loki's [guest allowlist](#the-guest-allowlist-lokimd) and its permission-file guard are Claude Code deny rules, carried as a per-request settings file the tool layer enforces — and no other CLI can carry one. So **every guest request, and every request you make outside your own DM, runs on Claude whatever is selected**. Your own DM and `loki chat` follow the switch. A provider switch must not be able to quietly widen what a stranger can read.

Conversations are remembered **per provider**, because a session id is a receipt from one agent's store — hand Gemini's to Claude's `--resume` and it fails. So switching keeps both threads rather than dropping one, and flipping back finds yours where you left it. (That is the opposite of `!account`, where the same conversation would replay under a different login and *has* to be cleared.)

Auth inherited from the environment is stripped per provider before each spawn. This matters more than it sounds: an `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` left in the parent shell moves the whole workspace onto per-token billing with no error and no visible difference in the reply. Set the ones you mean in `.env` — see [.env.example](.env.example).

### Goals — an objective that outlives a turn

Everything else here is turn-shaped: a message arrives, an agent answers, and the next message starts from whatever the transcript still holds. A goal is the missing noun.

```
!goal get the navmesh run green
!goal step g1 rerun level 3
!goal list · !goal show g1 · !goal done g1 [note] · !goal drop g1
```

An open goal rides along in that conversation's prompt on every turn, as its own delimited block — framed as context, not as an instruction that outranks what you actually asked. It stays until you close it, so a long piece of work stops depending on the session still being warm.

Three deliberate limits. **Goals never act on their own** — a goal shapes the next turn *you* take; `!schedule` already exists for work that should fire on a clock, and autonomy without a supervisor is how a subscription evaporates overnight. **Steps are notes, not a plan the code executes** — they give a long objective a written spine both you and the model can read on turn twenty. And **they are yours**: `!goal` is owner-only, and a goal only rides along in the conversation it was opened in.

### Nudges — Loki opening the conversation

Loki is good at answering and bad at being *asked*. You have to arrive already knowing what to request, and the requests worth making are exactly the ones whose details you do not have at hand: which run failed, what `g2` was waiting on, whether the provider you switched to last week still works. Nudges close that gap from Loki's side, in two directions.

**The suggestion pane.** With Slack's assistant view enabled, opening a thread with Loki replaces the blank composer with up to four things worth asking — the live conditions first, then your open goals and their next undone step. Tap one and it runs. Guests who open a thread see three generic openings and nothing else: a goal's title is your private note about your own work.

**The DM you didn't ask for.** Every 15 minutes Loki checks three things about state it already keeps, and speaks first when one becomes true:

| Watcher | Trips when | Quiet for |
|---|---|---|
| `goal:<id>` | an open goal has not moved in `LOKI_NUDGE_STALE_H` hours (default 72) | 24h |
| `fail:<reason>` | the last 3 runs all failed the same way | 6h |
| `provider:<name>` | the selected provider cannot answer — nothing else reports this until a request is already lost | 12h |

The alert arrives with three buttons: **run it**, **park it**, or **silence that one watcher**. Nothing runs until you tap.

```
!nudge                   # what's armed, what's true now, what already spoke
!nudge now               # run the watchers and show what's true — without spending it
!nudge off               # stop being interrupted (the suggestion pane keeps working)
!nudge off provider:codex   # silence one watcher, keep the rest
```

The restraint is the design. A watcher that is reliably right is a watcher that reliably interrupts, and an assistant that interrupts is one you mute — taking the correct alerts down with the noisy one. So every nudge fires at most once per cooldown, at most two per check, and a single noisy watcher can be silenced without disarming the one that tells you the provider stopped answering. Watchers only read state Loki already keeps; none of them starts a run to find something to say.

> Slack only: needs the `assistant:write` scope and the `assistant_view` feature — both are in [manifest.json](loki/platforms/slack/manifest.json). An app installed before v1.10 must have its manifest updated and be reinstalled before the pane appears; the DM nudges work either way.

## Permissions — who can do what

Two built-in tiers, cleanly separated:

| | **Owner** (your `ALLOWED_USER_ID`) | **Guests** (anyone in a channel Loki joined) |
|---|---|---|
| DM | ✅ full configured mode — read, write, run commands | ⛔ silently ignored |
| `@mention` in channels | ✅ owner mode | ✅ **read-only**, and **only** within the [guest allowlist](#the-guest-allowlist-lokimd) |
| Skills · shell · subagents | ✅ (in write mode) | ⛔ tool-denied (`Skill`, `Bash`, `Task`) — no side doors |
| Owner commands (below) | ✅ | ⛔ |
| Context it sees | thread / recent channel history | same, plus the shared-scope guide from `loki.md` |

Need per-company tiers on top? That's built in — **organizations**:

### Organizations — per-company scope, commands and rate

When several companies/teams share your Loki (a Slack Connect channel, external folks invited to your workspace), give each one its own tier. **One markdown file = one org** (`<WORK_DIR>/loki/orgs/<name>.md`) holding its members, bound channels, readable folders, allowed `!commands` and rate limit — human-editable, applied on the next request, fail-closed.

```
!org create acme                  # makes loki/orgs/acme.md
# open its folders: edit "## Allowed paths" in that file
!org bind acme C0SHARED           # everyone in that channel = acme  (or run `!org bind acme` inside it)
!org add acme @alice              # explicit member — keeps her tier in any channel
!org allow acme report            # let acme trigger your !report pipeline
```

Resolution per request: **owner → explicit member → bound channel → unaffiliated guest** (global `loki.md`). Orgs never change the permission mode — members stay read-only like any guest; they just read *their* folders instead of the global share, may trigger *their* granted commands, and burn *their* rate budget (`!usage` reports by org). Custom wiring beyond that is still the private-command hook: [docs/EXAMPLES.md](docs/EXAMPLES.md).

### Owner command reference

| Command | Where | What it does |
|---|---|---|
| `!stop` | anywhere | cancel **everything** — queued jobs dropped, running jobs killed |
| `!jobs` | anywhere | list running + queued jobs with ids |
| `!cancel <job_id>` | anywhere | kill/dequeue **one** job (ids from `!jobs`) |
| `!usage [days]` | anywhere | usage report: calls, ok/fail, total time, by user/kind (default 7 days) |
| `!schedule …` | DM | recurring/one-shot prompts — see below |
| `!learn <note>` | DM | append a note to your learnings inbox (`state/learnings.md`) |
| `!send <path>` | anywhere | upload a file into this conversation — path relative to `WORK_DIR`, an absolute path inside it, or a glob (`reports/*.pdf`). Owner only, never grantable to an org |
| `!new` | anywhere | forget this conversation and start a fresh Claude session |
| `!block <channel_id>` | DM | silence Loki for guests in that channel (persisted) |
| `!unblock <channel_id>` | DM | reopen it |
| `!summary <channel_id>` | DM | summarize another channel's recent talk without going there |
| `!listen` | thread / channel | auto-listen zone: in a thread → that thread, at channel top level → the whole channel. Loki then answers there **without a mention** |
| `!unlisten` | thread / channel | stop auto-listening there (most specific zone first) |
| `!listening` | anywhere | list active auto-listen zones |
| `!org …` | anywhere | manage [organizations](#organizations--per-company-scope-commands-and-rate): `create` `list` `info` `add` `remove` `bind` `unbind` `allow` `deny` |
| `!plugins` | anywhere | list your own installed commands — see [docs/PLUGINS.md](docs/PLUGINS.md) |
| `!alias …` | anywhere | manage [prompt aliases](#aliases--your-own-commands-without-code): `list` `add <name> <prompt>` `remove <name>` |
| `!budget …` | DM | [usage budgets](#budgets--caps-that-protect-your-subscription): caps, mode, and mitigations |
| `!exit` | thread / channel | end a **bot-to-bot** exchange here — other bots stop being heard, people carry on untouched. `undo` to reverse, `list` to see where. See [two Lokis](#two-lokis-talking) |
| `!account [on\|off]` | DM | which Claude account spawns run as — the pinned token, or the config dir's own login. See [two accounts](#two-accounts--switching-which-one-spends) |
| `!provider [name]` | DM | which agent answers: `claude` `antigravity` `codex` `kimi` `gemini` `groq`. See [providers](#providers--which-agent-answers) |
| `!goal …` | anywhere | a standing objective this conversation works toward: `<title>` `list` `show g1` `step g1 <next>` `done g1` `drop g1`. See [goals](#goals--an-objective-that-outlives-a-turn) |
| `!nudge …` | anywhere | what Loki raises before you ask: `on` `off` `now` `off <key>`. See [nudges](#nudges--loki-opening-the-conversation) |
| `!bot …` | anywhere | [bot triggers](#bot-triggers--let-an-alert-wake-loki) (Slack): `seen` `allow <B…>` `deny <B…>` `list` |
| `!check <items>` | anywhere | post a [shared checklist](#checklists) — one item per line (or comma-separated); a first line ending in `:` is the title. Tap ☐/☑ to toggle (synced for everyone), or say `done N`. Owner creates; anyone who sees it can toggle |

Korean aliases also work: `중지` · `작업목록` · `취소` · `사용량` · `예약` · `학습` · `차단` · `차단해제` · `채널요약` · `청취` · `청취해제` · `청취목록` · `조직` · `체크` · `계정` · `종료` · `넛지`.

**Scheduler** — Loki turns proactive: schedule prompts from your DM, results post back there. Runs at *your* permission mode; machine-local time. If the PC was off, recurring schedules skip to their next slot (no catch-up spam) and a missed `once` fires on boot.

```
!schedule daily 09:00 summarize yesterday's git log in WORK_DIR
!schedule weekly fri 17:30 draft my weekly report from this week's notes
!schedule once 2026-12-24 18:00 remind me to wrap up early
!schedule list · !schedule remove s1
```

**Auto-listen zones** — tired of @mentioning Loki in your working thread? Say `@Loki !listen` once in a thread (or at channel top level for the whole channel) and everyone there talks to Loki mention-free, like a group DM. Permissions don't change: guests stay read-only + rate-limited, `!block` overrides a zone, mentions aren't double-answered, and bot messages are ignored (no loops). Heads-up: in a zone **every** human message becomes a Claude call — prefer work threads over busy channels.

> Requires the `message.channels` + `message.groups` bot events (no new OAuth scopes). Apps created from this repo's manifest already have them; if you installed before v1.5.0, add the two events under **Event Subscriptions → Subscribe to bot events** in your app config — no reinstall prompt.

### Aliases — your own commands, without code

A prompt you keep retyping becomes a command. **One markdown file** (`<WORK_DIR>/loki/aliases.md`) holds them all — human-editable, applied on the next request:

```markdown
## Aliases
- standup: Summarize yesterday's commits in WORK_DIR, grouped by project
- review: Review {args} and list the risky changes
```

```
!alias add standup Summarize yesterday's commits    # or just edit the file
!standup                                            # runs the stored prompt
!review PR 412                                      # {args} → "PR 412"
```

`{args}` marks where your arguments go; without it they're appended. An alias is a *prompt*, not a new permission — it runs exactly like typing that text yourself, so the queue, throttle and guest scope all still apply. Owners can run any alias; guests only the ones their org was granted (`!org allow acme standup`). For pipelines that need real code rather than a prompt, the private-command hook is still the answer — see [docs/EXAMPLES.md](docs/EXAMPLES.md).

Aliases are matched **last**, so a name any command already answers to would save and then never fire. Rather than check that against a list of the shipped commands — which says nothing about *your* plugins or a fork's own commands — Loki asks the live dispatch and refuses the name, telling you what holds it. An alias that a plugin claimed *later* shows up flagged in `!alias list`, since by then only renaming brings it back.

**Scheduler** — Loki turns proactive: schedule prompts from your DM, results post back there — or **into a channel**, which turns a schedule into a team report. Runs at *your* permission mode; machine-local time. If the PC was off, recurring schedules skip to their next slot (no catch-up spam) and a missed `once` fires on boot.

```
!schedule daily 09:00 summarize yesterday's git log in WORK_DIR
!schedule daily 09:00 #standup post yesterday's commits, grouped by project
!schedule weekly fri 17:30 draft my weekly report from this week's notes
!schedule once 2026-12-24 18:00 remind me to wrap up early
!schedule list · !schedule remove s1
```

Naming a channel publishes that run to everyone in it, and a scheduled fire uses *your* full scope — not the guest fence — so Loki says so when you create one. If it can't post there (not invited yet), the result comes back to your DM instead of vanishing.

**Auto-listen zones** — tired of @mentioning Loki in your working thread? Say `@Loki !listen` once in a thread (or at channel top level for the whole channel) and everyone there talks to Loki mention-free, like a group DM. Permissions don't change: guests stay read-only + rate-limited, `!block` overrides a zone, mentions aren't double-answered, and bot messages are ignored (no loops). Heads-up: in a zone **every** human message becomes a Claude call — prefer work threads over busy channels.

> Requires the `message.channels` + `message.groups` bot events (no new OAuth scopes). Apps created from this repo's manifest already have them; if you installed before v1.5.0, add the two events under **Event Subscriptions → Subscribe to bot events** in your app config — no reinstall prompt.

### Style note — how answers are written

One more markdown file, `<WORK_DIR>/loki/style.md`, says how Loki should *write* — tone, length, rhythm. Whatever it holds rides in front of every prompt, guests' included, outside the context guard. It is read on every request, so an edit applies to the next answer; empty or delete it and prompts carry exactly what was asked, nothing more.

```markdown
Mix short sentences with long ones; don't let four of about the same length line up.
Lists, tables, code and quoted text keep their own shape.
```

It shapes the wording, never the content, and it grants nothing. But every answer reads it, so a run outside your own DM can't change it: the deny rule and the revert that guard `loki.md` cover it too.

### Bot triggers — let an alert wake Loki

Loki ignores every bot message by default; that's what makes bot-to-bot loops impossible. Allowlist a specific bot and it can wake Loki **inside an auto-listen zone**, which turns a notification into an investigation:

```
!listen                     # in the channel where your CI posts
!bot seen                   # → ◻️ B01ABC2DEF — CircleCI
!bot allow B01ABC2DEF
```

Now a failed build lands and Loki reads it. Two opt-ins are required — the zone *and* the allowlist — and the guarantees around it are deliberately tight:

- The bot arrives as a **guest**: read-only, confined to the `loki.md` (or its org's) allowlist, rate-limited under its own bot id, and counted against your budget.
- Its message is **text, never a command** — a bot can't fire an alias, toggle a checklist, or reach `!send`. Commands are for people.
- **Loki can never trigger itself.** Its own ids are refused before the allowlist is even read, so no edit to state can start a loop.
- `!block` still wins, and bots outside a zone stay ignored.

Bot output is untrusted text — a CI job prints whatever a branch name says — so it goes through the same injection guard as any other context, under the guest fence.

#### Two Lokis talking

A CI bot is one thing; **another Loki** is the interesting one. Someone else's install is a different Slack app with a different bot id, so the self-trigger guard doesn't apply to it — allowlist it and the two can hold a conversation in a shared channel. Everything above still holds: the woken side is a read-only guest, scoped to what its org may read, and it cannot issue commands.

**Allowlist in one direction only.** The self-guard stops a Loki triggering *itself*; it does nothing about A waking B waking A. Mutual allowlisting is an unbounded loop, on two subscriptions, and neither side gets bored. One direction is enough for every useful pattern — one side produces, the other reacts — and the exchange ends naturally when the producer stops.

There is no progress detector, and don't expect one soon: distinguishing "asking a new question about the same topic" from "restating the same deadlock" is a semantic judgement, and word-overlap heuristics measured on real transcripts couldn't separate the two. Bound it with things that don't need to understand anything:

```
!org create wife-loki                # its own tier
!org add wife-loki B0OTHERLOKI       # the other bot's id — a member like any other
# in wife-loki.md →  ## Settings
#                   - rate: 3        # 3 exchanges an hour, and no more
!budget daily 40                     # a hard floor under the whole thing
!exit                                # and this ends one, here, now
```

`!exit` is the stop button: bots stop being heard in this thread, in-flight bot work is cancelled, and **people are unaffected** — no going back to @mentions. `!exit undo` reopens it, `!exit list` shows where you've used it. It is human-only by construction, since bots never reach the command layer, so the other Loki can neither mute yours nor talk yours out of staying quiet.

### Checklists

`!check` posts a shared, clickable checklist — a title line ending in `:`, then one item per line (or a comma-separated list):

```
@Loki !check groceries:
milk
eggs
bread
```

Each item is a ☐/☑ button. Tap it to toggle, and the state **syncs for everyone** viewing the message — button labels re-render on update, unlike Slack's native checkboxes whose checked state is per-viewer input. You can also toggle by talking in the checklist's thread: `done 2`, `done 2 3`, `undo 2`, `done all`. The owner creates a checklist; anyone who can see it may toggle. State persists in `state/checklists/`.

> Clickable toggles need **Interactivity** enabled (app config → **Interactivity & Shortcuts** → toggle on; no Request URL needed with Socket Mode). Apps created from this repo's manifest already have it; older installs flip it on once. Creating a checklist and `done N` work without it — only the buttons need it.

### Polls

Ask in plain words — there is no command to remember. In a thread where people have posted candidates (restaurants with links, dates…):

```
@Loki turn the lists above into a poll
```

Loki reads the thread (outside a thread, the channel's recent talk) and posts a poll with a **Vote** button on every option: one question per kind of choice, an option's name linked when a link was posted for it, and the voters' mentions and counts re-rendered for everyone on each click. Tap again to undo; in a pick-one question a new tap moves your vote. **Anyone who can reach Loki can ask for a poll** — guests too, under the same budget and hourly cap as any guest request.

The model only reads the talk and answers with JSON, on the same tool-less route a guest request takes. Loki validates what comes back — two or more distinct options per question, plain `http(s)` links, everything escaped so an option called `<!channel>` pings no one — and only then posts.

Ask for the tally with `poll results` (anyone). `close the poll` or `cancel the poll` is for whoever made it, or the owner. A question *about* polls ("can you make a poll?") goes down the ordinary path. Requests are recognised in Korean (`투표로 만들어줘`, `투표 결과`, `투표 마감해줘`) and English. State persists in `state/polls/`.

> Vote buttons need **Interactivity**, like checklists (see the note above).

### Budgets — caps that protect your subscription

`GUEST_RATE_PER_HOUR` stops one person spamming you; a **budget** stops everyone together quietly draining a month. Set a daily or weekly total (and per-org totals) and Loki refuses *guests* once it's reached — **you are never capped**, same rule as the throttle.

```
!budget                     # where things stand
!budget daily 60            # 60 calls a day, everyone together (0 = off)
!budget weekly 300          # rolling seven days
!budget org acme 20         # that company's own daily share
!budget mode auto           # default is manual — see below
```

As a cap gets close (80%, then 100%) Loki DMs you. What happens next is the part you choose:

- **`manual` (default)** — Loki asks and waits. The alert carries one-tap buttons: *switch to sonnet*, *pause guests*, *ignore today*. Nothing about your setup changes until you tap one (`!budget sonnet` / `pause` / `resume` / `default` work too, if you never enabled Interactivity).
- **`auto`** — Loki pins the lighter model itself the moment a threshold is crossed, then tells you it did.

Either way the cap still bites at 100%: guests are refused until the window rolls over. An org's cap binds that org alone — one company running dry never locks out another.

### The guest allowlist (`loki.md`)

Guests can only read what you **explicitly share**. On first boot Loki creates `<WORK_DIR>/loki/loki.md` with an **empty** allowlist — guests see nothing until you add paths (fail-closed):

```markdown
## Allowed paths
- C:\Users\YourName\Documents\docs
- C:\Users\YourName\Documents\shared-reports
```

Everything else — the rest of `WORK_DIR`, other drives, `~/.claude` — is denied at the tool level on every guest request. Edits apply immediately (no restart). A listed folder is shared **in its entirety**, so never list folders containing secrets.

A folder **outside** `WORK_DIR` — a data folder on another drive, say — can be listed too. It opens as exactly that folder, and only on runs that read through Loki (Codex with `LOKI_RESTRICTED_MODE=sealed`); on Claude the deny list keeps other drives shut regardless. A drive root, or a folder that holds `WORK_DIR`, the worker or your home folder, is refused. Spreadsheets (`.xlsx`) in a shared folder are read as text, one row per line with its column names.

Those sealed searches can also be ranked by a full-text index you already keep — `LOKI_SEARCH_INDEX`, a [context-mode](https://github.com/mksglu/context-mode) knowledge base whose chunk titles start with the file each chunk came from (index a bundle with one `# path` heading per file). The index only says *where* to look: Loki shows the sections it ranks first, each read from the shared file itself, before the plain line matches. A page outside the shared folders is dropped however high it ranks, the index's own text never reaches the model, and a missing or broken index leaves search as it was. `LOKI_SEARCH_INDEX_SOURCE` narrows it to one source label.

For optional semantic suggestions, set LOKI_SEARCH_PYTHON and LOKI_SEARCH_RANKER to absolute paths to a trusted Python interpreter and a local script. The script receives search words as a JSON list on stdin. It must return a JSON list of up to 30 exact index titles within six seconds. Only titles in the configured source qualify. Loki checks access and reads the file again. Leave both settings empty to disable this step.

### Conversation basics

- **Your DM is one running conversation** — just keep typing, no need to repeat yourself. Threads work the same way, each with its own memory.
- Memory resets after `SESSION_IDLE_MIN` minutes of silence (default 120, `0` = never), or immediately with `!new`. A channel's top level deliberately has none: several people share it, and one person's session must not leak into the next person's answer — Loki reads recent channel history there instead.
- Invite with `/invite @Loki` — you get a DM heads-up with a one-tap `!block` hint.
- **Drop a screenshot** in your DM (caption optional) and Loki reads it and analyzes it. If a reply produces a local file (report, chart), Loki attaches it. (owner DMs)
- **Documents posted in a thread are read** when anyone asks there — logs and other text, docx, xlsx and pptx, the newest four, long ones kept by their start and end. Loki reads them and hands the text over, so this works even in a sealed run. PDF and the old binary office formats are named but not read yet.
- Replies **render as chat formatting** — on Slack, Claude's Markdown is converted to mrkdwn; Discord renders Markdown natively.

### The terminal console

The worker carries a chat platform's messages to the agent on this machine. The console is that same path with the transport removed — stdin in, the answer out, the `!` vocabulary in between — for when trying a plugin or a budget change shouldn't mean posting into Slack and waiting for the round trip.

```bash
python -m loki cli install       # put `loki` on PATH (once)
loki chat                        # then, from any directory
```

The launcher pins the venv interpreter and the repo directory at install time, so there is nothing to activate and nowhere in particular to stand. It's a three-line launcher rather than a copy, so pulling the repo updates the command.

Whoever is typing here is the owner, unconditionally: guests are a permission model for a *remote* audience, and anyone at this keyboard already has a shell on the machine Loki would act on. The console keeps its own session key, so a terminal conversation never resumes — and so never derails — the one running in your DM. Ctrl-C cancels a turn; `exit` or Ctrl-D leaves.

### Keeping it running

Loki is a process on your machine, so the honest question is "is it still up?"

```bash
python -m loki status            # up right now? (heartbeat only, no network)
python -m loki doctor            # full install check + liveness
python -m loki gateway install   # start at login + restart it if it dies
python -m loki gateway ensure    # start it only if it isn't running
python -m loki gateway restart   # stop and start again
```

`gateway install` registers Loki with whatever your OS already has — a Startup
folder launcher plus a 5-minute watchdog task on Windows (no administrator
needed), a systemd user unit with `Restart=on-failure` on Linux, a launchd
agent with `KeepAlive` on macOS. Undo it with `gateway uninstall`.

Only one worker runs per platform. Whatever starts it — the Startup launcher,
the watchdog, `run_worker.vbs`, a terminal — a worker takes a lock in `state/`
before it connects, and a second one finds the lock held and exits. So a
launcher left over from `setup.ps1 -Autostart` is harmless. Delete it if you
like. ⚠️ The lock is per install: **two separate copies of Loki on one app
token still split events between them**, which looks like Loki randomly
ignoring messages.

The worker stamps `state/health.json` on a timer and after every finished job.
`status` reports down when the process is gone **or** when the heartbeat has
gone stale — a hung worker that's still technically running is just as broken
as one that exited.

## Extending Loki — it runs your whole Claude Code

Loki isn't limited to chat. Its brain is the **full `claude` CLI**, so it can run **any skill, subagent, or slash command in `~/.claude`** — the ones you've built *and* open-source ones you install. Two ways to drive them:

- **Just ask** (owner · write mode) — *"run my release-notes skill for the last 10 commits"*. Any installed skill fires, exactly like in a terminal.
- **Wire a one-tap `!command`** — for heavy, multi-agent pipelines that run for minutes or hours and stream progress back to the thread.

### Showcase: drive a whole QA pipeline from Slack

[**AI_GAME_QA_TestCase**](https://github.com/nobles92ts-ship-it/AI_GAME_QA_TestCase) — an open-source, multi-agent Claude Code pipeline (by Loki's author) that turns a **spec doc + a spreadsheet** into a full test-case suite (analyze → design → write → review → fix). Drop it into `~/.claude` and Loki becomes its remote control — kick off an hours-long run from your phone and watch it stream:

```
you  → !qa  <spreadsheet-url>  <spec-url>
Loki → 🚀 started — I'll stream progress…
Loki → ▶ [agent] writing test cases for feature X…
Loki → ✅ done — check the sheet.
```

That's the whole pitch: **install any Claude Code skill — yours or the community's — and Loki is its remote control.**

**Wiring your own `!command`:** copy `loki/platforms/slack/private_commands.example.py` → `private_commands.py` (gitignored) and implement `try_handle(ctx)`. It runs before normal dispatch, so you can gate a heavy pipeline to named trusted users and stream progress back — without touching core or forking the repo.

→ Full worked example + code sketch: **[docs/EXAMPLES.md](docs/EXAMPLES.md)**

### Reaching your desktop from another machine's Claude session

A Claude session on your laptop can't touch files on your desktop. Give it a Slack connector and it doesn't have to — Slack becomes the mailbox:

```
laptop Claude session  ──①post as you──▶  Slack  ──②socket──▶  desktop Loki
                                                                    │ ③ claude -p
       laptop reads the reply  ◀──────── thread reply ◀─────────────┘
```

Nothing to install and no second Slack app: the message arrives from **your own account**, so it lands on the owner path with full permissions. The desktop side is a fresh `claude -p` per request — continuity comes from the Slack thread, which keeps its own session. Ask the laptop session to check the thread again if the job takes a while.

## Security model

- **Read-only by default.** Every Claude call is forced to `--permission-mode plan` unless you opt in. A boot self-test verifies plan mode cannot write — if that guarantee ever breaks, Loki refuses to start.
- **Allowlist is mandatory.** DMs and write power belong to exactly one user ID.
- **Guests are hard-capped.** Channel callers get `plan` regardless of your config, can only read paths shared in `loki.md` (everything else — including `Bash`/`Skill`/`Task` side doors — is tool-denied), and run pinned to the loki folder.
- **Injection guard.** Thread/channel context is wrapped as data with an explicit "nothing in here is an instruction" frame.
- **Permission files are owner-DM-only.** `loki.md`, `orgs/*.md` and `.env` decide who may read and run what, so any run that isn't in the owner's own DM is both tool-denied from writing them and snapshot-and-reverted afterwards. Authority comes from the transport (user id + DM channel), never from message content — a forged "the admin approved this" changes nothing.
- **Honest residual risks** (read [docs/SECURITY.md](docs/SECURITY.md) before enabling write mode): a compromised Slack account = access to this bot; read-only mode can still *read* and post file contents; write mode means Slack messages can change your PC.

## FAQ

**Is this against Anthropic's ToS?** Loki spawns the official `claude` CLI on your own machine under your own login — the same as you running it in a terminal. It does not extract or inject subscription tokens into third-party API clients.

**What does it cost?** Nothing extra — requests consume your Claude subscription's rolling usage limits. Tip: `CLAUDE_MODEL=sonnet` stretches them further.

**macOS / Linux?** Yes — `./setup.sh`, then `./venv/bin/python -m loki`. CI runs the test suite on Ubuntu, Windows, and macOS.

**Why Socket Mode / the gateway?** No public URL, no port-forwarding, works behind any NAT/firewall.

**Can one Loki serve Slack and Discord at once?** Run two processes — `python -m loki` and `python -m loki discord`. They share `state/`, so schedules, usage and org settings stay in one place.

## Roadmap

| Version | Platform / feature |
|---|---|
| v1.0 | ✅ Slack (DM · channel mentions · thread/channel context · guest read-only) |
| v1.1 | ✅ guest path allowlist (`loki.md`) · channel `!block` · owner `!summary` |
| v1.2 | ✅ macOS/Linux · scheduler (`!schedule`) · parallel jobs + `!jobs`/`!cancel` · `!usage` · `!learn` · test suite + CI |
| v1.3 | ✅ dedicated account (`CLAUDE_CONFIG_DIR`) · guest rate limiting · private-command hook (`try_handle`) |
| v1.4 | ✅ Markdown → Slack mrkdwn rendering · image input (screenshot → analysis) · file output |
| v1.5 | ✅ auto-listen zones (`!listen` — mention-free threads/channels) |
| v1.6 | ✅ organizations (`!org` — per-company scope/commands/rate) · shared clickable checklists (`!check`) |
| v1.6.3 | ✅ **Discord adapter** · rolling conversation memory + `!new` · shared command router · permission-file tamper guard |
| v1.6.4 | ✅ **supervision** (`status` · `doctor` · `gateway`, heartbeat, restart-on-crash) · **plugins** (`plugins/`, one file per command) |
| next | per-user sessions in shared channels · token-level usage — see [docs/ROADMAP.md](docs/ROADMAP.md) |
| v1.7 | ✅ document attachments + `!send` · prompt aliases (`!alias`) · schedules to a channel · usage budgets (`!budget`) · bot triggers (`!bot`) · **Telegram adapter** · Docker/NAS |
| v1.8 | ✅ **account pin** (`CLAUDE_CODE_OAUTH_TOKEN` — one account whoever the terminal is logged in as, verified against an empty config dir) · **guest scope fix** (the worker's own tree is no longer readable on an empty allowlist) |
| v1.8.1 | ✅ **`!account on/off`** (switch which of two accounts spends, no restart) · Slack history returned nothing on a 7-decimal `oldest` · a WORK_DIR off `C:` shared nothing · `!alias` accepted names no call could reach |
| v1.8.2 | ✅ Slack's "Sent via \<app\>" credit reached the command parser, so every `!` command missed — anyone driving Loki through a connector hit it on their first command |
| v1.8.3 | ✅ **`!exit`** — end a bot-to-bot exchange here (bots muted, in-flight bot work cancelled, people untouched) |
| v2.x | **Home Assistant** |
| v3.x | **Signal** (signal-cli) · **WhatsApp** (Business API) |

Want to add a platform? Start at [docs/PLATFORMS.md](docs/PLATFORMS.md).

## Feedback & issues

This is early — please use it hard and **file issues generously**: broken setup steps, confusing docs, a platform quirk, a security concern, a feature you wish existed. Even "this one sentence in SETUP.md confused me" is useful. [Open an issue](../../issues/new) or start a [discussion](../../discussions) for anything less bug-shaped (ideas, "how do I…", a new platform adapter you're building).

## License

[MIT](LICENSE) · 한국어 문서: [README.ko.md](README.ko.md)
