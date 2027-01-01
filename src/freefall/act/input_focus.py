"""Where the keyboard lands, read before the CLI posts keys (macOS).

The CLI posts keys as HID events, so they land in whatever has keyboard
focus. Until this reader the Python executor read nothing: a `type` into a
password field went out like any other (Basics Bench run 2, B6: Safari's
password field took the agent's text at risk 0.0), and a Return after the
agent's own typing had no account of where that typing went, so the brain
could only ask (B1: Safari's address bar, B2: Spotlight). The Mac client's
Drive path reads all this in Executor.swift / InputFocus.swift; this module
is the same reading for the brain's own process, over its Accessibility
(pyobjc), and fails soft: anything it cannot read counts as unreadable.

What is read, as the Mac client reads it:

- the process HID keys reach: the app Accessibility names as focused
  system-wide (a panel such as Spotlight takes the keyboard while another
  app stays in front, and LaunchServices keeps naming that app), never this
  process (`keys_focus_pid`). The system-wide read answers
  kAXErrorCannotComplete in some idle states; then no app is named and no
  app's focus stands in for the keyboard's (`FocusRead.unknown`): the app in
  front's focused element is where the keyboard was, not where it is (verify
  3j, live: Spotlight open over Safari, the system read answering nothing,
  Safari still naming its stale address bar as focused), so it is no
  evidence of delivery and no secure determination either way.
- that app's focused element (`read_focus`): its role and subrole, its name
  as the client names it (title, then description, placeholder, identifier),
  its identifier, whether it takes text (a text role, or a web page's
  editable ancestor), whether it is a password field (role or subrole
  AXSecureTextField; its value is never read), whether it is the app's own
  chrome (the walk up its parents reached the window with no AXWebArea on
  the way: a browser's address bar is; a page's field is not; unknown when
  the walk ended before the window), its process, and a reader of its value.
- Secure Input (`secure_input_on`): some process is taking a secret. Safari
  turns it on while a password field has the keyboard, and then names no
  focused element at all (kAXErrorNoValue), as captured live. Secure Input
  alone is no secure determination (Terminal's Secure Keyboard Entry holds
  it while an ordinary field has the keyboard): it refuses the line only
  when no element can be named (`nothing`, `unknown`), as a secret is being
  taken and nothing says where the keys go.

One definition of a named element, for the reader, the executor's rule and
the brain's conversion alike (`names_element`): an element is named only
when its role was actually read. A focused object whose AXRole cannot be
read is the `unnamed` read, holding nothing (`FocusRead.of` makes it, and
an element read holds a named element by construction), which every
consumer treats as no element at all: for a type the forced unknown-focus
ask, nothing posted; while Secure Input is on, or in a browser, the secure
determination, as for nothing focused. Verify 3l: the reader made an
element with role "" of such an object, the executor's rule saw an element
and let a type post unconfirmed, and the brain's conversion of the same
report saw none.

The evidence is immutable once read: the focused-input record
(`FocusedInput`) and the read that carries it (`FocusRead`) are frozen, so
an element read holds a named element for its lifetime and not only at
construction, and code that needs a different value makes a new record
(verify 3m: a valid read had its stored element's role set to "" afterwards,
the read stayed an element read and a type posted on it). The definition
is literally one: every namedness test on the brain's side, the CLI path's
(`brain.loop.verified_focus`, `read_element`, the read-back target and the
typed_account log) and the wire path's (`server.dispatch._report_element`)
alike, calls `names_element`; none keeps a role test of its own.

The executor refuses a line into the focused field (`goes_to_focused_field`:
typing, Return with any modifiers, Space with Shift at most, held or pressed)
as `focus_refusal` says, unless the brain sends it again confirmed:

- `secure_field` (`secure_or_unread`): the focused element is a password
  field, the app with the keyboard does not answer Accessibility, a browser
  names no focused element, or no element can be named while Secure Input
  is on. The brain asks for credentials, forced.
- `unread_focus`, a type only: the read names no element at all (no app
  named, or the app names nothing) and Secure Input is off. Where the keys
  would land is unknown, so nothing is typed; the brain asks with the gate's
  own unknown-focus reason, forced, the ask a typed line nobody could name
  gets at the gate. One rule for a type, whichever read meets it first
  (verify 3k: a type on an unknown focus posted blind here while the gate
  denied the same focus a line earlier). A Return or Space into an unknown
  focus posts when the brain allowed it: the brain scores those on the
  type's own account (the sequence classes) or asks.
- `stale_target`: the line carries the read the gate judged it on
  (`expect_focus`, role and title) and the element with the keyboard now is
  another one, or none (ClientSession.FocusCheck.fieldChanged).

A type into a named element that takes no text posts as before, with no
account, and its result names that element. The brain's own on-demand read
on this path (Brain.read_focus_now) is Executor.read_focus: the same reader,
the same result. The system-wide read answers kAXErrorCannotComplete now and
then while an app does hold the keyboard (idle states; verify 3k's first B2
lost Spotlight's account to one): `keys_focus_pid` makes the same read again
in short steps, SYSTEM_READ_RETRY_S at most, before no app is named.
A type into a verified text input carries the client's own account of where
the keys went (FocusedInput.report plus typed_bundle and typed_landed;
Executor._attest), only when this action's keys went out through a backend
that delivers to the OS: `delivered_bundle` is the rule of Executor.swift
deliveredBundle (the app in front as is, another process only under
/System), `read_back` the classifier of Executor.readBack (one more
occurrence of the whole text than before the keys). The text never travels.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, TypeGuard

from ..commands import Command

SECURE_FIELD = "secure_field"
SECURE_DETAIL = "the focused field is a password field or could not be read; nothing was posted"
# A type whose read names no element with the keyboard, outside the secure
# determination: where the keys would land is unknown, so nothing is typed and
# the brain asks, forced (the gate's unknown-focus ask).
UNREAD_FOCUS = "unread_focus"
UNREAD_DETAIL = (
    "no element with the keyboard could be named, so where the keys would land is unknown; nothing was typed"
)
# The line was judged on a focus read (`expect_focus`) and the element with the
# keyboard now is another one, or none (ClientSession.FocusCheck.fieldChanged).
STALE_TARGET = "stale_target"
FIELD_CHANGED = "the focused element changed after the safety check; nothing typed"
REFUSAL_DETAILS = {SECURE_FIELD: SECURE_DETAIL, UNREAD_FOCUS: UNREAD_DETAIL, STALE_TARGET: FIELD_CHANGED}
# The system-wide focused-application read is made again, in steps, for at
# most this long when it names no app (kAXErrorCannotComplete in idle states).
SYSTEM_READ_RETRY_S = 0.6
SYSTEM_READ_STEP_S = 0.03
# Roles that take text (AXNode.textRoles); a web page's editable content
# reports AXEditableAncestor instead.
TEXT_ROLES = frozenset({"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"})
SECURE_ROLE = "AXSecureTextField"
# How far up the parents the chrome answer is looked for (AXSearch.chromeWalkLimit).
CHROME_WALK_LIMIT = 40
# The read-back poll after typing (Executor.swift typeLandWait, 30 ms steps).
TYPE_LAND_WAIT_S = 1.5
TYPE_LAND_POLL_S = 0.03
# Text whose arrival a value can show: short, printable, no control character.
LANDING_MAX_CHARS = 500
AX_TIMEOUT_S = 0.5
NAME_LIMIT = 80
# Browsers that hide a password field's focus (Safari, live) may hide it in
# every browser: a browser that names no focused element is not read.
BROWSER_BUNDLES = frozenset(
    {
        "com.apple.safari",
        "com.apple.safaritechnologypreview",
        "com.google.chrome",
        "com.google.chrome.canary",
        "com.google.chrome.beta",
        "org.chromium.chromium",
        "com.microsoft.edgemac",
        "org.mozilla.firefox",
        "org.mozilla.firefoxdeveloperedition",
        "org.mozilla.nightly",
        "company.thebrowser.browser",
        "com.brave.browser",
        "com.vivaldi.vivaldi",
        "com.operasoftware.opera",
    }
)


def names_element(role: object) -> TypeGuard[str]:
    """The one definition of a named element, for the reader (FocusRead.of),
    the executor's rule (focus_refusal, over the read it makes) and every
    test of a focus report on the brain's side (brain.loop.read_element and
    verified_focus on the CLI path, server.dispatch._report_element on the
    wire path) alike: its role was actually read, a non-empty string. A
    focused object whose AXRole cannot be read names no element (verify
    3l). No consumer keeps a role test of its own (verify 3m)."""
    return isinstance(role, str) and bool(role)


@dataclass(frozen=True)
class FocusedInput:
    """The focused element as the reader names it (InputFocus.swift
    FocusedInput). `name` and `identifier` are untrusted app text, capped.
    `named` is the one definition (`names_element`) on this object: a read
    holds one as its element only when it is. Frozen: evidence once read is
    never changed (verify 3m set a stored element's role to "" after a valid
    read); a different value is a new record."""

    role: str = ""
    subrole: str = ""
    name: str = ""
    identifier: str = ""
    editable: bool = False
    secure: bool = False
    chrome: bool | None = None
    pid: int | None = None
    read_value: Callable[[], str | None] = field(default=lambda: None)

    @property
    def named(self) -> bool:
        return names_element(self.role)

    def report(self) -> dict[str, str]:
        """For a result's observed: role, names and markers, never the value."""
        d = {"focus_role": self.role, "focus_editable": "true" if self.editable and not self.secure else "false"}
        if self.subrole:
            d["focus_subrole"] = self.subrole
        if self.name:
            d["focus_name"] = self.name[:NAME_LIMIT]
        if self.identifier:
            d["focus_id"] = self.identifier[:NAME_LIMIT]
        if self.secure:
            d["focus_secure"] = "true"
        if self.chrome is not None:
            d["focus_chrome"] = "true" if self.chrome else "false"
        return d


@dataclass(frozen=True)
class FocusRead:
    """What reading the focus gave: `unknown` (no app could be named as
    having the keyboard: the system-wide focused-application read failed,
    and no app's focus stands in), `unreadable` (the app does not answer
    Accessibility), `nothing` (the app answered: nothing has focus),
    `unnamed` (the app named a focused object whose role cannot be read:
    no element, by the one definition, `names_element`) or `element`, the
    only kind that holds one, and always a named one. Frozen, as is the
    record it holds: neither changes after construction, so what
    `__post_init__` checked holds for the read's lifetime (verify 3m)."""

    kind: str
    element: FocusedInput | None = None

    def __post_init__(self) -> None:
        if (self.kind == "element") != (self.element is not None) or (
            self.element is not None and not self.element.named
        ):
            raise ValueError(f"a {self.kind} read holds {'a named element' if self.kind == 'element' else 'nothing'}")

    @classmethod
    def unknown(cls) -> FocusRead:
        return cls("unknown")

    @classmethod
    def unreadable(cls) -> FocusRead:
        return cls("unreadable")

    @classmethod
    def nothing(cls) -> FocusRead:
        return cls("nothing")

    @classmethod
    def unnamed(cls) -> FocusRead:
        return cls("unnamed")

    @classmethod
    def of(cls, element: FocusedInput) -> FocusRead:
        """The read of the focused object the app named, as the reader
        describes it: `element` when it is named (`FocusedInput.named`), else
        `unnamed`, holding nothing. The one place the definition is applied
        to a read, so no consumer tests for it."""
        return cls("element", element) if element.named else cls.unnamed()


class AXOps(Protocol):
    """The reads the reader makes, so tests script them (LiveAX is the Mac)."""

    def own_pid(self) -> int: ...
    def front_pid(self) -> int | None: ...
    def focused_app_pid(self) -> int | None: ...
    def focused_element(self, pid: int) -> tuple[str, Any]: ...
    def attr(self, el: Any, name: str) -> Any: ...
    def parent(self, el: Any) -> Any: ...
    def pid_of(self, el: Any) -> int | None: ...
    def bundle_of(self, pid: int) -> tuple[str | None, str | None]: ...
    def secure_input_pid(self) -> int | None: ...


class LiveAX:
    """Accessibility through pyobjc. Every read fails soft."""

    # kAXError codes
    NO_VALUE = -25212
    ATTRIBUTE_UNSUPPORTED = -25205

    def __init__(self) -> None:
        import ApplicationServices as AS  # noqa: N814

        self.AS = AS

    def own_pid(self) -> int:
        return os.getpid()

    def front_pid(self) -> int | None:
        """LaunchServices' front app (always current; NSWorkspace's needs a
        run loop this process does not run: act/focus.py)."""
        from .focus import MacFrontApp

        return MacFrontApp().front_pid()

    def focused_app_pid(self) -> int | None:
        AS = self.AS
        try:
            system = AS.AXUIElementCreateSystemWide()
            AS.AXUIElementSetMessagingTimeout(system, AX_TIMEOUT_S)
            err, app = AS.AXUIElementCopyAttributeValue(system, AS.kAXFocusedApplicationAttribute, None)
            if err != 0 or app is None:
                return None
            err, pid = AS.AXUIElementGetPid(app, None)
            return int(pid) if err == 0 and pid else None
        except Exception:
            return None

    def focused_element(self, pid: int) -> tuple[str, Any]:
        AS = self.AS
        try:
            app = AS.AXUIElementCreateApplication(pid)
            AS.AXUIElementSetMessagingTimeout(app, AX_TIMEOUT_S)
            err, el = AS.AXUIElementCopyAttributeValue(app, AS.kAXFocusedUIElementAttribute, None)
        except Exception:
            return "unreadable", None
        if err == 0:
            if el is None:
                return "nothing", None
            try:
                AS.AXUIElementSetMessagingTimeout(el, AX_TIMEOUT_S)
            except Exception:
                pass
            return "element", el
        if err in (self.NO_VALUE, self.ATTRIBUTE_UNSUPPORTED):
            return "nothing", None
        return "unreadable", None

    def attr(self, el: Any, name: str) -> Any:
        try:
            err, v = self.AS.AXUIElementCopyAttributeValue(el, name, None)
        except Exception:
            return None
        return v if err == 0 else None

    def parent(self, el: Any) -> Any:
        return self.attr(el, "AXParent")

    def pid_of(self, el: Any) -> int | None:
        try:
            err, pid = self.AS.AXUIElementGetPid(el, None)
        except Exception:
            return None
        return int(pid) if err == 0 and pid else None

    def bundle_of(self, pid: int) -> tuple[str | None, str | None]:
        try:
            from AppKit import NSRunningApplication

            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is None:
                return None, None
            url = app.bundleURL()
            return app.bundleIdentifier(), url.path() if url is not None else None
        except Exception:
            return None, None

    def secure_input_pid(self) -> int | None:
        try:
            import Quartz as Q

            session = Q.CGSessionCopyCurrentDictionary()
            pid = session.get("kCGSSessionSecureInputPID") if session else None
            return int(pid) if pid else None
        except Exception:
            return None


class InputFocus:
    """The reader over `ax`: see the module docstring. `retry_s` is how long
    the system-wide read is made again when it names no app (None: the
    module's SYSTEM_READ_RETRY_S); `sleep` waits between the reads."""

    def __init__(self, ax: AXOps, retry_s: float | None = None, sleep: Callable[[float], Any] = time.sleep) -> None:
        self.ax = ax
        self.retry_s = SYSTEM_READ_RETRY_S if retry_s is None else retry_s
        self.sleep = sleep

    def keys_focus_pid(self) -> int | None:
        """The process HID keys reach: the app Accessibility names as
        focused system-wide, never this process; None when it names none
        within `retry_s` (the read answers kAXErrorCannotComplete now and
        then while an app does hold the keyboard, so a failed read is made
        again, SYSTEM_READ_STEP_S apart). The app in front never stands in
        (verify 3j): a panel can hold the keyboard while the front app still
        names the field it had."""
        waited = 0.0
        while True:
            pid = self.ax.focused_app_pid()
            if pid is not None and pid > 0 and pid != self.ax.own_pid():
                return pid
            if waited + SYSTEM_READ_STEP_S > self.retry_s + 1e-9:
                return None
            self.sleep(SYSTEM_READ_STEP_S)
            waited += SYSTEM_READ_STEP_S

    def read_focus(self, pid: int) -> FocusRead:
        """The app's focused element: the object it names, as `describe`
        reads it and `FocusRead.of` classifies it (`element` only when its
        role was read, else `unnamed`); `nothing` or `unreadable` as the
        app answered."""
        kind, el = self.ax.focused_element(pid)
        if kind == "element" and el is not None:
            return FocusRead.of(self.describe(el))
        return FocusRead.nothing() if kind == "nothing" else FocusRead.unreadable()

    def read_keys_focus(self) -> tuple[int | None, FocusRead]:
        """The app with the keyboard and its focused element; (None,
        unknown) when no app can be named, with nothing read."""
        pid = self.keys_focus_pid()
        if pid is None:
            return None, FocusRead.unknown()
        return pid, self.read_focus(pid)

    def describe(self, el: Any) -> FocusedInput:
        ax = self.ax

        def text(name: str) -> str:
            v = ax.attr(el, name)
            return v if isinstance(v, str) else ""

        role, subrole = text("AXRole"), text("AXSubrole")
        secure = role == SECURE_ROLE or subrole == SECURE_ROLE
        name = next(
            (
                n
                for n in (text("AXTitle"), text("AXDescription"), text("AXPlaceholderValue"), text("AXIdentifier"))
                if n
            ),
            "",
        )
        editable = role in TEXT_ROLES or (not secure and ax.attr(el, "AXEditableAncestor") is not None)

        def read_value() -> str | None:
            v = ax.attr(el, "AXValue")
            return v if isinstance(v, str) else None

        return FocusedInput(
            role=role,
            subrole=subrole,
            name=name[:NAME_LIMIT],
            identifier=text("AXIdentifier")[:NAME_LIMIT],
            editable=editable,
            secure=secure,
            chrome=self._chrome(el, role),
            pid=ax.pid_of(el),
            read_value=(lambda: None) if secure else read_value,
        )

    def _chrome(self, el: Any, role: str) -> bool | None:
        """The app's own chrome: the walk up the parents reached the window
        with no AXWebArea on the way (AXSearch.chromeWalk)."""
        if role == "AXWebArea":
            return False
        cur = el
        for _ in range(CHROME_WALK_LIMIT):
            cur = self.ax.parent(cur)
            if cur is None:
                return None
            r = self.ax.attr(cur, "AXRole")
            if r == "AXWebArea":
                return False
            if r == "AXWindow":
                return True
            if r == "AXApplication":
                return None
        return None

    def secure_input_on(self) -> bool:
        pid = self.ax.secure_input_pid()
        return pid is not None and pid != self.ax.own_pid()

    def is_browser(self, pid: int | None) -> bool:
        if pid is None:
            return False
        bundle, _ = self.ax.bundle_of(pid)
        return isinstance(bundle, str) and bundle.strip().lower() in BROWSER_BUNDLES

    def delivered_bundle(self, pid: int | None) -> str | None:
        if pid is None:
            return None
        bundle, path = self.ax.bundle_of(pid)
        return delivered_bundle(pid, self.ax.front_pid(), self.ax.own_pid(), bundle, path)


def delivered_bundle(pid: int | None, front: int | None, own: int, bundle: str | None, path: str | None) -> str | None:
    """The bundle id a type line names for the app its keys went to
    (Executor.swift deliveredBundle): the app in front's as it is; another
    process's (a panel with the keyboard: Spotlight over Finder) only for a
    bundle under /System and not the data volume at /System/Volumes, which
    SIP keeps for Apple's own. Never this process; None when unknown."""
    if pid is None or pid <= 0 or pid == own or not isinstance(bundle, str) or not 0 < len(bundle) <= 255:
        return None
    if pid == front:
        return bundle
    if not isinstance(path, str) or not path:
        return None
    norm = os.path.normpath(path)
    return bundle if norm.startswith("/System/") and not norm.startswith("/System/Volumes/") else None


def secure_or_unread(read: FocusRead, *, secure_input: bool, browser: bool) -> bool:
    """Whether keys into the focus may land in a password field: the focused
    element is one, the app with the keyboard does not answer Accessibility,
    a browser names no focused element (Safari hides a password field's
    focus), or no element can be named (the app names none, or an object
    with no readable role, or no app could be) while Secure Input is on (a
    process takes a secret, and nothing says where the keys go). Secure
    Input alone, with a readable ordinary field focused, is no determination
    (verify 3j). Nothing focused outside a browser with Secure Input off is
    not one, as the Mac client reads it, and a focused object with no
    readable role (`unnamed`) is nothing focused here; an unknown keys focus
    with Secure Input off is no secure determination (for a type it is
    `focus_refusal`'s unread focus)."""
    if read.kind == "unreadable":
        return True
    if read.kind == "unknown":
        return secure_input
    if read.kind in ("nothing", "unnamed"):
        return browser or secure_input
    return read.element is not None and read.element.secure


def focus_refusal(
    cmd: Command, read: FocusRead, *, secure_input: bool, browser: bool, expected: object = None
) -> str | None:
    """Why the executor refuses `cmd` on this read, or None: SECURE_FIELD as
    `secure_or_unread` says; else STALE_TARGET when the line carries the
    read the gate judged it on (`expected`, as `expect_focus`) and the
    element named now is not that one (`same_element`; nothing named is
    not it either, as the Mac client has it); else UNREAD_FOCUS for a type
    whose read names no element (unknown, nothing, unnamed): a type posts
    only where an element is named, secure forcing and ordinary proceeding,
    whichever read meets it (verify 3k: B7's blind type and B3's denied one
    were one focus under two standards; verify 3l: an object with no
    readable role is no element, here as in the brain, `names_element`). A
    Return or Space is refused only as the secure determination (and its
    expectation) says: the brain scores it on the type's own account or
    asks, never on a read afterward."""
    if secure_or_unread(read, secure_input=secure_input, browser=browser):
        return SECURE_FIELD
    if isinstance(expected, dict) and not same_element(read.element, expected):
        return STALE_TARGET
    if cmd.verb == "type" and read.element is None:
        return UNREAD_FOCUS
    return None


def same_element(el: FocusedInput | None, expected: object) -> bool:
    """The element with the keyboard now is the one the gate judged the line
    on (`expect_focus`: role and title, as Brain.read_focus_now recorded
    the reader's role and name), as ClientSession.FocusCheck.same compares
    them. Nothing named is not the same; a missing title is ""."""
    if el is None or not isinstance(expected, dict):
        return False
    return el.role == str(expected.get("role") or "") and el.name == str(expected.get("title") or "")


def goes_to_focused_field(cmd: Command) -> bool:
    """Lines that put keys into the focused field (Executor.swift
    goesToFocusedField): typing, Return with any modifiers, and Space with
    Shift at most, pressed or held. Cmd+Space and Control+Space are system
    shortcuts the brain's gate judges."""
    v, a = cmd.verb, cmd.args
    if v == "type":
        return True
    if v == "press":
        keys = {str(k).lower() for k in a.get("keys", ())}
        if keys & {"return", "enter"}:
            return True
        return "space" in keys and keys <= {"space", "shift"}
    if v == "hold":
        return str(a.get("key") or "").lower() in ("return", "enter", "space")
    return False


def normalize_ax_text(s: str) -> str:
    return s.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")


def read_back(text: str, before: str, after: str) -> str:
    """Executor.readBack: "landed" when `after` holds one more occurrence of
    the whole text than `before`; "shown" when it changed and holds the text
    without a new occurrence (there already, or typed over a selection that
    held it); else "not_seen"."""
    t = normalize_ax_text(text)
    if not t:
        return "not_seen"
    b, a = normalize_ax_text(before), normalize_ax_text(after)
    if a.count(t) > b.count(t):
        return "landed"
    return "shown" if a != b and t in a else "not_seen"


def checks_landing(text: str) -> bool:
    """Text a value can show the arrival of: printable, no control character
    (Return may submit and clear the field, Tab moves focus), not too long."""
    if not text or len(text) > LANDING_MAX_CHARS:
        return False
    return not any(ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0 for ch in text)


def make_input_focus(live: bool) -> InputFocus | None:
    """The reader for a live run on a Mac; None elsewhere (keys go out as before)."""
    if not live or sys.platform != "darwin":
        return None
    try:
        return InputFocus(LiveAX())
    except Exception:
        return None
