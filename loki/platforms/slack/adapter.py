"""Slack adapter — Socket Mode (slack_bolt).

DMs (owner only) + channel @mentions (anyone, guests forced read-only).
Thread mentions get the thread as context; bare channel mentions get the
channel's recent history. All context is wrapped in the injection guard.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from ...core import (alias, autolisten, blocked, botallow, botmute, brain, budget,
                     commands, config, dedup, files, guard, health, jobs,
                     mrkdwn, orgs, providers, ratelimit, scheduler, scope,
                     selftest, sessions, usage)
from ...core.config import log, require, t
from ...core.prompt import build_prompt
from . import assistant, checklists, polls

# Optional private command extension — gitignored, workspace-specific heavy
# commands (see private_commands.example.py). Absent in a clean checkout.
try:
    from . import private_commands as _private
except Exception:
    _private = None

# ─────────────────────────── settings ───────────────────────────
BOT_TOKEN = require("SLACK_BOT_TOKEN")
APP_TOKEN = require("SLACK_APP_TOKEN")
ALLOWED_USER = require("ALLOWED_USER_ID")   # fail-closed: no allowlist, no boot

MAX_SLACK = 3800           # chars per Slack message before chunking
CHANNEL_CTX_DAYS = int(os.environ.get("LOKI_CHANNEL_CTX_DAYS", "7"))
CHANNEL_CTX_MSGS = int(os.environ.get("LOKI_CHANNEL_CTX_MSGS", "120"))

app = App(token=BOT_TOKEN)
checklists.register(app)            # clickable-checkbox handler (needs interactivity)
polls.register(app)                 # vote-button handler (needs interactivity)
assistant.register(app, ALLOWED_USER, lambda c, ts: _session_key(c, ts))
BOT_USER_ID: str | None = None      # resolved in run() via auth.test
BOT_ID: str | None = None           # our own B… id — never allowed to trigger us

_MENTION_RE = re.compile(r"<@[A-Z0-9]+>")
_SUMMARY_RE = re.compile(r"^!(?:summary|채널요약)\s+(\S+)$", re.IGNORECASE)
_SEND_RE = re.compile(r"^!(?:send|전송|파일)(?:\s+(.+))?$", re.IGNORECASE)
_BOT_RE = re.compile(r"^!(?:bot|봇)\b\s*(.*)$", re.IGNORECASE)
_MENTION_ID_RE = re.compile(r"<@([UW][A-Z0-9]+)>")
_USER_ID_RE = re.compile(r"[UW][A-Z0-9]{4,}")       # bare id typed by hand
_CHANNEL_ID_RE = re.compile(r"[CG][A-Z0-9]{4,}")
_names: dict[str, str] = {}         # user id -> display name cache


def _strip_mention(text: str) -> str:
    return _MENTION_RE.sub("", text or "").strip()


def message_text(event: dict) -> str:
    """What the author actually wrote, without Slack's own attribution line.

    When someone posts *through an app* — a Claude session driving Slack via a
    connector, say — Slack appends a "Sent via <app>" credit. It is invisible in
    the client, but it is concatenated into `text`, so what reaches us is::

        !usage *Sent via* <@U0SENTVIA1>

    That is not what the author typed, and every anchored command regex misses
    it: `!usage` falls through to the brain as ordinary chat, and `!alias` and
    the aliases take the credit line as their arguments. Anyone who reaches Loki
    from another machine through a connector hits this on their first command.

    Slack itself already separates the two — the credit is its own trailing
    `context` block, while the author's words stay in `rich_text`. Reading that
    structure beats matching the words: the credit is localized (`다음을 사용하여
    보냄`, `Sent via`, …), so any pattern built from them is one workspace
    language away from being wrong. And a person typing in Slack cannot produce
    a `context` block at all — the composer only emits `rich_text` — so a
    trailing one is Slack's, never theirs.
    """
    text = (event.get("text") or "")
    for block in reversed(event.get("blocks") or []):
        if block.get("type") != "context":
            break                       # past the trailing credits — stop
        for element in block.get("elements") or []:
            tail = (element.get("text") or "").strip()
            if tail and text.rstrip().endswith(tail):
                text = text.rstrip()[:-len(tail)]
    return text.strip()


def _session_key(channel: str, thread_ts: str | None) -> str | None:
    """Conversation key for --resume continuity (see core.sessions.key_for).
    `D…` = DM, straight from Slack's channel ids."""
    return sessions.key_for(channel, thread_ts,
                            is_dm=str(channel or "").startswith("D"))


_owner_dm_id: str | None = None


def _owner_dm() -> str | None:
    """The owner's DM channel id, resolved once and cached."""
    global _owner_dm_id
    if _owner_dm_id is None:
        try:
            _owner_dm_id = app.client.conversations_open(
                users=ALLOWED_USER)["channel"]["id"]
        except Exception:
            log.exception("conversations_open failed")
    return _owner_dm_id

def _user_name(uid: str | None) -> str | None:
    if not uid:
        return None
    if uid not in _names:
        try:
            u = app.client.users_info(user=uid).get("user", {})
            p = u.get("profile", {})
            _names[uid] = p.get("display_name") or p.get("real_name") or uid
        except Exception:
            _names[uid] = uid
    return _names[uid]


# ─────────────────────────── context gathering ───────────────────────────
def _blocks_text(blocks: list | None) -> str:
    """The text Block Kit shows: section and header text, fields, context lines.

    Apps put their content here — a poll's options and their "N표", a form's
    answers — and leave `text` as a one-line notification fallback (Open Poll+
    sends only `Poll : <question>`). Buttons, images and dividers are controls,
    not content. `rich_text` is skipped: whoever wrote it, `text` carries it.
    """
    out: list[str] = []
    for b in blocks or []:
        if b.get("type") in ("section", "header"):
            out.append(((b.get("text") or {}).get("text") or "").strip())
            out += [(f.get("text") or "").strip() for f in b.get("fields") or []]
        elif b.get("type") == "context":
            out.append(" ".join((e.get("text") or "").strip()
                                for e in b.get("elements") or []
                                if e.get("type") in ("mrkdwn", "plain_text")))
    return "\n".join(s for s in out if s.strip())


def _shown_text(m: dict) -> str:
    """A message as people see it, for context.

    A person's words are in `text` (see message_text). An app's are in its
    blocks, and a message forwarded or linked in — like a bot's own legacy
    attachment — rides in `attachments`. A person's link previews stay out, as
    before: they are the linked page, not the conversation.
    """
    parts = [message_text(m)]
    if m.get("bot_id"):
        shown = _blocks_text(m.get("blocks"))
        if parts[0] in shown:              # the fallback only repeats the blocks
            parts = []
        parts.append(shown)
    for att in (m.get("attachments") or [])[:botallow.MAX_ATTACHMENTS]:
        if not isinstance(att, dict):
            continue
        quoted = att.get("is_share") or att.get("is_msg_unfurl")
        if not (quoted or m.get("bot_id")):
            continue
        # A shared message carries the original's blocks; older shapes and
        # bots' own attachments have plain fields, `fallback` as a last resort.
        body = "\n".join(_blocks_text((mb.get("message") or {}).get("blocks"))
                         for mb in att.get("message_blocks") or []).strip()
        body = body or "\n".join(
            s for s in ((att.get(k) or "").strip()
                        for k in ("pretext", "title", "text")) if s)
        body = body or (att.get("fallback") or "").strip()
        if body and quoted:
            who = att.get("author_name") or att.get("author_subname")
            body = f"↪ {who}: {body}" if who else f"↪ {body}"
        parts.append(body)
    return "\n".join(p for p in parts if p)


def _thread_context(channel: str, thread_ts: str) -> str:
    """Fetch the Slack thread's messages as reference context (data, not commands)."""
    try:
        r = app.client.conversations_replies(channel=channel, ts=thread_ts, limit=50)
    except Exception:
        log.exception("thread fetch failed")
        return ""
    msgs = r.get("messages", []) or []
    if len(msgs) <= 1:
        return ""
    lines = []
    for m in msgs:
        who = _user_name(m.get("user")) or botallow.identity(m)[1] or "?"
        line = _strip_mention(_shown_text(m))
        attached = " ".join(f"📎 {f['name']}" for f in m.get("files") or []
                            if f.get("name"))
        line = "\n".join(p for p in (line, attached) if p)
        if line:
            lines.append(f"[{who}] {line}")
    text = "\n".join(lines)[:8000]   # cap so the prompt stays bounded
    docs = _documents(msgs)          # their own budget, after the talk
    return f"{text}\n\n{docs}" if docs else text


def slack_ts(epoch: float) -> str:
    """Epoch seconds → a timestamp Slack's API actually accepts.

    Slack's own ts format is 6 decimal places. Hand `conversations.history` an
    `oldest` with more than that — which `str(float)` produces most of the time
    (`str(1786089257.1934988)`) — and it answers `ok: true` with an **empty**
    message list instead of an error. Every caller reads that as "the channel
    had nothing to say", and nothing in the log says otherwise.
    """
    return f"{epoch:.6f}"


def _channel_context(channel: str) -> str:
    """Fetch the channel's recent messages (data, not commands). Chronological.

    Over the 10,000-char budget it is the oldest messages that go, whole: a
    mention is usually about what was just said.
    """
    oldest = slack_ts(time.time() - CHANNEL_CTX_DAYS * 86400)
    try:
        r = app.client.conversations_history(
            channel=channel, oldest=oldest, limit=CHANNEL_CTX_MSGS)
    except Exception:
        log.exception("channel history fetch failed")
        return ""
    msgs = r.get("messages", []) or []
    lines, size = [], 0
    for m in msgs:                                # API is newest-first
        # joins/topic changes etc. — but an app's own post is content
        if m.get("subtype") not in (None, "bot_message"):
            continue
        who = _user_name(m.get("user")) or botallow.identity(m)[1] or "?"
        line = _strip_mention(_shown_text(m))
        if line:
            ts = time.strftime("%m-%d %H:%M", time.localtime(float(m.get("ts", "0"))))
            line = f"[{ts} {who}] {line[:400]}"
            if size + len(line) > 10000:          # full — the rest are older
                break
            lines.append(line)
            size += len(line) + 1                 # + the "\n" that joins it
    return "\n".join(reversed(lines))             # → chronological


# ─────────────────────────── attachments ───────────────────────────
MAX_CTX_DOCS = 4        # documents read into one thread's context, newest first


def _fetch(url: str) -> bytes | None:
    """A Slack-hosted file's bytes, or None — failed, over the cap, or not
    Slack's. The bot token rides along, so it only ever goes to Slack: a file
    in a thread can be anyone's, and its URL is the one thing we would trust."""
    parts = urllib.parse.urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == "slack.com"
                                       or host.endswith(".slack.com")):
        log.warning("refused to fetch a file from %s", host or "?")
        return None
    try:
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {BOT_TOKEN}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(files.MAX_FILE_BYTES + 1)
    except Exception:
        log.exception("file download failed")
        return None
    if len(data) > files.MAX_FILE_BYTES:
        log.warning("file over the size cap, skipped")
        return None
    return data


def _doc_block(name: str, data: bytes | None) -> str:
    """One document as context: its text, clipped, or a line saying why not."""
    text = files.document_text(data, name) if data is not None else None
    body = (files.clip_text(text, files.DOC_TEXT_CHARS) if text is not None
            else f"({files.ext_of(name) or 'file'}: no text could be read)")
    return f"--- 📎 {name} ---\n{body}"


def _documents(msgs: list) -> str:
    """The documents attached in these messages, read for a run that cannot
    open them — the newest first, so a long thread keeps the one it is asked
    about. Images, archives and executables are never fetched."""
    found = [f for m in reversed(msgs) for f in reversed(m.get("files") or [])
             if files.classify_inbound(f.get("name") or "",
                                       f.get("mimetype") or "") == "doc"]
    blocks = []
    for f in found[:MAX_CTX_DOCS]:
        name = f.get("name") or "file"
        url = f.get("url_private_download") or f.get("url_private")
        readable = url and files.ext_of(name) not in files.NO_TEXT_READER
        blocks.append(_doc_block(name, _fetch(url) if readable else None))
    return "\n\n".join(reversed(blocks))          # → chronological


def _local_documents(paths: list[str]) -> str:
    """Documents a request brought itself (already in the inbox), as context."""
    blocks = []
    for p in paths:
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError:
            data = None
        blocks.append(_doc_block(os.path.basename(p), data))
    return "\n\n".join(blocks)


def _linked_documents(job: dict) -> str:
    """Documents behind links in the owner's own message, read by the private
    extension's ``link_documents(text)`` if it has one (a run that cannot open
    a link gets the text instead). Only the owner's words: a link someone else
    put in a thread must not pull a file out of the owner's accounts."""
    reader = getattr(_private, "link_documents", None)
    if job.get("kind") != "owner" or job.get("user") != ALLOWED_USER or reader is None:
        return ""
    try:
        return reader(job.get("text") or "") or ""
    except Exception:
        log.exception("private link reader failed")
        return ""


def _download_attachments(items: list) -> tuple[list[str], list[str]]:
    """Download inbound attachments (owner-only, already classified) into the
    state inbox. Returns (image paths, document paths) for Claude to read."""
    if not items:
        return [], []
    img_dir, doc_dir = files.inbox_dir("img"), files.inbox_dir("files")
    files.prune_old(img_dir)
    files.prune_old(doc_dir)
    imgs: list[str] = []
    docs: list[str] = []
    for i, f in enumerate(items):
        url = f.get("url")
        if not url:
            continue
        is_image = f.get("kind") == "image"
        dest = ((img_dir if is_image else doc_dir)
                / files.safe_filename(f.get("name") or "", i))
        data = _fetch(url)
        if data is None:
            continue
        try:
            dest.write_bytes(data)
            (imgs if is_image else docs).append(str(dest))
        except Exception:
            log.exception("attachment save failed")
    return imgs, docs


def _upload_reply_files(job: dict, raw_text: str) -> None:
    """Owner-only: upload local output files the reply references by absolute
    path (known output extensions, under WORK_DIR, size-capped, deduped)."""
    for rp in files.find_reply_files(raw_text):
        try:
            app.client.files_upload_v2(
                channel=job["channel"], thread_ts=job.get("thread"),
                file=str(rp), title=rp.name,
                initial_comment=t("file_uploaded", name=rp.name))
        except Exception:
            log.exception("file upload failed")


def _send_files(channel: str, thread: str, spec: str) -> str:
    """Owner `!send <path>` — upload WORK_DIR files into this thread.
    Returns a message to post, or '' when every file went out cleanly."""
    paths, err, detail = files.resolve_outbound(spec)
    if err:
        return t(err, p=detail, name=detail, work=config.WORK_DIR,
                 max=files.MAX_FILE_MB)
    failed = 0
    for rp in paths:
        try:
            app.client.files_upload_v2(
                channel=channel, thread_ts=thread, file=str(rp), title=rp.name,
                initial_comment=t("file_uploaded", name=rp.name))
        except Exception:
            log.exception("send upload failed")
            failed += 1
    return t("send_fail", n=failed) if failed else ""



def _budget_blocks(text: str, full: bool) -> list[dict]:
    """Alert message with one-tap mitigations (needs Interactivity)."""
    buttons = [{"type": "button", "action_id": "budget_sonnet",
                "text": {"type": "plain_text", "text": t("budget_btn_sonnet")},
                "value": "sonnet"}]
    if not full:            # pausing early only makes sense before the cap bites
        buttons.append({"type": "button", "action_id": "budget_pause",
                        "text": {"type": "plain_text",
                                 "text": t("budget_btn_pause")},
                        "value": "pause"})
    buttons.append({"type": "button", "action_id": "budget_ignore",
                    "text": {"type": "plain_text", "text": t("budget_btn_ignore")},
                    "value": "ignore"})
    return [{"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {"type": "actions", "elements": buttons}]


def _budget_alerts(alerts: list[dict]) -> None:
    """Deliver threshold alerts to the owner's DM."""
    dm = _owner_dm()
    if not dm:
        return
    for a in alerts:
        full = a["threshold"] >= 100
        text = t("budget_alert_full" if full else "budget_alert_warn",
                 label=a["label"], used=a["used"], limit=a["limit"],
                 pct=a["threshold"])
        if a["applied"]:                       # auto mode already acted
            text += "\n" + t(a["applied"])
        try:
            app.client.chat_postMessage(channel=dm, text=text,
                                        blocks=_budget_blocks(text, full))
        except Exception:
            log.exception("budget alert failed")

def _on_budget_action(ack, body, client, logger=None) -> None:
    """Owner tapped a mitigation button. Owner-only, even in a DM."""
    ack()
    try:
        if (body.get("user") or {}).get("id") != ALLOWED_USER:
            return
        action = (body.get("actions") or [{}])[0].get("value") or ""
        result = t(budget.apply(action))
        channel = (body.get("channel") or {}).get("id")
        ts = (body.get("message") or {}).get("ts")
        if channel and ts:                     # retire the buttons
            client.chat_update(channel=channel, ts=ts, text=result, blocks=[])
    except Exception:
        log.exception("budget action failed")

for _action_id in ("budget_sonnet", "budget_pause", "budget_ignore"):
    app.action(_action_id)(_on_budget_action)

def _on_budget_action(ack, body, client, logger=None) -> None:
    """Owner tapped a mitigation button. Owner-only, even in a DM."""
    ack()
    try:
        if (body.get("user") or {}).get("id") != ALLOWED_USER:
            return
        action = (body.get("actions") or [{}])[0].get("value") or ""
        result = t(budget.apply(action))
        channel = (body.get("channel") or {}).get("id")
        ts = (body.get("message") or {}).get("ts")
        if channel and ts:                     # retire the buttons
            client.chat_update(channel=channel, ts=ts, text=result, blocks=[])
    except Exception:
        log.exception("budget action failed")


for _action_id in ("budget_sonnet", "budget_pause", "budget_ignore"):
    app.action(_action_id)(_on_budget_action)


def _bot_cmd(arg: str) -> str:
    """Owner `!bot …` — which other apps may trigger Loki in a listen zone."""
    parts = (arg or "").strip().split()
    sub = parts[0].lower() if parts else ""
    if sub in ("list", "목록"):
        ids = botallow.allowed()
        return ("\n".join([t("bot_list_header", n=len(ids))]
                          + [f"• `{b}`" for b in ids]) if ids
                else t("bot_list_empty"))
    if sub in ("seen", "관측", "최근"):
        items = botallow.seen()
        if not items:
            return t("bot_seen_empty")
        return "\n".join([t("bot_seen_header")] + [
            t("bot_seen_line", id=s["id"], name=s["name"],
              mark="✅" if s["allowed"] else "◻️") for s in items])
    if sub in ("allow", "허용", "deny", "차단") and len(parts) > 1:
        bot_id = parts[1].strip("`").upper()
        if bot_id in {i for i in (BOT_USER_ID, BOT_ID) if i}:
            return t("bot_self")           # refuse before it ever reaches state
        if sub in ("allow", "허용"):
            return (t("bot_allowed", id=bot_id) if botallow.allow(bot_id)
                    else t("bot_nochange", id=bot_id))
        return (t("bot_denied", id=bot_id) if botallow.deny(bot_id)
                else t("bot_nochange", id=bot_id))
    return t("bot_help")


# ─────────────────────────── job handling ───────────────────────────
def _handle(job: dict) -> None:
    thread = job.get("thread")     # None for scheduled fires → top-level DM post
    # If the job runs long, reassure the user it isn't dead (cancelled if it finishes first).
    notice = threading.Timer(60.0, _safe_post, args=(job, t("processing_notice")))
    notice.daemon = True
    notice.start()
    # Permission files may only change in the owner's own DM. `D…` = DM, straight
    # from Slack — a transport fact no message content can forge. Everything else
    # runs under the guard's deny rules and gets snapshot/reverted (core.guard),
    # and so does that DM when LOKI_OWNER_MODE=restricted.
    owner_dm = (job["user"] == ALLOWED_USER
                and str(job.get("channel") or "").startswith("D"))
    unguarded = owner_dm and config.OWNER_MODE != "restricted"
    snap = None if unguarded else guard.snapshot()
    try:
        img_paths, doc_paths = _download_attachments(job.get("attachments") or [])
        if job.get("target_channel"):          # owner's !summary <channel_id>
            context, kind, scope_label = (_channel_context(job["target_channel"]),
                                          "kind_channel",
                                          t("scope_channel", d=CHANNEL_CTX_DAYS,
                                            n=CHANNEL_CTX_MSGS))
        elif job.get("in_thread"):
            context, kind, scope_label = (_thread_context(job["channel"], thread),
                                          "kind_thread", t("scope_thread"))
        elif job.get("is_mention"):
            context, kind, scope_label = (_channel_context(job["channel"]),
                                          "kind_channel",
                                          t("scope_channel", d=CHANNEL_CTX_DAYS,
                                            n=CHANNEL_CTX_MSGS))
        else:
            context, kind, scope_label = "", "kind_thread", ""
        if doc_paths and not job.get("in_thread"):
            # A thread's context reads its own documents; a request that opens
            # the conversation hands over the ones it brought.
            docs = _local_documents(doc_paths)
            context = f"{context}\n\n{docs}" if context else docs
        linked = _linked_documents(job)
        if linked:
            context = f"{context}\n\n{linked}" if context else linked
        prompt = build_prompt(context, job["text"], kind, scope_label,
                              session_key=job.get("session_key"))
        if doc_paths:
            prompt = t("file_note", n=len(doc_paths),
                       paths="\n".join(f"- {p}" for p in doc_paths)) + prompt
        if img_paths:
            prompt = t("image_note", n=len(img_paths),
                       paths="\n".join(f"- {p}" for p in img_paths)) + prompt
        skey = job.get("session_key")
        resume_id = sessions.get(skey)
        perm_mode = job["permission_mode"]

        # Guests: the loki.md allowlist — everything else is tool-level denied
        # via a per-request settings file, cwd pinned to the loki folder, and
        # the shared scope explained in-prompt. Owners are unaffected.
        #
        # An owner talking in a *channel* is protected too: _channel_context
        # feeds other people's messages into a bypassPermissions run, so that
        # path carries the same injection risk as a guest's.
        #
        # LOKI_OWNER_MODE=restricted puts the DM on that route as well. Sealed,
        # either reads only what Loki hands it — so both get the guests' shared
        # folders through Loki (a channel's guests can read them anyway), and
        # screenshots ride on the prompt.
        read_roots = None
        if job["user"] == ALLOWED_USER:
            guest_settings, run_cwd = None, None
            if not unguarded:
                guest_settings = guard.settings_file()
                read_roots = scope.read_roots(scope.guest_scope()[1])
        else:
            # org members get their org's manifest; unaffiliated → loki.md
            guest_settings, manifest = scope.write_scope_settings(job.get("org"))
            run_cwd = str(scope.loki_dir())
            read_roots = scope.read_roots(manifest)
            prompt = t("guest_scope_note", manifest=manifest[:2500]) + prompt

        t0 = time.time()
        res = brain.run_claude(prompt, resume_id, perm_mode,
                               settings_file=guest_settings, cwd=run_cwd,
                               job=job, read_roots=read_roots,
                               images=tuple(img_paths))
        if job.get("cancelled"):           # killed via !cancel/!stop — stay quiet
            return

        # stale --resume → drop the dead id (so the next turn doesn't retry it)
        # and try once more with a fresh session
        if res["error"] and resume_id and res["reason"] == "error":
            sessions.reset(skey)
            res = brain.run_claude(prompt, None, perm_mode,
                                   settings_file=guest_settings, cwd=run_cwd,
                                   job=job, read_roots=read_roots,
                                   images=tuple(img_paths))
            if job.get("cancelled"):
                return
            if not res["error"]:
                res["text"] = t("fresh_restart") + res["text"]

        sessions.remember(skey, res.get("session_id"))

        dur = time.time() - t0
        usage.record(job.get("kind", "?"), job.get("user", "?"),
                     res["reason"] == "ok", dur, res["reason"],
                     org=job.get("org"))
        _budget_alerts(budget.note_usage())
        log.info("job id=%s kind=%s user=%s ev=%s reason=%s dur=%ds chars=%d",
                 job.get("id"), job.get("kind"), job["user"], job["event_id"],
                 res["reason"], int(dur), len(res["text"]))

        if res["reason"] == "quota":
            _safe_post(job, t("quota"))
            time.sleep(30)
            return
        # Convert Claude's Markdown to Slack mrkdwn so it renders cleanly.
        body = job.get("reply_prefix", "") + mrkdwn.to_mrkdwn(res["text"])
        if not _safe_post(job, body) and job.get("fallback_channel"):
            _safe_post(dict(job, channel=job["fallback_channel"], thread=None),
                       t("sched_post_failed", cid=job["channel"]) + body)
        # Owner only: attach any local output files the reply references.
        if job.get("user") == ALLOWED_USER:
            _upload_reply_files(job, res["text"])
    finally:
        notice.cancel()
        if snap is not None:
            reverted = guard.restore(snap)
            if reverted:
                alert_owner(guard.alert_text(reverted))
                _safe_post(job, t("tamper_blocked"))


def alert_owner(text: str) -> None:
    """DM the owner out-of-band — used for security alerts that must not depend
    on the owner happening to watch the channel where they fired."""
    try:
        dm = app.client.conversations_open(users=ALLOWED_USER)["channel"]["id"]
        app.client.chat_postMessage(channel=dm, text=text)
    except Exception:
        log.exception("owner alert DM failed")


def _on_job_error(job: dict, e: Exception) -> None:
    _safe_post(job, t("job_error", e=e))


def _safe_post(job: dict, text: str) -> bool:
    """Post (chunked) to the job's conversation. False when Slack refused — a
    scheduled fire aimed at a channel Loki isn't in, most often."""
    kw = {"thread_ts": job["thread"]} if job.get("thread") else {}
    try:
        for chunk in _chunks(text):
            app.client.chat_postMessage(channel=job["channel"], text=chunk, **kw)
        return True
    except Exception:
        log.exception("post failed")
        return False


def _chunks(s: str):
    s = s or t("empty")
    while len(s) > MAX_SLACK:
        cut = s.rfind("\n", 0, MAX_SLACK)
        if cut < MAX_SLACK // 2:
            cut = MAX_SLACK
        yield s[:cut]
        s = s[cut:]
    if s:
        yield s


# ─────────────────────────── owner commands ───────────────────────────
# The `!` vocabulary itself lives in core.commands, shared with every other
# platform. Slack only supplies what Slack alone knows: how to resolve a name,
# and which ids the caller referenced (mention markup and id shapes differ).
def _cmd_ctx(text: str, event: dict, channel: str, is_owner: bool,
             user: str | None, org: str | None) -> dict:
    raw = event.get("text") or ""
    return {
        "channel": channel,
        "thread": event.get("thread_ts"),
        "session_key": _session_key(channel, event.get("thread_ts")),
        "is_dm": str(channel or "").startswith("D"),
        "is_owner": is_owner,
        "user": user,
        "org": org,            # plugins gate on it: `!org allow <org> <name>`
        "name_of": _user_name,
        # read from the RAW text: channel mentions are stripped before dispatch
        "user_ids": [i for i in _MENTION_ID_RE.findall(raw) if i != BOT_USER_ID],
        "is_user_id": lambda tk: bool(_USER_ID_RE.fullmatch(tk)),
        "is_channel_id": lambda tk: bool(_CHANNEL_ID_RE.fullmatch(tk)),
        "chan_ref": lambda cid: f"<#{cid}>",
    }


def _fire_schedule(s: dict) -> None:
    """Scheduler callback — runs at owner permission. Posts to the schedule's
    target channel when one was named, otherwise back where it was created; a
    failed channel post falls back there rather than losing the run."""
    target = s.get("post_to") or s["channel"]
    jobs.submit({
        "channel": target, "thread": None,
        "fallback_channel": s["channel"] if target != s["channel"] else None,
        "text": s["prompt"], "user": ALLOWED_USER,
        "event_id": f"sched-{s['id']}-{int(time.time())}",
        "in_thread": False, "is_mention": False,
        "permission_mode": config.PERMISSION_MODE, "kind": "scheduled",
        "reply_prefix": t("sched_fired", id=s["id"], spec=scheduler.spec_str(s)),
    })


# ─────────────────────────── Slack event handling ───────────────────────────
@app.event("message")
def on_message(body, event, logger):
    if event.get("channel_type") == "im":     # DMs → owner conversation
        _dispatch(body, event, is_mention=False)
        return
    # Getting here at all proves the app is subscribed to message.channels /
    # message.groups — which is what `!listen` needs and cannot otherwise check.
    autolisten.note_channel_event()
    # Channel/group message: engage only inside a registered auto-listen zone,
    # and never for @mentions (those arrive via app_mention → no double-handling).
    if BOT_USER_ID and f"<@{BOT_USER_ID}>" in (event.get("text") or ""):
        return
    channel = event.get("channel")
    if blocked.is_blocked(channel):
        return
    in_zone = autolisten.is_zone(channel, event.get("thread_ts"))
    if event.get("bot_id"):
        # Bots are ignored unless the owner allowlisted them AND this is a zone
        # — two explicit opt-ins. Loki's own ids are refused inside is_allowed
        # regardless of the list, which is what makes a bot loop impossible.
        if not in_zone:
            return
        botallow.observe(event)               # so `!bot seen` can offer its id
        if botmute.is_muted(channel, event.get("thread_ts")):
            return                            # `!exit` here — people still heard
        if botallow.is_allowed(event, {BOT_USER_ID, BOT_ID}):
            _dispatch(body, event, is_mention=False, auto_listen=True,
                      from_bot=True)
        return
    if in_zone:
        _dispatch(body, event, is_mention=False, auto_listen=True)


@app.event("app_mention")
def on_app_mention(body, event, logger):
    _dispatch(body, event, is_mention=True)    # channel @mentions


@app.event("member_joined_channel")
def on_member_joined(body, event, logger):
    if event.get("user") != BOT_USER_ID:       # only react to the bot's own invites
        return
    channel_id = event.get("channel")
    try:
        name = app.client.conversations_info(channel=channel_id)["channel"].get(
            "name", channel_id)
    except Exception:
        log.exception("conversations_info failed")
        name = channel_id
    try:
        dm = app.client.conversations_open(users=ALLOWED_USER)["channel"]["id"]
        app.client.chat_postMessage(
            channel=dm, text=t("invited", name=name, cid=channel_id))
    except Exception:
        log.exception("join-notify DM failed")


def _dispatch(body, event, is_mention: bool, auto_listen: bool = False,
              from_bot: bool = False) -> None:
    # Stay FAST (filter + enqueue) so Bolt acks within Slack's 3s window.
    subtype = event.get("subtype")
    if from_bot:
        if subtype and subtype not in ("bot_message", "file_share"):
            return
    elif (subtype and subtype != "file_share") or event.get("bot_id"):
        return
    # A bot has no member id; its own bot id is the identity we throttle and
    # log under. `is_owner` can never be true for one.
    user = event.get("user") or (event.get("bot_id") if from_bot else None)
    is_owner = user == ALLOWED_USER and not from_bot
    channel = event.get("channel")
    if not is_owner:
        # Non-owner: only via @mention OR inside an auto-listen zone (never a
        # bare DM), always forced into read-only plan mode, and silently ignored
        # in blocked channels.
        if not (is_mention or auto_listen) or not user:
            return
        if blocked.is_blocked(channel):
            return
    permission_mode = config.PERMISSION_MODE if is_owner else "plan"

    event_id = (body.get("event_id")
                or event.get("client_msg_id")
                or event.get("ts"))
    if dedup.already_seen(event_id):
        return

    if from_bot:
        # Many bots leave `text` empty and put everything in attachments.
        text = botallow.message_text(event)
    else:
        raw = message_text(event)
        text = _strip_mention(raw) if is_mention else raw

    # Attachments (owner only): classified here, downloaded in the worker.
    # Deny-by-default — executables and archives never leave Slack.
    attachments: list[dict] = []
    rejected: list[str] = []
    if is_owner:
        for f in (event.get("files") or [])[:files.MAX_INBOUND_FILES]:
            name = f.get("name") or "file"
            kind_ = files.classify_inbound(name, f.get("mimetype") or "")
            url = f.get("url_private_download") or f.get("url_private")
            if kind_ and url:
                attachments.append({"url": url, "name": name, "kind": kind_})
            else:
                rejected.append(name)
    if rejected:
        _post(channel, event.get("thread_ts") or event["ts"],
              t("file_rejected", names=", ".join(rejected[:4])))
    if not text and not attachments:
        return
    if not text:                           # attachment dropped with no caption
        text = (t("image_default") if any(a["kind"] == "image" for a in attachments)
                else t("file_default"))

    thread = event.get("thread_ts") or event["ts"]

    # Organization tier — None means unaffiliated (global loki.md guest scope).
    org = None if is_owner else orgs.resolve(user, channel)

    # Private, workspace-specific commands (gitignored extension point). Runs for
    # owner + named trusted users; bypasses the guest queue/throttle by design.
    if _private is not None:
        try:
            if _private.try_handle({
                    "app": app, "event": event, "text": text, "user": user,
                    "channel": channel, "thread": thread, "is_owner": is_owner,
                    "org": org, "post": _post}):
                return
        except Exception:
            log.exception("private command handler failed")

    # Checklists — owner `!check` create + anyone's `완료 N` toggle inside a
    # checklist thread. Clickable checkbox toggles arrive via app.action instead.
    try:
        if checklists.try_handle({
                "app": app, "event": event, "text": text, "user": user,
                "channel": channel, "thread": thread,
                "thread_root": event.get("thread_ts"),
                "is_owner": is_owner, "post": _post}):
            return
    except Exception:
        log.exception("checklist handler failed")

    # Polls — anyone who reaches Loki can ask for one ("이 후보들 투표로 만들어줘");
    # the creator (or owner) closes it. Votes arrive via app.action instead.
    try:
        if polls.try_handle({
                "app": app, "event": event, "text": text, "user": user,
                "channel": channel, "thread": thread,
                "thread_root": event.get("thread_ts"),
                "is_owner": is_owner, "from_bot": from_bot, "org": org,
                "post": _post, "user_name": _user_name,
                "thread_context": _thread_context,
                "channel_context": _channel_context}):
            return
    except Exception:
        log.exception("poll handler failed")

    # !summary <channel_id> stays here — it enqueues a job against ANOTHER
    # channel, which is Slack plumbing rather than a plain-text reply.
    if is_owner:
        m = _SUMMARY_RE.match(text)
        if m:
            jobs.submit({"channel": channel, "thread": thread,
                         "text": t("summary_request"), "user": user,
                         "event_id": event_id, "in_thread": False,
                         "is_mention": False, "permission_mode": "plan",
                         "target_channel": m.group(1), "kind": "summary"})
            return

    # Commands are for people. A bot is an event source, not an operator,
    # so its message skips the command layer and reaches the brain as text.
    if is_owner:
        m = _SEND_RE.match(text)
        if m:
            # Owner-only by design: this reads a file off the machine and puts
            # it in a chat. Orgs can't be granted it via `!org allow`.
            msg = (_send_files(channel, thread, m.group(1)) if m.group(1)
                   else t("send_usage"))
            if msg:
                _post(channel, thread, msg)
            return
        m = _BOT_RE.match(text)
        if m:
            _post(channel, thread, _bot_cmd(m.group(1)))
            return

    reply = (None if from_bot
             else commands.handle(text, _cmd_ctx(text, event, channel, is_owner,
                                                 user, org)))
    if reply is not None:
        _post(channel, thread, reply)
        return

    # Command aliases — `!name args` becomes the request and then runs through
    # the ordinary path, so throttle, queue and guest scope all still apply.
    kind = "owner" if is_owner else ("bot" if from_bot else "guest")
    reply_prefix = ""
    expanded = (None if from_bot
                else alias.resolve(text, is_owner, org, orgs.allows_command))
    if expanded is not None:
        text, reply_prefix = expanded
        if not text:
            return                  # known alias, this caller wasn't granted it
        kind = "alias"

    # Guest budget — a hard daily/weekly cap on what other people may spend.
    # Owners are never capped, same principle as the throttle below.
    if not is_owner:
        ok, key, params = budget.check_guest(org)
        if not ok:
            _post(channel, thread, t(key, **params))
            return

    # Guest throttle — protect the owner's subscription (owners never limited).
    # An org's Settings.rate overrides the global GUEST_RATE_PER_HOUR.
    if not is_owner:
        limit = orgs.rate(org)
        allowed, retry = ratelimit.check(user, limit=limit)
        if not allowed:
            _post(channel, thread,
                  t("rate_limited",
                    n=limit if limit is not None else config.GUEST_RATE_PER_HOUR,
                    m=retry))
            return

    qsize = jobs.JOBS.qsize()
    try:
        app.client.reactions_add(channel=channel, name="eyes", timestamp=event["ts"])
    except Exception:
        pass
    if qsize > 0:
        _post(channel, thread, t("queued", n=qsize))

    jobs.submit({"channel": channel, "thread": thread, "text": text,
                 "user": user, "event_id": event_id,
                 "in_thread": bool(event.get("thread_ts")),
                 "is_mention": is_mention, "permission_mode": permission_mode,
                 "kind": kind, "reply_prefix": reply_prefix,
                 "session_key": _session_key(channel, event.get("thread_ts")),
                 "org": org, "attachments": attachments})


def _post(channel: str, thread: str, text: str) -> None:
    try:
        app.client.chat_postMessage(channel=channel, thread_ts=thread, text=text)
    except Exception:
        log.exception("post failed")


# ─────────────────────────── entrypoint ───────────────────────────
def run() -> None:
    global BOT_USER_ID, BOT_ID
    scope.ensure_manifest()        # guest allowlist template on first boot
    alias.ensure_file()            # empty alias template alongside it
    selftest.run()
    try:
        me = app.client.auth_test()
        BOT_USER_ID, BOT_ID = me.get("user_id"), me.get("bot_id")
    except Exception:
        log.exception("auth.test failed")
        print("[loki] Slack auth failed — check SLACK_BOT_TOKEN.", file=sys.stderr)
        sys.exit(2)
    handler = SocketModeHandler(app, APP_TOKEN)
    # The heartbeat rides on the socket: no connection, no stamp, and the
    # watchdog retires us. Beating on a timer alone once kept a deaf worker
    # looking healthy for three days.
    health.start("slack", connected=lambda: bool(
        handler.client and handler.client.is_connected()))
    jobs.start(_handle, _on_job_error, kill=brain.tree_kill)
    providers.warm_shared()
    scheduler.start(_fire_schedule)
    assistant.start(app, _owner_dm)     # nudges Loki raises without being asked
    log.info("worker starting allowlist=%s work_dir=%s mode=%s lang=%s conc=%s",
             ALLOWED_USER, config.WORK_DIR, config.PERMISSION_MODE, config.LANG,
             config.JOB_CONCURRENCY)
    print(f"Loki (Slack) — allowlist={ALLOWED_USER}, work_dir={config.WORK_DIR}, "
          f"mode={config.PERMISSION_MODE}")
    print("Connecting to Slack (Socket Mode)…")
    handler.start()
