"""Hands-off mode: the user's allowlist of confirmations that run without asking.

Off by default. A run turns it on only when both hold: the run asked for it
(`freefall run --hands-off`, or `hands_off: true` in session.create, which
`freefall-client connect --hands-off` sends) AND the user's allowlist file is
present and well formed. The file is `~/.config/freefall/allowlist.toml`, or
the path in `hands_off_allowlist` (the user config file or
FREEFALL_HANDS_OFF_ALLOWLIST; a config file in the working directory cannot
set it, config.CWD_CONFIG_UNTRUSTED). A missing, unreadable or malformed file
turns the mode off for that run and the banner says why: it fails closed.

The file::

    version = 1

    [[rule]]
    id = "notes-send"          # named in every log line it approves
    app = "com.apple.Notes"    # bundle id or app name, compared lowercase
    actions = ["send"]         # send | delete | other
    title = "Shopping"         # optional: regex on the focused window or dialog text
    domain = "example.com"     # optional: the host in the browser's own address bar

A confirmation the gate would ask for runs without asking when one rule
names the app the line goes to, every action class the line has, and, when
the rule has them, the title and the domain. A key line's keys go to the
focused element, as the brain trusts the client's report of it
(SessionBrain.client_focus: of the app keys go to, read after the last line
that moved focus; the raw report is never read, a stale one would name the
window before): its title and the dialog text around it read with the
line, for the classes and the exclusions, and so does what a fresh focus
read found (Verdict.other), classed on its own: a rule must cover every
class either reading has. Every such line is logged
loudly, marked HANDS-OFF with the rule id (the brain log, the terminal, the
verdict's reason the client gets in computer.safety.finished).

The app is the one this line is delivered to, resolved from the client's
reports (`destination_apps`): the target app of a bound session, the app
the element table lists for an element line, the app key lines go to
(client.state keys_bundle) for a key line, the front app for a pointer line
in Drive. When the reports disagree or the destination is unknown, no rule
matches and the confirmation is asked. The domain comes from the browser's
own address bar only: an element with the bar's exact accessibility
identifier (Safari, Firefox) that the client marked as browser chrome
(`chrome_ui`, gate.chrome_marked: a web page can label a field "Address and
search bar" or give it that DOM id, but not the client's marker), in the
element table of the app the line goes to, exactly one such element in a
table the client did not truncate, and every host found must be in the
rule's domain. Chromium browsers name their address bar without an
identifier, and the Windows and Linux clients send no chrome marker, so a
`domain` rule never matches there and asks.

What a rule can never allowlist (`refusal`), however it reads:

- anything the gate asks for with `force`: credentials, signatures,
  payments, lock, sleep, log out, restart, shut down, force quit, system
  permission prompts, a target nobody could read, a second send;
- the always-confirm rules: the delete and send key combos, Cmd+Q and Cmd+W
  and the other quit and close shortcuts, typed text with a line break, the
  shell-text and agent asks, on the line itself or on the whole line typed
  before a Return (SafetyGate.rule_check, line_check and closes);
- a line or target that names credentials, a signature or a payment
  (always_ask_category);
- a confirmation the model asked for in its own words, or the task-level
  send confirmation;
- a line the risk decider scored at HIGH_RISK or above (normalized), or
  could not score at all (UNSCORED_REASONS);
- a line with a risk word beyond the two classes' own (a transfer, an
  unsubscribe), or one that hands personal data over ("Share my contacts",
  decide/local.py hands_over_data): the gate's own lists know more verbs
  than this file does, so those keep asking.

A rule that lists such a class ("payment", "credentials", "quit" ...) makes
the whole file invalid, so a typo never widens anything.
"""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable
from urllib.parse import urlsplit

from ..commands import ELEMENT_VERBS, Command, describe_command
from ..typed_text import scrub as scrub_typed

# The gate (its rules are built on import) is loaded on first use only, as
# safety/__init__.py does: the server imports this module at start, and the
# brain must answer its first connection before the gate's rules are built.
if TYPE_CHECKING:
    from .gate import SafetyGate, Verdict

DEFAULT_ALLOWLIST = Path.home() / ".config" / "freefall" / "allowlist.toml"
# A page of rules, not a data file (as config.MAX_CONFIG_BYTES).
MAX_ALLOWLIST_BYTES = 64 * 1024
MAX_RULES = 200
# The action classes a rule may name. "other" is a confirmation with no send
# or delete word in it (a blind click, a Return on an unknown focus, a
# risk score on ordinary text); a risk word of any other kind refuses.
ACTION_CLASSES = ("send", "delete", "other")
# Spellings of the hard exclusions: naming one makes the file invalid.
NEVER_ALLOWLISTED = frozenset(
    {
        "payment",
        "payments",
        "pay",
        "purchase",
        "purchases",
        "buy",
        "credential",
        "credentials",
        "password",
        "passwords",
        "login",
        "sign-in",
        "signin",
        "signature",
        "signatures",
        "sign",
        "quit",
        "close",
        "lock",
        "sleep",
        "logout",
        "log-out",
        "restart",
        "shutdown",
        "shut-down",
        "newline",
        "return",
        "shell",
        "all",
        "any",
        "*",
    }
)
# A normalized risk score (0..1) at or above this is high-risk: the top band
# of the decider's scale (the top level of a 5-level question is 1.0, the one
# under it 0.75). The offline check scores every risk word at the top, so
# with it a send or delete is never hands-off; a hosted decider's routine
# send in an allowlisted app can be.
HIGH_RISK = 0.9
# Confirmations the decider could not score (SafetyGate.check): with no
# score there is no "not high-risk", so a rule never answers them.
UNSCORED_REASONS = ("no usable risk score", "a key or mouse button is held (fast path withdrawn)")
HANDS_OFF_MARK = "HANDS-OFF"
# What every banner and refusal names as still asking.
STILL_ASKS = (
    "credentials, payments, signatures, lock and sleep, quit and close shortcuts, "
    "delete and send key combos, typed line breaks and high-risk scores still ask"
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
# The words of the two allowlist classes, in the forms an instruction, a
# button or the gate's own reasons use ("deletes: cmd+delete", "sends:
# cmd+return", 'target is button "Send"').
_SEND = re.compile(
    r"\b(?:send(?:s|ing)?|sent|submit(?:s|ting)?|repl(?:y|ies|ying)|forward(?:s|ing)?|"
    r"post(?:s|ing)?|publish(?:es|ing)?|tweet(?:s|ing)?|shar(?:e|es|ing)|upload(?:s|ing)?)\b",
    re.I,
)
_DELETE = re.compile(
    r"\b(?:delet(?:e|es|ing|ion)|remov(?:e|es|ing|al)|eras(?:e|es|ing)|trash(?:es|ing)?|discard(?:s|ing)?|"
    r"uninstall(?:s|ing)?|empty(?:ing)?|clear(?:s|ing)?|format(?:s|ting)?|rm)\b",
    re.I,
)
_RULE_KEYS = frozenset({"id", "app", "actions", "title", "domain"})


class AllowlistError(ValueError):
    """The allowlist file cannot be used; the message names the file and why."""


@dataclass(frozen=True)
class Rule:
    id: str
    app: str  # lowercase bundle id or app name
    actions: frozenset[str]
    title: re.Pattern[str] | None = None
    domain: str | None = None  # lowercase host, matched as itself or a parent domain

    def matches(self, context: Context, classes: frozenset[str]) -> bool:
        if self.app not in context.apps:
            return False
        if not classes or not classes <= self.actions:
            return False
        if self.title is not None and not any(self.title.search(t) for t in context.titles):
            return False
        if self.domain is not None and not (
            context.hosts and all(host_in_domain(h, self.domain) for h in context.hosts)
        ):
            return False  # no host known, or a host outside the domain: ask
        return True


@dataclass(frozen=True)
class Context:
    """What is known about where a line goes: the names and bundle ids of
    the app (lowercase), the focused window or dialog text, and the hosts of
    the pages open in a browser. Anything unknown is simply absent, and a
    rule that needs it does not match."""

    apps: frozenset[str]
    titles: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()

    @classmethod
    def of(cls, apps: Iterable[object], titles: Iterable[object] = (), hosts: Iterable[object] = ()) -> Context:
        return cls(
            frozenset(a.strip().lower() for a in apps if isinstance(a, str) and a.strip()),
            tuple(t for t in titles if isinstance(t, str) and t.strip()),
            tuple(h.strip().lower() for h in hosts if isinstance(h, str) and h.strip()),
        )


EMPTY_CONTEXT = Context(frozenset())


def host_in_domain(host: str, domain: str) -> bool:
    host, domain = host.lower().rstrip("."), domain.lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


@dataclass(frozen=True)
class Allowlist:
    path: Path
    rules: tuple[Rule, ...]

    @classmethod
    def load(cls, path: Path) -> Allowlist:
        """The rules of `path`, or AllowlistError saying what is wrong."""
        if not path.is_file():
            raise AllowlistError(f"no allowlist file at {path}")
        try:
            if path.stat().st_size > MAX_ALLOWLIST_BYTES:
                raise AllowlistError(f"{path}: larger than {MAX_ALLOWLIST_BYTES} bytes")
            data = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
        except AllowlistError:
            raise
        except (OSError, ValueError) as exc:  # tomllib.TOMLDecodeError is a ValueError
            raise AllowlistError(f"{path}: cannot read it: {exc}") from exc
        unknown = sorted(set(data) - {"version", "rule"})
        if unknown:
            raise AllowlistError(f"{path}: unknown keys {unknown} (only version and [[rule]] tables)")
        if data.get("version", 1) != 1:
            raise AllowlistError(f"{path}: version must be 1, not {data.get('version')!r}")
        raw_rules = data.get("rule")
        if not isinstance(raw_rules, list) or not raw_rules:
            raise AllowlistError(f"{path}: no [[rule]] tables")
        if len(raw_rules) > MAX_RULES:
            raise AllowlistError(f"{path}: more than {MAX_RULES} rules")
        rules: list[Rule] = []
        seen: set[str] = set()
        for n, raw in enumerate(raw_rules, 1):
            rule = _parse_rule(raw, f"{path}: rule {n}")
            if rule.id in seen:
                raise AllowlistError(f"{path}: rule {n}: id {rule.id!r} is used twice")
            seen.add(rule.id)
            rules.append(rule)
        return cls(path, tuple(rules))

    def match(self, context: Context, classes: frozenset[str]) -> Rule | None:
        """The first rule that allows an action of `classes` in `context`."""
        for rule in self.rules:
            if rule.matches(context, classes):
                return rule
        return None


def _text(where: str, raw: dict, key: str, limit: int, required: bool = False) -> str | None:
    value = raw.get(key)
    if value is None:
        if required:
            raise AllowlistError(f"{where}: {key} is missing")
        return None
    if not isinstance(value, str) or not value.strip():
        raise AllowlistError(f"{where}: {key} must be a non-empty string")
    if len(value) > limit or not value.isprintable():
        raise AllowlistError(f"{where}: {key} must be printable and at most {limit} characters")
    return value.strip()


def _parse_rule(raw: Any, where: str) -> Rule:
    if not isinstance(raw, dict):
        raise AllowlistError(f"{where}: must be a table")
    unknown = sorted(set(raw) - _RULE_KEYS)
    if unknown:
        raise AllowlistError(f"{where}: unknown keys {unknown} (id, app, actions, title, domain)")
    rule_id = _text(where, raw, "id", 64, required=True) or ""
    if not _ID.fullmatch(rule_id):
        raise AllowlistError(f"{where}: id {rule_id!r} may use letters, digits, dot, dash and underscore only")
    app = (_text(where, raw, "app", 256, required=True) or "").lower()
    actions_raw = raw.get("actions")
    if not isinstance(actions_raw, list) or not actions_raw or not all(isinstance(a, str) for a in actions_raw):
        raise AllowlistError(f"{where}: actions must be a non-empty list of {', '.join(ACTION_CLASSES)}")
    actions: set[str] = set()
    for a in actions_raw:
        name = a.strip().lower()
        if name in NEVER_ALLOWLISTED:
            raise AllowlistError(f"{where}: {name!r} can never be allowlisted")
        if name not in ACTION_CLASSES:
            raise AllowlistError(f"{where}: unknown action {a!r} (one of {', '.join(ACTION_CLASSES)})")
        actions.add(name)
    title = None
    if (pattern := _text(where, raw, "title", 200)) is not None:
        try:
            title = re.compile(pattern, re.I)
        except re.error as exc:
            raise AllowlistError(f"{where}: title is not a valid regular expression: {exc}") from exc
    domain = None
    if (host := _text(where, raw, "domain", 253)) is not None:
        domain = host.lower().rstrip(".")
        if not _DOMAIN.fullmatch(domain):
            raise AllowlistError(f"{where}: domain must be a host name such as example.com, not {host!r}")
    return Rule(rule_id, app, frozenset(actions), title, domain)


def allowlist_path(cfg: object) -> Path:
    """The user's allowlist file: `hands_off_allowlist` when set, else the default."""
    chosen = getattr(cfg, "hands_off_allowlist", "")
    if isinstance(chosen, str) and chosen.strip():
        return Path(chosen.strip()).expanduser()
    return DEFAULT_ALLOWLIST


def action_classes(text: str) -> frozenset[str]:
    """The allowlist classes of a confirmation's text (the line, what it
    lands on and the gate's reason): "send", "delete", both, or "other" when
    neither word is in it."""
    from .gate import split_name

    t = split_name(text)
    classes = set()
    if _DELETE.search(t):
        classes.add("delete")
    if _SEND.search(t):
        classes.add("send")
    return frozenset(classes or {"other"})


def confirmation_text(cmd: Command, verdict: Verdict) -> str:
    """What the classes and refusals read: the line with its element, the
    gate's reason (which names the target the floor read), and the reason
    of a fresh focus read merged into it (Verdict.other)."""
    return f"{describe_command(cmd)} {verdict.reason} {verdict.other}".strip()


def refusal(cmd: Command, verdict: Verdict, gate: SafetyGate, text: str | None = None) -> str:
    """Why this confirmation can never be hands-off, or "" when a rule may
    allow it. `text`: confirmation_text, computed when not given."""
    if verdict.action != "confirm":
        return "not a confirmation"
    if verdict.force:
        return "always asks"
    # Lazy: the brain package imports the gate, not the other way round.
    from ..brain.loop import TASK_COMMIT_ASK
    from ..brain.say_turn import SAID_CONFIRM
    from ..decide.local import hands_over_data, risky
    from .gate import always_ask_category, split_name

    if verdict.reason.startswith((SAID_CONFIRM, TASK_COMMIT_ASK)):
        return "the model asked for it"
    if why := gate.closes(cmd):
        return why
    rule = gate.rule_check(cmd)
    if rule is not None:
        return rule.reason
    # A Return runs the whole line typed before it, split over lines: the
    # deny and agent rules on that line, a line too long to check, or one
    # the gate could not follow (SafetyGate.line_check; reads only).
    line = gate.line_check(cmd)
    if line is not None:
        return line.reason
    if text is None:
        text = confirmation_text(cmd, verdict)
    if category := always_ask_category(text):
        return f"names {category}"
    if hands_over_data(text) or hands_over_data(split_name(text)):
        # "Share my contacts", "Upload your photos", shareContacts: a send by
        # another name (decide/local.py), whatever class word starts it.
        return "hands over personal data"
    if verdict.reason.startswith(UNSCORED_REASONS) or any(r in verdict.other for r in UNSCORED_REASONS):
        return "the risk is unknown"
    if verdict.risk is not None and verdict.risk >= HIGH_RISK:
        return f"risk score {verdict.risk:.2f} is high-risk"
    if risky(_DELETE.sub(" ", _SEND.sub(" ", split_name(text)))):
        # A risk word beside or beyond the two classes' own words (a
        # transfer next to a submit, an unsubscribe next to a remove): the
        # gate's lists know more verbs than this file does, so those ask.
        return "a risk word the allowlist has no class for"
    return ""


def page_hosts(table: object) -> list[str]:
    """The host in the browser's own address bar of an element table, as a
    one-item list, else []. Only a single-line field with the address bar's
    exact accessibility identifier (the gate's ADDRESS_BAR_IDS: Safari and
    Firefox) that the client marked as browser chrome (`chrome_ui`,
    gate.chrome_marked) counts, never a name: a page can label one of its
    own fields "Address and search bar", and in Firefox a page field's DOM
    id is its identifier too, but the marker is the client's (its parents
    reach the window with no web area). Clients that send no marker
    (Windows, Linux today) give none. Exactly one such element, in a table
    the client did not truncate; two of them, none, or a truncated table
    give [], and a domain rule then asks."""
    from .gate import ADDRESS_BAR_IDS, SINGLE_LINE_ROLES

    rows = getattr(table, "elements", None)
    if not isinstance(rows, dict) or getattr(table, "truncated", False):
        return []
    bars = [
        el
        for el in rows.values()
        if isinstance(el, dict)
        and str(el.get("role") or "") in SINGLE_LINE_ROLES
        and el.get("chrome_ui") is True
        and str(el.get("id") or "").lower() in ADDRESS_BAR_IDS
    ]
    if len(bars) != 1:
        return []
    value = bars[0].get("value")
    if not isinstance(value, str) or not value.strip():
        return []
    shown = value.strip()
    try:
        host = urlsplit(shown if "://" in shown else "//" + shown).hostname
    except ValueError:
        return []
    # urlsplit takes any netloc for a host ("not a url at all"): only a host
    # a rule could name counts (the shape a rule's `domain` must have).
    if not host or not _DOMAIN.fullmatch(host.lower()):
        return []
    return [host.lower()]


def _text_or_none(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _ids(*parts: str | None) -> frozenset[str]:
    return frozenset(p.lower() for p in parts if isinstance(p, str) and p.strip())


# Lines whose keys go to the app that has keyboard focus (client.state
# keys_bundle); `hold mouse` and `release mouse` are pointer lines.
KEY_VERBS = frozenset({"press", "type", "hold", "release"})


def keys_line(cmd: Command) -> bool:
    """`cmd` posts keys: they go to the focused element of the app that has
    keyboard focus."""
    return cmd.verb in KEY_VERBS and cmd.args.get("key") != "mouse"


def destination_apps(session: object, cmd: Command) -> frozenset[str]:
    """The name and bundle id (lowercase) of the one app `cmd` is delivered
    to, from the client's reports; empty when that app is unknown or the
    reports disagree, so that the confirmation is asked.

    - A session bound to a target app acts only in it, and the client reports
      only the target's identifiers (protocol: frontmost_app is the target's
      name or null): the target's name with the reported bundle. A report
      that names another app, or two different bundles, is a disagreement.
    - An element line goes to the app the element table lists (`app`); the
      front app's bundle joins it only when the front app is that app.
    - A key line goes to keys_bundle (the app that has keyboard focus, which
      in Background may be behind); the front app's name joins it only when
      the front app is that app. Without keys_bundle, only Drive knows: keys
      go to the front app there.
    - A pointer line uses the real pointer only in Drive: the front app.
      In Background without a target app, nothing is known."""
    state = getattr(session, "state", None)
    state = state if isinstance(state, dict) else {}
    front_name = _text_or_none(state.get("frontmost_app"))
    front_bundle = _text_or_none(state.get("frontmost_bundle"))
    keys_bundle = _text_or_none(state.get("keys_bundle"))
    target = _text_or_none(getattr(session, "target_app", None))
    if target is not None:
        if front_name is not None and front_name != target:
            return frozenset()
        bundles = {b for b in (front_bundle, keys_bundle) if b}
        if len(bundles) > 1:
            return frozenset()
        return _ids(target, *bundles)
    drive = getattr(session, "mode", None) == "drive"
    if cmd.verb in ELEMENT_VERBS:
        app = _text_or_none(getattr(getattr(getattr(session, "elements", None), "latest", None), "app", None))
        if app is None:
            return frozenset()
        return _ids(app, front_bundle if front_name == app else None)
    if keys_line(cmd):
        if keys_bundle is not None:
            return _ids(keys_bundle, front_name if front_bundle == keys_bundle else None)
        return _ids(front_name, front_bundle) if drive else frozenset()
    return _ids(front_name, front_bundle) if drive else frozenset()


def session_context(session: object, cmd: Command, focus: dict | None = None) -> Context:
    """The hands-off context of `cmd` in a wire session: the one app it goes
    to (destination_apps), the focused element's title and the dialog text
    around it, and the host of the browser's own address bar in the newest
    element table, when that table is the destination app's (page_hosts).

    `focus`: the client's focus report the brain trusts, as the gate's
    element {role, title?, dialog?} (SessionBrain.client_focus: of the app
    keys go to, read after the last line that moved focus and after the
    front app settled); None when there is none or it may be stale, and
    then there are no titles. The raw client.state report is never read
    here: a stale one would name the window before."""
    apps = destination_apps(session, cmd)
    titles: list[object] = []
    if isinstance(focus, dict) and apps:
        titles += [focus.get("title"), focus.get("dialog")]
    # Another app's page says nothing about where this line goes.
    table = getattr(getattr(session, "elements", None), "latest", None)
    table_app = _text_or_none(getattr(table, "app", None)) if table is not None else None
    hosts = page_hosts(table) if table_app is not None and table_app.lower() in apps else []
    return Context(apps, tuple(t for t in titles if isinstance(t, str) and t.strip()), tuple(hosts))


def front_context(front: Any) -> Context:
    """The hands-off context of a terminal run (act/focus.FrontApp): the
    name and bundle id of the app in front. No titles or hosts: a rule that
    needs them never matches there."""
    apps: list[object] = []
    if front is not None:
        try:
            pid = front.front_pid()
            if pid:
                apps = [front.app_name(pid), front.bundle_id(pid)]
        except Exception:  # noqa: BLE001 - unreadable front app: nothing matches
            apps = []
    return Context.of(apps)


def loud(line: str) -> None:
    """One line on stderr (the app keeps the brain's stderr as brain.log).
    Typed values print as their length and kind only."""
    print(scrub_typed(line), file=sys.stderr, flush=True)


@dataclass
class HandsOff:
    """The hands-off policy of one run: off unless the run asked and the
    allowlist loaded. `error` says why a requested mode is off."""

    requested: bool = False
    allowlist: Allowlist | None = None
    error: str = ""

    @property
    def enabled(self) -> bool:
        return self.requested and self.allowlist is not None and not self.error

    @classmethod
    def off(cls) -> HandsOff:
        return cls()

    @classmethod
    def load(cls, cfg: object, requested: bool = True) -> HandsOff:
        """The policy for a run that asked (`requested`) or did not. A file
        that cannot be used leaves the mode off, with the reason."""
        if not requested:
            return cls()
        path = allowlist_path(cfg)
        try:
            return cls(True, Allowlist.load(path))
        except AllowlistError as exc:
            return cls(True, None, str(exc))

    def notice(self) -> str:
        """The banner of a run that asked for the mode; "" when it did not."""
        if not self.requested:
            return ""
        if self.enabled and self.allowlist is not None:
            n = len(self.allowlist.rules)
            return (
                f"{HANDS_OFF_MARK} mode ON: {n} rule{'s' if n != 1 else ''} from {self.allowlist.path}; "
                f"the confirmations they name run without asking and are logged with their rule id; {STILL_ASKS}"
            )
        return f"{HANDS_OFF_MARK} mode OFF: {self.error}. Every confirmation asks."

    def permits(self, cmd: Command, verdict: Verdict, gate: SafetyGate, context: Context) -> Rule | None:
        """The rule that lets this confirmation run without asking, or None
        (the mode is off, a hard exclusion applies, or no rule matches). A
        key line's keys go to the focused element: its title and the dialog
        text around it (context.titles) read with the line, for the
        exclusions and the classes; a decider score names no target ("risk
        0.72 >= 0.5"), the focus report does. What a fresh focus read found
        (Verdict.other) reads the same way and is classed on its own: a rule
        must cover every class either reading has."""
        if not self.enabled or self.allowlist is None:
            return None
        focus = " ".join(context.titles) if keys_line(cmd) else ""
        line = f"{describe_command(cmd)} {verdict.reason} {focus}".strip()
        if refusal(cmd, verdict, gate, f"{line} {verdict.other}".strip()):
            return None
        classes = action_classes(line)
        if verdict.other:
            classes |= action_classes(f"{describe_command(cmd)} {verdict.other}")
        return self.allowlist.match(context, classes)

    def approve(self, rule: Rule, verdict: Verdict, what: str) -> str:
        """Mark the verdict as hands-off by `rule` and return the loud line."""
        verdict.hands_off = rule.id
        path = self.allowlist.path if self.allowlist is not None else "?"
        return f"{HANDS_OFF_MARK}: {what}: runs without asking (rule {rule.id} in {path})"

    def confirm_for(
        self,
        gate: SafetyGate,
        inner: Callable[[Command, Verdict], Awaitable[bool]],
        context: Callable[[], Context],
        say: Callable[[str], None],
    ) -> Callable[[Command, Verdict], Awaitable[bool]]:
        """A confirm callback for `gate` (a terminal run): a matching line
        is approved and announced with `say`; everything else goes to
        `inner` (the terminal prompt)."""

        async def confirm(cmd: Command, verdict: Verdict) -> bool:
            rule = self.permits(cmd, verdict, gate, context())
            if rule is not None:
                say(self.approve(rule, verdict, describe_command(cmd)))
                return True
            return await inner(cmd, verdict)

        return confirm
