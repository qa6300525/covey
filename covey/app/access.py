"""Who the Bridge serves: the one place that decides it.

- A direct chat: the owner only (``Runtime.owner_open_id``). Pairing happens only there.
- A group: Feishu delivers only the messages that @ this bot (the app has
  ``im:message.group_at_msg``, not ``group_msg``), and a message counts only when its
  mentions name this bot (its open_id, or in a fetched message detail its app ID):
  @所有人 does not. The owner is always served; any other user once the group is open (``active``). The owner's
  messages in a personal group need no @ where Feishu sends every group message (``unmentioned``).
- No setting and no card opens a group (the 群聊 card, its confirmation card and 免@ were taken out, T987): the owner's
  @ there opens it (``owner_message``), and so does a member's when Feishu lists the owner among the group's members
  (``member_message``: the bot was brought into a group the owner is in). Not where Feishu says the group is external
  (it then stays the owner's only), nor where it cannot be a team space (``team_allowed``). A lookup that fails
  decides nothing; a member's @ that opened nothing looks again after LOOK_AGAIN seconds. A group turned off on the
  群聊 card of an older release (``deactivated_at``) stays the owner's only; one that waited for his word there
  (``pending_at``) opens as one never looked at.
- A bot's message is never served.
- A member's turn runs as the owner's own would (群成员只读 was taken out, T987: COVEY_GROUP_MEMBERS and a record's
  ``member_mode`` are not read); ``owner_turn`` still tells the owner's turns from the others (his principles).
- Card clicks: the owner, or anyone in an active group. The workspace manager, the
  directory picker (and a typed launch path) and pairing stay the owner's everywhere
  (``is_owner``); their controllers refuse others on the card.
- A topic a message opens (``starts_at_once``) starts with what its launch card would preselect, without the card
  (app/launch/launch_submit.py start_at_once); the launch card stays only as the fallback when nothing can be preselected.

- Spaces (core/spaces.py, the ``spaces`` section of harnesses.json): ``owner_accounts`` are more open_ids that are the
  owner wherever ``is_owner`` decides (the records keep the one ``owner_open_id``; only that account's direct message
  names the owner's private chat); with ``allow_team_spaces`` false no group opens, so only the owner is served;
  a group in ``personal_groups`` is the owner's own space: members are not served there even where one is active;
  ``notify_space`` is where ``notify_chat`` points. ``space_of`` tells what a chat is.

Everything refused is silent apart from one log line (``ignored message … reason=…`` here,
``card action … outcome=…`` for clicks), but for a person's direct message refused as not the owner's (``stranger``):
app/panels/strangers.py tells them once a day whose assistant this is. Each group is one record (read and written by
core/groups.py), ``groups/<sha256(chat_id)>.json``: ``chat_id``, ``active``, ``activated_by``,
``activated_at``, ``external`` (None until a lookup answered), ``checked_at`` once a member's @ looked at it,
``lookup_failed_at`` after the owner's @ found nothing, ``deactivated_at`` / ``deactivated_by`` after an older
release's 停用. The fields of an older release's confirmation card, 免@ and 设为只读 (``pending_*``, ``asking_at``,
``asked_*``, ``free_talk*``, ``member_mode*``) are not read. The chat lookups run outside the record's lock.

The owner's private chat with the bot, where the bot menu's answers go (app/panels/bot_menu.py), is
``owner-chat.json``: ``owner`` and ``chat_id``, written when the owner's direct message names
another chat than the one saved.
"""
from __future__ import annotations

import dataclasses
import json
import re
import time
from pathlib import Path

from covey.core import by_line, devices, inbound_ledger, owner_identity, plugin_cache
from covey.core.channel_ids import (
    EXTERNAL_ACTOR_ID,
    FEISHU,
    LOCAL_OWNER_ACTOR,
    WEB,
    WEB_OWNER_SPACE,
    normalize_key,
    parse_channel,
)
from covey.core.locks import resource_lock  # owner-chats.json
from covey.core.groups import activated, list_groups, read_group, save_group
from covey.core.proxy import read_contacts, read_settings
from covey.core import spaces
from covey.core.spaces import CHAT_ID, OPEN_ID
from covey.core.state import epoch_seconds, read_json, read_object, utc_now_iso, write_json
from covey.core.topics import proxy_topic
from covey.feishu.mentions import drop_mentions, mention_id, quote_label_lines
from covey.feishu.transport import call, lark_argv

OWNER_CHAT = 'owner-chat.json'
OWNER_CHATS = 'owner-chats.json'
OWNER_IDENTITY = owner_identity.FILE_NAME
MEMBER_PAGES = 5  # Pages of 100 a member list reads: a group of more than 500 lists its first 500.
LOOK_AGAIN = 600  # Seconds before a member's @ looks again at a group it opened nothing in (``member_message``).
WEB_GROUPS_SECONDS = 30.0  # How long the web page's groups (``web_groups``) are kept before their folder is listed again.
NAMES_FRESH = 7 * 86400  # Seconds a group's member list (core/spaces.py ``names_at``) is taken as it is (``learn_name``).
NAMES_RETRY = 600  # Seconds before a group whose member list named no one (it failed, or left the speaker out) is asked again.


@dataclasses.dataclass(frozen=True)
class Admission:
    """A message the Bridge serves: from the owner or not, in a group or a direct chat."""
    owner: bool
    group: bool


def is_proxy_chat(state_dir, chat_id) -> bool:
    """Whether ``chat_id`` is a proxy group recorded in ``state_dir``."""
    if not chat_id or state_dir is None:
        return False
    if read_settings(state_dir).get('group_chat_id') == chat_id:
        return True
    return any(c.get('kind') == 'group' and chat_id in (c.get('chat_id'), c.get('target'))
               for c in read_contacts(state_dir))


def readable_group_chat(state_dir, chat_id, access=None) -> bool:
    """Whether ``chat_id`` is a registered active non-external team group the bot is still in,
    visible read-only to the butler and project leads."""
    cid = str(chat_id or '')
    if not cid or state_dir is None:
        return False
    base = Path(state_dir)
    if access is not None and hasattr(access, 'readable_group'):
        return bool(access.readable_group(cid))
    record = read_group(base, cid)
    if record.get('deactivated_at'):
        return False
    space = spaces.read_space(base, cid)
    if space.get('left') is True:
        return False
    if access is not None and hasattr(access, 'active'):
        if not access.active(cid):
            return False
        if hasattr(access, 'proxy_chat') and access.proxy_chat(cid):
            return False
        return True
    if record.get('active') is not True or record.get('external') is not False:
        return False
    if is_proxy_chat(base, cid) or space.get('kind') in (spaces.PERSONAL, spaces.PROXY):
        return False
    return True


def readable_group_chats(state_dir, access=None) -> frozenset[str]:
    """The chat_ids of registered active open groups visible read-only to the butler and project leads."""
    if state_dir is None:
        return frozenset()
    if access is not None and hasattr(access, 'readable_groups'):
        return frozenset(access.readable_groups())
    base = Path(state_dir)
    return frozenset(
        record['chat_id']
        for record in list_groups(base)
        if readable_group_chat(base, record.get('chat_id'), access=access)
    )


def group_label(state_dir, chat_id) -> str:
    """Display label of group ``chat_id`` for read-only butler/lead outputs."""
    cid = str(chat_id or '')
    title = str(spaces.read_space(Path(state_dir), cid).get('title') or '').strip() if state_dir else ''
    if title:
        return f'群聊「{title}」'
    tail = cid[-8:]
    return f'群聊（{tail}）' if tail else '群聊'


def speaker_label(state_dir, chat_id, sender_id, access=None) -> str:
    """Human-readable speaker name in group ``chat_id`` via core/by_line.py ``speaker``."""
    sender = str(sender_id or '').strip()
    if not sender:
        return ''
    if access is not None and hasattr(access, 'speaker'):
        return str(access.speaker(chat_id, sender) or '')
    owner = False
    if access is not None and hasattr(access, 'is_owner'):
        owner = bool(access.is_owner(sender))
    elif access is not None and hasattr(access, 'owner_id'):
        owner_id = str(access.owner_id() or '').strip()
        owner = bool(owner_id) and sender == owner_id
    return by_line.speaker(Path(state_dir) if state_dir is not None else None, chat_id, sender, owner)


def top_level_allowed(state_dir, chat_id, ctx=None, access=None) -> bool:
    """Whether a topic in ``chat_id`` may also send notices or images to the chat's top level: the owner's private
    chat and personal groups only, never a team, external or proxy group."""
    chat = str(chat_id or '')
    if not chat:
        return False
    if ctx is not None and proxy_topic(ctx):
        return False
    if access is not None:
        if access.agent_chat(chat):
            return True
        if access.proxy_chat(chat) or access.owner_space() or access.owner_chat() or access.account_chats():
            return False
        if state_dir is None:
            return False
        return not read_group(state_dir, chat) and spaces.read_space(state_dir, chat).get('kind') not in (
            spaces.TEAM, spaces.PROXY)
    if state_dir is None or is_proxy_chat(state_dir, chat):
        return False
    base = Path(state_dir)
    owner_saved = read_object(base / OWNER_CHAT)
    identity_saved = owner_identity.parse_identity(read_object(base / OWNER_IDENTITY))
    chats_saved = read_object(base / OWNER_CHATS).get('chats')
    private = {c for c in (owner_saved.get('chat_id'),
                           identity_saved.primary_space if identity_saved is not None else '',
                           *(chats_saved.values() if isinstance(chats_saved, dict) else ()))
               if isinstance(c, str) and CHAT_ID.fullmatch(c)}
    if chat in private:
        return True
    group = read_group(state_dir, chat)
    kind = spaces.read_space(state_dir, chat).get('kind')
    if kind == spaces.PERSONAL and group.get('active') is not True:
        return True
    if group or kind in (spaces.TEAM, spaces.PROXY) or private:
        return False
    return True


def chat_info(profile, chat_id, log=lambda _: None):
    """Feishu's ``im/v1/chats/<chat_id>`` data, or None when it cannot be read."""
    if not CHAT_ID.fullmatch(chat_id):
        return None
    result = call(lark_argv(profile, 'api', 'GET', f'/open-apis/im/v1/chats/{chat_id}', '--as', 'bot',
                            '--format', 'json'), timeout=20, log=log)
    data = (result or {}).get('data')
    return data if isinstance(data, dict) else None


def chat_members(profile, chat_id, log=lambda _: None):
    """The users of group ``chat_id`` as [{'id': open_id, 'name'}], at most MEMBER_PAGES pages; None when Feishu did
    not list them (the app needs ``im:chat.members:read``)."""
    if not CHAT_ID.fullmatch(chat_id):
        return None
    found, token = [], ''
    for _ in range(MEMBER_PAGES):
        params = {'member_id_type': 'open_id', 'page_size': '100', **({'page_token': token} if token else {})}
        result = call(lark_argv(profile, 'api', 'GET', f'/open-apis/im/v1/chats/{chat_id}/members', '--as', 'bot',
                                '--params', json.dumps(params), '--format', 'json'), timeout=20, log=log)
        data = (result or {}).get('data')
        if not isinstance(data, dict):
            return None if not found else found
        for entry in data.get('items') or []:
            member = str((entry or {}).get('member_id') or '') if isinstance(entry, dict) else ''
            if OPEN_ID.fullmatch(member):
                found.append({'id': member, 'name': str(entry.get('name') or '')})
        token = str(data.get('page_token') or '')
        if not data.get('has_more') or not token:
            break
    return found


class Access:
    """The policy above over one Bridge's state. ``lookup(profile, chat_id)`` reads a chat
    (``chat_info``; tests replace it), ``members`` its users; ``identify`` gives it this bot's open_id and app ID."""

    def __init__(self, runtime, lookup=None, members=None) -> None:
        self.runtime = runtime
        self.bot_open_id = ''
        self.app_id = ''
        self.spaces = spaces.DEFAULT  # core/spaces.py Settings; app/unified.py sets them from harnesses.json.
        self.lookup = lookup or (lambda profile, chat_id: chat_info(profile, chat_id, self.runtime.log))
        # ``members(profile, chat_id)``: a group's users (``chat_members``; tests replace it).
        self.members = members or (lambda profile, chat_id: chat_members(profile, chat_id, self.runtime.log))
        self.files = {}  # name -> (its stat when read, its data): owner-chat.json, owner-chats.json (``saved``).
        self._unreadable = set()  # Names whose last read failed, logged once until one is read again (``saved``).
        self._web_groups = None  # (monotonic time, ``web_groups``) as last listed.
        self._names_tried = {}  # chat_id -> monotonic time its member list last named no one (``learn_name``).

    def identify(self, *, app_id='', bot_open_id=''):
        self.app_id, self.bot_open_id = str(app_id or ''), str(bot_open_id or '')

    def own_ids(self):
        """The IDs a mention of this bot carries: open_id in an event, app ID in a message detail."""
        return frozenset(i for i in (self.bot_open_id, self.app_id) if i)

    def channel_enabled(self, channel_id: str) -> bool:
        """Whether ``channel_id`` is currently enabled on this Bridge."""
        cid = str(channel_id or '').strip().lower()
        if cid == WEB:
            return True
        if cid == FEISHU:
            return bool(getattr(self.runtime, 'feishu_enabled', True))
        registry = getattr(self.runtime, 'channels', None)
        return bool(cid and registry is not None and registry.get(cid) is not None)

    def feishu_deliverable(self, chat_id: str = '') -> bool:
        """Whether messages and cards for ``chat_id`` should be delivered through the Feishu channel."""
        if not self.channel_enabled(FEISHU):
            return False
        chat = str(chat_id or '').strip()
        if not chat:
            return True
        return parse_channel(chat) in (FEISHU, '')

    def identity(self) -> owner_identity.OwnerIdentity | None:
        """Logical owner identity from ``owner-identity.json`` or derived in-memory from legacy Feishu state."""
        explicit = owner_identity.parse_identity(self.saved(OWNER_IDENTITY))
        if explicit is not None:
            return explicit
        return owner_identity.derive_legacy(self.saved(owner_identity.BOT_IDENTITY_FILE), self.saved(OWNER_CHAT))

    def owner_id(self) -> str:
        """Logical owner actor ID across Feishu and Feishu-free deployments."""
        owner = str(self.runtime.owner_open_id or '').strip()
        if owner:
            return owner
        explicit = owner_identity.parse_identity(self.saved(OWNER_IDENTITY))
        if explicit is not None and explicit.owner_id:
            return explicit.owner_id
        return '' if self.channel_enabled(FEISHU) else LOCAL_OWNER_ACTOR

    def is_owner(self, user_id) -> bool:
        actor = str(user_id or '').strip()
        if not actor:
            return False
        owner = str(self.runtime.owner_open_id or '').strip()
        if owner and (actor == owner or actor in self.spaces.owner_accounts):
            return True
        ident = self.identity()
        if ident is not None:
            if actor in ident.all_actors() or actor in self.spaces.owner_accounts:
                return True
            ext = EXTERNAL_ACTOR_ID.fullmatch(actor)
            if ext:
                ch, _, key = ext.groups()
                for bound in ident.actors_for(ch):
                    if bound == actor or bound == key:
                        return True
                    try:
                        if normalize_key(bound) == key:
                            return True
                    except ValueError:
                        continue
            if ':' in actor:
                ch, _, raw = actor.partition(':')
                if ch == WEB and raw == ident.owner_id:
                    return True
                if raw and raw in ident.actors_for(ch):
                    return True
                if ch == FEISHU and owner and raw == owner:
                    return True
        elif ':' in actor:
            ch, _, raw = actor.partition(':')
            if ch == FEISHU and owner and (raw == owner or raw in self.spaces.owner_accounts):
                return True
        return not self.channel_enabled(FEISHU) and actor in (LOCAL_OWNER_ACTOR, f'{WEB}:{LOCAL_OWNER_ACTOR}')

    def group(self, chat_id) -> dict:
        """The group's record (core/groups.py); {} for a direct chat or a group the owner has not @-ed the bot in."""
        return read_group(self.runtime.state_dir, chat_id)

    def team_allowed(self, chat_id) -> bool:
        """Whether group ``chat_id`` can be a team space: not with ``allow_team_spaces`` false, not a personal group."""
        return self.spaces.allow_team_spaces and chat_id not in self.spaces.personal_groups

    def active(self, chat_id) -> bool:
        if not self.team_allowed(chat_id):
            return False
        record = self.group(chat_id)
        return record.get('active') is True and record.get('external') is False

    def readable_group(self, chat_id) -> bool:
        """Whether topics in group ``chat_id`` are visible read-only to the butler and project leads:
        a registered active non-external team group that is neither a proxy chat nor marked left."""
        cid = str(chat_id or '')
        if not cid or not self.active(cid) or self.proxy_chat(cid):
            return False
        if self.group(cid).get('deactivated_at'):
            return False
        return spaces.read_space(self.runtime.state_dir, cid).get('left') is not True

    def readable_groups(self) -> frozenset[str]:
        """The chat_ids of registered active team groups visible read-only to the butler and project leads."""
        state = self.runtime.state_dir
        if state is None:
            return frozenset()
        return frozenset(
            record['chat_id']
            for record in list_groups(state)
            if self.readable_group(record.get('chat_id'))
        )

    def allows(self, user_id, chat_id) -> bool:
        """A click or a routed message from ``user_id`` in ``chat_id``: the owner, or an active group."""
        return self.is_owner(user_id) or bool(user_id and self.active(chat_id))

    # The reasons worth a note in the owner's message ledger (core/inbound_ledger.py): the others are a message not meant
    # for the bot (a group's talk without its @) or the stranger's, which the owner never sent.
    LEDGER_REASONS = ('bot_identity_unknown', 'pairing_in_group', 'empty', 'no_text')

    def ignore(self, event, reason):
        message = str(event.get('message_id') or event.get('id') or '')
        self.runtime.log(f'ignored message id={message[-10:]} reason={reason}')
        if reason in self.LEDGER_REASONS and self.is_owner(str(event.get('sender_id') or '')):
            inbound_ledger.note(self.runtime.state_dir, message, 'ignored', reason=reason, event=event)

    def mentions_bot(self, mentions) -> bool:
        own = self.own_ids()
        return bool(own) and isinstance(mentions, list) and any(
            isinstance(m, dict) and mention_id(m) in own for m in mentions)

    def admit(self, event, ctx=None):
        """The Admission of a message from Feishu, or None (logged) when it is not served. With ``ctx`` (the Bridge's,
        app/clicks/card_routing.py) a member's @ in a group no one opened may open it (``opens``)."""
        sender = str(event.get('sender_id') or '')
        group = event.get('chat_type') == 'group'
        owner = self.is_owner(sender)
        chat = str(event.get('chat_id') or '')
        reason = ('bot_sender' if event.get('sender_type') not in (None, '', 'user') else
                  'no_sender' if not sender else
                  'not_owner' if not group and not owner else
                  'bot_identity_unknown' if group and not self.bot_open_id else
                  self.unmentioned(event, chat, sender) if group and not self.mentions_bot(event.get('mentions')) else
                  'group_inactive' if group and not owner and not self.opens(ctx, chat) else '')
        if reason:
            self.ignore(event, reason)
            return None
        if owner and not group:
            if sender == self.runtime.owner_open_id:  # Not another account's chat.
                self.remember_owner_chat(chat)
            elif sender in self.spaces.owner_accounts:
                self.remember_account_chat(sender, chat)
            elif self.channel_enabled(FEISHU) and parse_channel(chat) == FEISHU:
                self.remember_owner_chat(chat)
        return Admission(owner=owner, group=group)

    def stranger(self, event) -> str:
        """The open_id of a person whose direct message ``admit`` refuses as not the owner's (``not_owner``) once the
        Bridge has an owner: whom app/panels/strangers.py may tell whose assistant this is. '' for any other message."""
        sender = str(event.get('sender_id') or '')
        if (event.get('chat_type') == 'group' or event.get('sender_type') not in (None, '', 'user') or not sender
                or not self.owner_id() or self.is_owner(sender)):
            return ''
        return sender

    def unmentioned(self, event, chat_id, sender) -> str:
        """Why a group message without the bot's @ is not served; '' for the owner's in a personal group, his own space
        (it takes effect where Feishu sends every group message), unless it @s someone else."""
        if not (sender and chat_id in self.spaces.personal_groups and self.is_owner(sender)):
            return 'not_mentioned'
        mentions = event.get('mentions')
        if isinstance(mentions, list) and mentions or '@_all' in str(event.get('content') or ''):
            return 'for_others'  # It @s someone else: said to them.
        return 'proxy_chat' if self.proxy_chat(chat_id) else ''

    def proxy_chat(self, chat_id) -> bool:
        """Whether the proxy uses group ``chat_id`` (its own group or a whitelisted one): it sends as the owner there,
        so a message without the @ there may be its reply rather than the owner's words."""
        return is_proxy_chat(self.runtime.state_dir, chat_id)

    def owner_turn(self, chat_id, sender_id) -> bool:
        """Whether a turn is the owner's own, so it reads the owner's 通用 principles (app/turns/runs.py): when the message
        that started it is the owner's (``is_owner``), and any turn in the owner's primary space or private chat, where
        only the owner is served. A job that kept no sender (older records, continuations, retries) elsewhere is not."""
        if sender_id:
            return self.is_owner(sender_id)
        chat = str(chat_id or '')
        if not chat:
            return False
        return chat in self._owner_private_chats(include_accounts=False)

    def saved(self, name) -> dict:
        """The state directory's small file ``name`` (owner-chat.json, owner-chats.json, owner-identity.json) as read last,
        read again only when its stat changed (each write renames a new file over it: a new inode). Every message and click,
        and the web page's three threads every second, asked for owner-chat.json, opened again each time; an NFS open of it
        held all three for minutes while the client's NFSv4 state recovery could not start (2026-11-23, dmesg kthread_run: -4).
        {} without a state directory or a file.

        A stat hangs as long as an open when the network disk stalls, and every operation of the web page asks for these
        files first (app/web/web_ops.py ``Ops.run``). So once a file has been read, its stat runs on core/plugin_cache.py's
        stat threads and is waited for at most its STAT_WAIT_SECONDS: past it the file as read last goes on (logged once a
        stall); the stat still comes back, and the ask after it reads a changed file again (an account taken out is seen
        then). Nothing is guessed: the first ask, and the ask after a read that failed, stat and read here for as long as
        the disk takes, and a read that failed answers {} that once and is never kept."""
        if self.runtime.state_dir is None:
            return {}
        path = self.runtime.state_dir / name
        kept = self.files.get(name)
        if kept is None:
            stamp = plugin_cache.stamp_of(path)
        else:
            now = plugin_cache.stamps_now([path])
            if now is None or now[0] == kept[0]:
                return kept[1]
            stamp = now[0]
        data = {}
        if stamp is not None:
            try:
                value = read_json(path)
            except FileNotFoundError:
                stamp = None  # Gone since its stat.
            except (OSError, ValueError) as exc:  # A passing disk error or a file that is not JSON: read again next time.
                self.files.pop(name, None)
                if name not in self._unreadable:
                    self._unreadable.add(name)
                    self.runtime.log(f'{name} unreadable ({type(exc).__name__}): taken as empty, read again at the next ask')
                return {}
            else:
                data = value if isinstance(value, dict) else {}
        self._unreadable.discard(name)
        self.files[name] = (stamp, data)
        return data

    def wrote(self, name, data) -> None:
        """This process wrote ``data`` as ``name``: kept with the file's new stat, so the next ``saved`` does not open it again."""
        try:
            stat = (self.runtime.state_dir / name).stat()
        except (OSError, TypeError):
            self.files.pop(name, None)
            return
        self.files[name] = ((stat.st_ino, stat.st_mtime_ns, stat.st_size), data)

    def _saved_feishu_chat(self) -> str:
        saved = self.saved(OWNER_CHAT)
        chat_id = saved.get('chat_id')
        if not isinstance(chat_id, str) or not CHAT_ID.fullmatch(chat_id) or parse_channel(chat_id) == WEB:
            return ''
        saved_owner = str(saved.get('owner') or '').strip()
        if not saved_owner:
            return ''
        owner = str(self.runtime.owner_open_id or '').strip()
        if owner and saved_owner == owner:
            return chat_id
        explicit = owner_identity.parse_identity(self.saved(OWNER_IDENTITY))
        if explicit is not None and saved_owner in explicit.all_actors():
            return chat_id
        return ''

    def owner_space(self) -> str:
        """The owner's logical primary space: ``owner-identity.json`` primary_space, legacy ``owner-chat.json``,
        or ``ch_web_owner`` when Feishu is disabled."""
        explicit = owner_identity.parse_identity(self.saved(OWNER_IDENTITY))
        if explicit is not None and explicit.primary_space:
            return explicit.primary_space
        if self.channel_enabled(FEISHU):
            return self.owner_chat()
        legacy = self._saved_feishu_chat()
        return legacy or WEB_OWNER_SPACE

    def channel_owner_chat(self, channel_id: str) -> str:
        """The owner's direct delivery chat ID on ``channel_id`` when that channel is enabled and bound, else ''."""
        cid = str(channel_id or '').strip().lower()
        if not cid or not self.channel_enabled(cid):
            return ''
        if cid == FEISHU:
            saved = self._saved_feishu_chat()
            if saved:
                return saved
        explicit = owner_identity.parse_identity(self.saved(OWNER_IDENTITY))
        if explicit is not None:
            bound = explicit.chat_for(cid)
            if bound and (cid != FEISHU or parse_channel(bound) != WEB):
                return bound
        if cid == WEB:
            return self.owner_space()
        return ''

    def feishu_owner_chat(self) -> str:
        """The owner's bound Feishu private chat when Feishu is enabled, else ''."""
        return self.channel_owner_chat(FEISHU)

    def owner_chat(self) -> str:
        """The owner's Feishu private chat as last seen when Feishu is enabled; '' when unknown or disabled.

        Logical callers (web, butler, projects, revisits) should call ``owner_space()``; channel-specific
        delivery callers should call ``channel_owner_chat(channel_id)`` or ``feishu_owner_chat()``.
        """
        return self.feishu_owner_chat()

    def notify_chat(self) -> str:
        """Where Feishu notices go (the early/late digest, 手上的事 and its board, alerts, the app setup card):
        '' when Feishu is disabled, else ``spaces.notify_space`` or ``feishu_owner_chat()``."""
        if not self.channel_enabled(FEISHU):
            return ''
        return self.spaces.notify_space or self.feishu_owner_chat()

    def _owner_private_chats(self, include_accounts: bool = True) -> set[str]:
        candidates = [self.owner_space(), self.feishu_owner_chat()]
        if include_accounts:
            candidates.extend(self.account_chats().values())
        chats = {c for c in candidates if c}
        explicit = owner_identity.parse_identity(self.saved(OWNER_IDENTITY))
        if explicit is not None:
            for ch, chat_id in explicit.channel_chats:
                if ch not in (FEISHU, WEB) and chat_id and self.channel_enabled(ch):
                    chats.add(chat_id)
        return chats

    def space_of(self, chat_id) -> str:
        """The space ``chat_id`` is (core/spaces.py KINDS; '' unbound): the settings' personal groups, the proxy's
        groups, the owner's primary space or private chat, an active group."""
        chat_id = str(chat_id or '')
        private_chats = self._owner_private_chats()
        return spaces.space_of(self.spaces, chat_id,
                               private=bool(chat_id) and chat_id in private_chats,
                               proxy=self.proxy_chat(chat_id), active=self.active(chat_id))

    def device_space(self, chat_id) -> str:
        """Which of a device's ``spaces`` (core/devices.py SPACES) ``chat_id`` is: ``owner_private`` (the owner's private
        chat, any of the owner's accounts), ``personal_groups`` (a group in the settings' personal groups), ``team`` (an
        active group); '' for any other chat, the proxy's groups included: no device is ever offered there."""
        chat_id = str(chat_id or '')
        kind = self.space_of(chat_id)
        if kind == spaces.PERSONAL:
            return 'personal_groups' if chat_id in self.spaces.personal_groups else 'owner_private'
        return 'team' if kind == spaces.TEAM else ''

    def allows_device(self, chat_id, device) -> bool:
        """Whether the device (a ``devices.Device`` or its alias) may be used in ``chat_id``: the chat's space is one of
        the device's ``spaces`` (devices.json; ``owner_private`` unless it says more). Unknown alias: no. The launch
        card, 换配置 and the start of a turn all ask this (rule 11: no one else compares open_ids or chats for it)."""
        try:
            found = device if hasattr(device, 'spaces') else devices.current().device(device)
        except devices.UnknownDevice:
            return False
        kind = self.device_space(chat_id)
        return bool(kind) and kind in found.spaces

    def account_chats(self) -> dict:
        """The private chat of each of the owner's other accounts (``owner_accounts``) with the bot, as last seen:
        open_id -> chat_id (``owner-chats.json``); {} when none is saved or they were saved for another owner."""
        if not self.spaces.owner_accounts:
            return {}
        saved = self.saved(OWNER_CHATS)
        chats = saved.get('chats') if isinstance(saved.get('chats'), dict) else {}
        owner = self.runtime.owner_open_id
        if not owner or saved.get('owner') != owner:
            return {}
        return {user: chat for user, chat in chats.items()
                if user in self.spaces.owner_accounts and isinstance(chat, str) and CHAT_ID.fullmatch(chat)}

    def account_chat(self, user_id) -> str:
        """The private chat of the owner's other account ``user_id`` with the bot as last seen; '' when unknown."""
        return self.account_chats().get(str(user_id or ''), '')

    def remember_account_chat(self, user_id, chat_id) -> None:
        """``chat_id`` is the private chat of the owner's other account ``user_id``: saved when it is not the one saved."""
        owner = self.runtime.owner_open_id
        if not owner or user_id not in self.spaces.owner_accounts or not CHAT_ID.fullmatch(chat_id or '') \
                or self.runtime.state_dir is None or self.account_chat(user_id) == chat_id:
            return
        path = self.runtime.state_dir / OWNER_CHATS
        try:
            with resource_lock('owner-chats', str(path)):
                self.files.pop(OWNER_CHATS, None)  # Read the file itself under its lock: another process may have written it.
                chats = self.account_chats()
                chats[user_id] = chat_id
                data = {'owner': owner, 'chats': chats}
                write_json(path, data)
                self.wrote(OWNER_CHATS, data)
        except OSError as exc:
            self.runtime.log(f'owner account chat not saved ({type(exc).__name__})')

    @property
    def agent_groups(self) -> frozenset:
        """The personal groups (``spaces.personal_groups``): each has a butler, a menu card and a board of its own."""
        return self.spaces.personal_groups

    def board_groups(self) -> frozenset:
        """The personal groups with a board record of their own: not the notify space, whose board is the default one."""
        return self.spaces.personal_groups - {self.spaces.notify_space}

    def agent_chat(self, chat_id, group=None) -> bool:
        """Whether the owner's top-level messages in ``chat_id`` go to its butler (app/butler/butler.py): a personal
        group, the owner's primary space or private chat as last seen, or the private chat of one of the owner's other
        accounts. ``group`` None: either; True: only a group; False: only a private chat."""
        chat_id = str(chat_id or '')
        if not chat_id:
            return False
        if chat_id in self.spaces.personal_groups:
            return group is not False
        private_chats = self._owner_private_chats()
        return group is not True and chat_id in private_chats

    def remember_owner_chat(self, chat_id) -> None:
        """``chat_id`` is the owner's Feishu private chat: saved when it is not the one saved."""
        owner = str(self.runtime.owner_open_id or '').strip()
        if not owner or not CHAT_ID.fullmatch(chat_id or '') or parse_channel(chat_id) == WEB \
                or self.runtime.state_dir is None or self.feishu_owner_chat() == chat_id:
            return
        try:
            data = {'owner': owner, 'chat_id': chat_id}
            write_json(self.runtime.state_dir / OWNER_CHAT, data)
            self.wrote(OWNER_CHAT, data)
            if (self.runtime.state_dir / OWNER_IDENTITY).exists():
                owner_identity.bind_channel_actor(self.runtime.state_dir, FEISHU, owner, chat_id=chat_id)
                self.files.pop(OWNER_IDENTITY, None)
        except OSError as exc:
            self.runtime.log(f'owner chat not saved ({type(exc).__name__})')

    def strip(self, event) -> dict:
        """``event`` without this bot's own @: its ``@名字`` (or placeholder key) in the text and
        its entry in the mentions. Other mentions stay, and so does the bot's name typed as text."""
        mentions = event.get('mentions') if isinstance(event.get('mentions'), list) else []
        own = self.own_ids()

        def tokens(entries):
            return {t if t.startswith('@') else '@' + t for m in entries if isinstance(m, dict)
                    for t in (str(m.get('key') or ''), str(m.get('name') or '')) if t}
        mine = [m for m in mentions if isinstance(m, dict) and mention_id(m) in own]
        removed = tokens(mine)
        if not removed:
            return event
        content = str(event.get('content') or '')
        # Every mention's text is matched, longest first: a bot "小助" leaves "@小助手" alone.
        pattern = '|'.join(re.escape(t) for t in sorted(tokens(mentions), key=len, reverse=True))
        hits = [m for m in re.finditer(pattern, content) if m.group(0) in removed]
        # Those a space, @ or the end follows; with none, as many as the bot was mentioned. The same
        # name typed as plain text ("问问@小助手怎么看") stays.
        bounded = [m for m in hits if content[m.end():m.end() + 1] in ('', ' ', '\u00a0', '\n', '@')]
        chosen = bounded or hits[:len(mine)]
        for m in sorted(chosen, key=lambda m: m.start(), reverse=True):
            end = m.end() + (content[m.end():m.end() + 1] in (' ', '\u00a0'))
            content = content[:m.start()] + content[end:]
        return {**event, 'content': content.strip(), 'mentions': drop_mentions(mentions, own)}

    def member_text(self, event) -> dict:
        """A member's message with its lines that read like the Bridge's own labels (发送者：…,
        被回复消息：…) quoted, so only the Bridge's first line names the sender."""
        return {**event, 'content': quote_label_lines(str(event.get('content') or ''))}

    def sender_label(self, event) -> str:
        """Who sent a group message, as the line its prompt starts with: core/by_line.py ``speaker`` (the names
        ``learn_name`` noted), the name the message's own mentions give where the record has none."""
        sender = str(event.get('sender_id') or '')
        chat = str(event.get('chat_id') or '')
        owner = self.is_owner(sender)
        who = by_line.speaker(self.runtime.state_dir, chat, sender, owner)
        if not owner and who.startswith(by_line.MEMBER):
            name = self._mentioned(event, sender)
            who = f'{name}（{by_line.MEMBER}）' if name else who
        return by_line.SENDER_HEAD + who

    def speaker(self, chat_id, sender_id) -> str:
        """How a prompt names who said something in group ``chat_id`` (core/by_line.py ``speaker``), for the history's
        turns (app/prompts.py render_history) and 群里前面的消息 (app/panels/group_context.py); reads only what is noted."""
        return by_line.speaker(self.runtime.state_dir, chat_id, sender_id, self.is_owner(sender_id))

    def names_of(self, chat_id) -> dict:
        """open_id -> name of the people group ``chat_id``'s record names (core/spaces.py ``names``), for the labels of the
        messages a group message quotes or forwards (feishu/media.py enrich_incoming_event); {} when it names none."""
        names = spaces.read_space(self.runtime.state_dir, str(chat_id or '')).get('names')
        return dict(names) if isinstance(names, dict) else {}

    @staticmethod
    def _mentioned(event, open_id) -> str:
        """The name ``event``'s mentions give ``open_id``; '' when they do not name him."""
        mentions = event.get('mentions') if isinstance(event.get('mentions'), list) else []
        return next((str(m.get('name')).strip().lstrip('@') for m in mentions
                     if isinstance(m, dict) and mention_id(m) == open_id and str(m.get('name') or '').strip()), '')

    def learn_name(self, profile, event) -> None:
        """Has the record of the group ``event`` was sent in (core/spaces.py ``names``) name its sender, for the prompt's
        发送者 line (``sender_label``), the cards' grey lines (core/by_line.py) and the web page: the owner's name is
        bot-identity.json's, nothing to do; a member's is taken from the record while its member list is fresh (NAMES_FRESH
        since ``names_at``), else from the message's mentions, else from Feishu's member list of the group (``members``, the
        app's im:chat.members:read), read here, outside every lock, at most once in NAMES_RETRY per group while it names
        no one. A failure is logged and leaves the record as it was: a name noted before stays, else the prompt names him
        by the end of his open_id."""
        sender = str(event.get('sender_id') or '')
        chat = str(event.get('chat_id') or '')
        if not sender or self.runtime.state_dir is None or not CHAT_ID.fullmatch(chat) or self.is_owner(sender):
            return
        record = spaces.read_space(self.runtime.state_dir, chat)
        names = record.get('names') if isinstance(record.get('names'), dict) else {}
        listed_at = epoch_seconds(record.get('names_at'))
        if names.get(sender) and listed_at is not None and time.time() - listed_at < NAMES_FRESH:
            return
        mentioned = self._mentioned(event, sender)
        if mentioned and not names.get(sender):
            self.note_group(chat, names={sender: mentioned})
            return
        clock = time.monotonic()
        if clock - self._names_tried.get(chat, -float('inf')) < NAMES_RETRY:
            return
        found = self.note_roster(profile, chat, sender) or ()
        if any(isinstance(m, dict) and m.get('id') == sender and str(m.get('name') or '').strip() for m in found):
            self._names_tried.pop(chat, None)
        else:
            self._names_tried[chat] = clock

    def note_roster(self, profile, chat_id, first=''):
        """Feishu's member list of group ``chat_id`` (``members``) with their names noted in its record (core/spaces.py
        ``note_group`` ``roster``), ``first`` kept should the record keep only the newest NAMES_KEPT; outside every lock.
        The list, or None when Feishu did not give it (logged)."""
        try:
            found = self.members(profile, chat_id)
        except Exception as exc:  # noqa: BLE001 - the names stay as noted; the prompt says the open_id's end
            self.runtime.log(f'group members not read chat={chat_id[-8:]} ({type(exc).__name__})')
            return None
        if not isinstance(found, list):
            self.runtime.log(f'group members not read chat={chat_id[-8:]}')
            return None
        roster = {str(m.get('id')): str(m.get('name') or '').strip() for m in found
                  if isinstance(m, dict) and m.get('id') and str(m.get('name') or '').strip()}
        if first in roster:
            roster[first] = roster.pop(first)  # The newest: kept whatever the size of the group.
        if roster:
            self.note_group(chat_id, names=roster, roster=True)
        return found

    def _save(self, chat_id, change):
        """Apply ``change(record)`` to the group's record under its lock; no Feishu call inside."""
        return save_group(self.runtime.state_dir, chat_id, change)

    def _looked_up(self, ctx, chat_id):
        """(True or False as Feishu says whether the group is external, None when the lookup failed (logged); its name,
        '' when Feishu gave none)."""
        data = self.lookup(ctx.profile, chat_id)
        data = data if isinstance(data, dict) else {}
        external = data.get('external')
        if not isinstance(external, bool):
            self.runtime.log(f'group lookup failed chat={chat_id[-8:]}; not activated')
            return None, ''
        return external, str(data.get('name') or '')

    def _external(self, ctx, chat_id):
        """True or False as Feishu says; None when the lookup failed (logged). The name Feishu gave with it is noted for the
        web page (``note_group``): no lookup of its own."""
        external, name = self._looked_up(ctx, chat_id)
        if name:
            self.note_group(chat_id, title=name)
        return external

    def note_group(self, chat_id, **fields) -> dict:
        """core/spaces.py note_group for group ``chat_id`` (its name, its starters' names, whether the bot left it: what the web
        page shows of it), never raised: a failure is logged and {} returned. Takes only the record's own lock."""
        state = self.runtime.state_dir
        if state is None or not CHAT_ID.fullmatch(str(chat_id or '')):
            return {}
        kind = spaces.PERSONAL if chat_id in self.spaces.personal_groups else spaces.TEAM
        try:
            return spaces.note_group(state, chat_id, kind=kind, **fields)
        except (OSError, TypeError, ValueError) as exc:
            self.runtime.log(f'group note not saved chat={chat_id[-8:]} ({type(exc).__name__})')
            return {}

    def web_groups(self) -> dict:
        """The groups whose topics the web page shows beside the private chat's (docs/web.md 数据约定 v61): chat_id -> what it
        is there, ``personal`` (a personal group), ``external`` (Feishu says it is external: the owner's only) or ``team``.
        Every group the Bridge keeps a record of (a message was served in it, core/groups.py) and every personal group, but
        the proxy's (its topics are the contacts', ``proxy_chat``). Listed again at most every WEB_GROUPS_SECONDS: the web
        page's threads ask each second. Read only; nothing decides who is served by it."""
        now = time.monotonic()
        kept = self._web_groups
        if kept is not None and now - kept[0] < WEB_GROUPS_SECONDS:
            return kept[1]
        found = {}
        for record in list_groups(self.runtime.state_dir):
            found[record['chat_id']] = 'external' if record.get('external') is True else 'team'
        for chat in self.spaces.personal_groups:
            found[chat] = 'personal'
        owners = {c for c in (self.owner_space(), self.feishu_owner_chat()) if c}
        found = {chat: kind for chat, kind in sorted(found.items())
                 if chat not in owners and CHAT_ID.fullmatch(chat) and not self.proxy_chat(chat)}
        self._web_groups = (now, found)
        return found

    def _activate(self, record, owner, external, chat_id):
        """core/groups.py ``activated``, except where the group cannot be a team space (``team_allowed``): the lookup is
        kept, the group stays inactive."""
        if self.team_allowed(chat_id):
            return activated(record, owner, external)
        record.update(external=external, active=False)
        return record

    def opens(self, ctx, chat_id) -> bool:
        """Whether a member's @ in group ``chat_id`` is served: the group is open (``active``), or this @ opens it
        (``member_message``, which looks only with a ``ctx``)."""
        return self.active(chat_id) or (ctx is not None and self.member_message(ctx, chat_id))

    def owner_message(self, ctx, chat_id, owner) -> None:
        """The owner @-ed the bot in group ``chat_id``: a group no one opened yet opens, unless Feishu says it is external
        or it cannot be a team space (``team_allowed``), which it then stays (the owner's only). Feishu is asked the first
        time, and after a lookup that failed; a group turned off on an older release's 群聊 card (``deactivated_at``) is
        never looked at again. ``owner``: whom the opening is recorded as by."""
        record = self.group(chat_id)
        if record.get('active') is True or record.get('deactivated_at') or record.get('external') is True:
            return
        external = record.get('external')
        if external is None:
            external = self._external(ctx, chat_id)
            if external is None:
                # Still known as a group (its topics offer no fork); the owner's next @ looks again.
                self._save(chat_id, lambda current: {**current, 'lookup_failed_at': utc_now_iso()})
                return
        elif not self.team_allowed(chat_id):
            return  # Known, and it stays the owner's: no write at each of his @.

        def decide(current):
            if current.get('active') is True or current.get('deactivated_at'):
                return None  # Opened or turned off while the lookup ran.
            return self._activate(current, owner, external, chat_id)
        record = self._save(chat_id, decide)
        self.runtime.log(f"group chat={chat_id[-8:]} external={external} active={record.get('active')} by=owner")

    def member_message(self, ctx, chat_id) -> bool:
        """A member @-ed the bot in group ``chat_id``, which is not open: it opens when Feishu says it is not external
        and lists the owner among its members (the bot was brought into a group he is in), where it can be a team space
        (``team_allowed``). Not in a group known to be external or turned off on an older release's 群聊 card; a look
        that opened nothing (the owner not listed, a lookup or member list that failed) is not made again for LOOK_AGAIN
        seconds, however many @ come. Whether the group is open now."""
        if not self.team_allowed(chat_id) or not CHAT_ID.fullmatch(chat_id or ''):
            return False
        record = self.group(chat_id)
        if record.get('deactivated_at') or record.get('external') is True:
            return False
        since = epoch_seconds(record.get('checked_at'))
        if since is not None and time.time() - since < LOOK_AGAIN:
            return False
        external = record.get('external')
        if external is None:
            external = self._external(ctx, chat_id)
        listed = self.owner_listed(ctx, chat_id) if external is False else None

        def decide(current):
            if current.get('active') is True and current.get('external') is False or current.get('deactivated_at'):
                return None  # Opened or turned off meanwhile.
            current['checked_at'] = utc_now_iso()
            if external is not None:
                current.update(external=external, active=False)
            if external is False and listed:
                return self._activate(current, self.runtime.owner_open_id, False, chat_id)
            return current
        record = self._save(chat_id, decide)
        opened = record.get('active') is True and record.get('external') is False
        self.runtime.log(f"group chat={chat_id[-8:]} external={external} owner_listed={listed} active={opened} by=member")
        return opened

    def owner_listed(self, ctx, chat_id):
        """True or False as Feishu's member list of group ``chat_id`` says whether the owner (any of his accounts) is in
        it; None when Feishu did not list them (the app needs ``im:chat.members:read``; logged)."""
        found = self.note_roster(ctx.profile, chat_id)  # Its names too: the member's 发送者 line needs no second read.
        if found is None:
            return None  # Nothing decided; the owner's @ opens it all the same.
        return any(isinstance(m, dict) and self.is_owner(str(m.get('id') or '')) for m in found)

    def needs_at(self, chat_id) -> bool:
        """Whether what is said in ``chat_id`` reaches the Bridge only with the bot's @ (Feishu sends this app a group's
        messages that @ it, ``unmentioned``), so a card asking for the next message there says so: a group the Bridge keeps a
        record of, not a personal group (where the owner's may come without it)."""
        chat_id = str(chat_id or '')
        return bool(self.group(chat_id)) and chat_id not in self.spaces.personal_groups

    def starts_at_once(self, chat_id) -> bool:
        """Whether a topic a message opens in ``chat_id`` starts with what its launch card would preselect, without the
        card (app/launch/launch_submit.py start_at_once): every chat (direct chats with or without the butler, personal
        groups, team groups and proxy groups); the card is only the fallback when nothing can be preselected."""
        return bool(str(chat_id or ''))
