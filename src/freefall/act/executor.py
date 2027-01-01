"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""

from __future__ import annotations

import asyncio
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .input_focus import (
    REFUSAL_DETAILS,
    TYPE_LAND_POLL_S,
    TYPE_LAND_WAIT_S,
    FocusedInput,
    checks_landing,
    focus_refusal,
    goes_to_focused_field,
    read_back,
)
from .mapping import Mapping

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}


def type_refusal(n: int, limit: int) -> str | None:
    """Why a type line of `n` characters is refused where one line types at
    most `limit`, else None."""
    if n <= limit:
        return None
    return (
        f"type of {n} characters refused: this computer types at most {limit} characters in one "
        f"type line. Nothing was typed. Split the text into type lines of at most {limit} characters each."
    )


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    # A remote client's own clock when it posted the input (its ack's `at`),
    # comparable with frames' `captured`; None for local input.
    posted_client_t: float | None = None
    injected: bool = False
    error: str | None = None
    # The input went out but its effect could not be confirmed or ruled out
    # (a remote client's ack with observed.confirm "unconfirmed"): neither ok
    # nor failed, so the planner checks the screen instead of repeating it.
    unconfirmed: bool = False
    opened_app: str | None = None
    # A remote client's AX read-back for the line (its ack's "observed"):
    # untrusted app text, read only by the safety gate and the brain.
    observed: dict | None = None
    # What an `open` opened, as the client reports it: app | folder | url | draft.
    opened_kind: str | None = None
    # How a remote client acted (its observed.via: pid-events, ax-press, ...).
    via: str | None = None
    # A type line the client sent but could not read back to show the text
    # arrived (observed.verified false): its observed.unverified code. Never
    # proof that the text is there (public #3454).
    unverified: str | None = None
    # The text the agent's own copy chord put on the clipboard, as the client
    # reported it (capped at MAX_COPIED_CHARS). Kept out of `observed`, which
    # test traces log; read only by the written done check (done_proof).
    copied_text: str | None = None
    # A remote client's refusal: its observed.detail, at most 200 characters
    # (untrusted text, read only by the brain to tell refusals apart).
    refusal_detail: str | None = None


MAX_COPIED_CHARS = 500


def take_copied_text(verb: str, observed: Any) -> str | None:
    """Takes the copied clipboard text out of a client's observed fields
    (it is never kept there: test traces log them) and returns it, capped at
    MAX_COPIED_CHARS, for a press line; anything else gives None."""
    copied = observed.pop("copied_text", None) if isinstance(observed, dict) else None
    if verb != "press" or not isinstance(copied, str) or not copied.strip():
        return None
    return copied[:MAX_COPIED_CHARS]


@dataclass(frozen=True)
class _Typing:
    """A type line's verified input, read right before its keys go out.
    Frozen with the record it carries (input_focus.FocusedInput): evidence
    once read is never changed."""

    element: FocusedInput
    before: str | None  # the value before the keys; None: not read (no verdict)
    bundle: str | None  # typed_bundle


class Executor:
    def __init__(
        self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False, focus=None
    ):
        self.backend = backend
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        # The keyboard focus reader (act/input_focus.py InputFocus) of a live
        # run on a Mac; None: keys go out unread, as before it.
        self.focus = focus
        self.type_land_wait = TYPE_LAND_WAIT_S
        self.user_event_count: Callable[[], int] | None = None
        self.held = HeldState()
        # Where the last posted pointer event went, and where the held mouse
        # button went down: release_all lets go there.
        self.pointer: tuple[float, float] | None = None
        self.pressed_at: tuple[float, float] | None = None

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in ELEMENT_VERBS:
            # Only a client that sent the element table can act on its ids.
            res.error = "element commands need a client with an element table"
            return res
        if cmd.verb == "open" and self.live:
            # Opening apps and folders is done by the Freefall app client.
            res.error = "open needs the Freefall app client"
            return res
        if cmd.verb == "copy" and self.live:
            res.error = "copy needs the Freefall app client"
            return res
        if cmd.verb not in INPUT_VERBS:
            res.posted_t = self.clock.now()
            return res
        limit = getattr(self.backend, "max_type_chars", None)
        if cmd.verb == "type" and limit is not None:
            # A backend that types one character at a time (Windows, public
            # #1260) takes at most `limit` per line, as the Windows client.
            # The brain refuses such a line first (Brain.refuses) and goes on;
            # this is the backstop for any other caller.
            res.error = type_refusal(len(cmd.args.get("text", "")), limit)
            if res.error:
                return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            res.events = plan_events(cmd, mapping, deepcopy(self.held))
        except Exception as exc:
            res.error = str(exc)
            return res
        typing, landed_on = None, None
        if self.live and self.focus is not None and goes_to_focused_field(cmd) and not cmd.args.get("confirmed"):
            # Keys land in whatever has keyboard focus: never in a password
            # field, where it cannot be read, or (a type) where no element is
            # named, without the user's yes on this line (the brain asks and
            # sends it again confirmed); never into another element than the
            # one the gate judged the line on.
            refusal, typing, landed_on = self._focus_check(cmd)
            if refusal:
                res.error = refusal
                res.refusal_detail = REFUSAL_DETAILS[refusal]
                res.events = []
                return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        if res.error is None and self._delivered(res):
            if typing is not None:
                res.observed = await self._attest(cmd.args.get("text", ""), typing)
            elif landed_on is not None:
                res.observed = landed_on  # the named element the keys landed on; no account
        return res

    def _delivered(self, res: ExecResult) -> bool:
        """This action's keys went out to the OS: every event of the line was
        posted (no stop, no interruption: `res.error` is None) through a
        backend that delivers its events (`delivers_input`: QuartzBackend,
        WindowsBackend; a dry run or a guide records them and delivers
        nothing), and a key was among them. Only then is there an account of
        where they went (verify 3j): a field's value changing while nothing
        was posted is no delivery."""
        if not getattr(self.backend, "delivers_input", False):
            return False
        return any(ev.kind in ("unicode", "key_down") for ev in res.events)

    def _focus_check(self, cmd: Command) -> tuple[str | None, _Typing | None, dict[str, str] | None]:
        """What the read before the keys go out says of `cmd`: the refusal
        (input_focus.focus_refusal: a password field, a focus that cannot be
        read, a browser naming none, no element named under Secure Input, the
        line carrying the read the gate judged it on while another element
        or none has the keyboard now, or a type with no element named at
        all), else for a type into a verified text input what its account is
        read on, else for a type into a named element that takes no text
        that element's report (no account)."""
        pid, read = self.focus.read_keys_focus()
        refusal = focus_refusal(
            cmd,
            read,
            secure_input=self.focus.secure_input_on(),
            browser=self.focus.is_browser(pid),
            expected=cmd.args.get("expect_focus"),
        )
        if refusal:
            return refusal, None, None
        el = read.element
        if cmd.verb != "type" or el is None:
            return None, None, None  # no input verified: typed as before, with no account
        if not el.editable:
            return None, None, self._named(el, pid)
        text = cmd.args.get("text", "")
        before = el.read_value() if checks_landing(text) else None
        return None, _Typing(el, before, self.focus.delivered_bundle(el.pid if el.pid is not None else pid)), None

    def _named(self, el: FocusedInput, pid: int | None) -> dict[str, str]:
        """An element as the reader names it, in the shape of a type line's
        account without focus_verified or typed_landed (FocusedInput.report
        plus typed_bundle). Never a value."""
        observed = el.report()
        bundle = self.focus.delivered_bundle(el.pid if el.pid is not None else pid)
        if bundle:
            observed["typed_bundle"] = bundle
        return observed

    def read_focus(self) -> tuple[str, dict[str, str] | None] | None:
        """The brain's on-demand read on this path (Brain.read_focus_now),
        the same reader that reads before the keys go out: the read's kind
        (element, nothing, unnamed, unknown, unreadable) and, for an element,
        its report as `_named` shapes it, a password field included (marked
        focus_secure, its value never read); the kind alone when no element
        is named (input_focus.names_element: a focused object whose role
        cannot be read is `unnamed`, no element). None without a reader or
        in a dry run."""
        if self.focus is None or not self.live:
            return None
        pid, read = self.focus.read_keys_focus()
        el = read.element
        return read.kind, (self._named(el, pid) if el is not None else None)

    def field_with_keys(self) -> dict[str, str] | None:
        """The field that has the keyboard now (read_focus), for the brain's
        confirming read at a Return after a pass-through line, which checks
        that the field the type's account named still has the keys
        (Brain._same_field_now). None when no element can be named."""
        got = self.read_focus()
        return got[1] if got is not None else None

    async def _attest(self, text: str, typing: _Typing) -> dict[str, str]:
        """The client's own account of where a type line's keys went
        (Executor.swift Drive type path), once they went out (`_delivered`):
        the verified input's report, typed_bundle, and typed_landed from
        polling the same element's value (landed once any read shows one
        more occurrence of the whole text; "false" when read back without
        one; absent when never read back or not read before). Never the
        text."""
        observed = typing.element.report()
        observed["focus_verified"] = "true"
        if typing.bundle:
            observed["typed_bundle"] = typing.bundle
        if typing.before is None:
            return observed
        polls = max(1, round(self.type_land_wait / TYPE_LAND_POLL_S))
        readable = False
        for i in range(polls):
            after = typing.element.read_value()
            if after is not None:
                readable = True
                if read_back(text, typing.before, after) == "landed":
                    observed["typed_landed"] = "true"
                    return observed
            if i < polls - 1:
                await asyncio.sleep(TYPE_LAND_POLL_S)
        if readable:
            observed["typed_landed"] = "false"
        return observed

    async def _post_events(self, res: ExecResult) -> None:
        if sys.platform == "win32" and res.command.verb in {"press", "hold"} and not self.killswitch.stopped:
            # Check the whole shortcut first. Pressing and releasing Win alone can open Start.
            from .windows import virtual_key

            # A key Windows cannot press fails the line like a stop does: nothing
            # posted, and the run stops with the reason instead of an error.
            try:
                for ev in res.events:
                    if ev.kind == "key_down":
                        virtual_key(ev.key)
            except ValueError as exc:
                res.error = str(exc)
                return

        prev: OSEvent | None = None
        count = self.user_event_count if self.live and res.command.verb == "type" else None
        before = count() if count is not None else 0
        posted = 0
        for index, ev in enumerate(res.events, 1):
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000.0)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            posted = index
            if self.live and ev.kind == "unicode":
                # Backends pace each chunk synchronously. Let queued stops run
                # before the next chunk or a following command such as Enter.
                await asyncio.sleep(0)
                if self.killswitch.stopped:
                    res.error = "stopped by kill switch"
                    break
                if count is not None and count() != before:
                    res.error = "typing interrupted by user input"
                    break
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
                # `hold mouse` goes down where the last move left the pointer.
                self.pressed_at = (ev.x, ev.y) if ev.x is not None and ev.y is not None else self.pointer
            elif ev.kind == "mouse_up":
                self.held.button = None
                self.pressed_at = None
            if ev.x is not None and ev.y is not None:
                self.pointer = (ev.x, ev.y)
            prev = ev
        if self.live and res.error:
            # The CLI reports these events as posted. Omit the unsent tail.
            del res.events[posted:]

    def release_all(self) -> list[OSEvent]:
        """Let go of every held key and button: Esc twice, a stop, a failed
        line, a lost screen or the end of a run. A held mouse button is
        dragged back to where it went down and let go there, since a button
        fires where it is released. Posts even after the kill switch: it only
        lets go. A `release all` line from the planner is planned like any
        line and lets go where the pointer is."""
        back = self.pressed_at if self.held.button else None
        self.pressed_at = None
        evs = release_all(self.held)
        if back is not None:
            x, y = back
            evs = [OSEvent("mouse_drag", x, y, button=evs[0].button)] + [
                OSEvent("mouse_up", x, y, button=e.button) if e.kind == "mouse_up" else e for e in evs
            ]
            self.pointer = back
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                pass
        return evs
