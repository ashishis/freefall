"""The CLI executor (act/executor.py) reads the keyboard focus before a line
that puts keys into it, as the Mac client's Drive path does (Executor.swift):
a password field, Secure Input or an unreadable focus refuses the line with
`secure_field` and posts nothing, unless the brain sends it again confirmed;
a type into a verified text input carries the client's own account of where
the keys went (focus_verified, focus_role, focus_subrole, focus_name,
focus_id, focus_chrome, typed_bundle, typed_landed), never the text. Shaped
like the reports captured in the Tart guest (round 9). No AX, no OS input.
"""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import replace

import pytest

from freefall.act.executor import Executor, _Typing
from freefall.act.input_focus import REFUSAL_DETAILS, FocusedInput, FocusRead, InputFocus
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import parse_line

from brain_host import as_brain_host
from test_input_focus import El, FakeAX, window

FINDER, SAFARI, SPOTLIGHT = 360, 12131, 423


@pytest.fixture(autouse=True)
def mac(monkeypatch):
    as_brain_host(monkeypatch, "macos")


class FakeFocus:
    """The reader as the executor uses it: one keys-focus read, Secure
    Input, the browser test and the delivered bundle, scripted."""

    def __init__(self, pid, read, *, secure_input=False, browser=False, bundle=None):
        self.pid = pid
        self.read = read
        self._secure_input = secure_input
        self._browser = browser
        self.bundle = bundle
        self.reads = 0

    def read_keys_focus(self):
        self.reads += 1
        return self.pid, self.read

    def secure_input_on(self):
        return self._secure_input

    def is_browser(self, pid):
        return self._browser and pid == self.pid

    def delivered_bundle(self, pid):
        return self.bundle if pid == self.pid else None


def field(values, pid=SPOTLIGHT, **kw):
    """A text input whose value reads `values` in turn (the last one after)."""
    reads = iter(values)
    last = values[-1]
    opts = dict(
        role="AXTextField",
        subrole="AXSearchField",
        name="Spotlight Search",
        identifier="SpotlightSearchField",
        editable=True,
        chrome=True,
        pid=pid,
    )
    opts.update(kw)
    return FocusedInput(read_value=lambda: next(reads, last), **opts)


class Posting(DryRunBackend):
    """A backend that delivers its events to the OS, as the live backends say
    of themselves (QuartzBackend, WindowsBackend): here they are recorded."""

    delivers_input = True


def run(line, focus, live=True, wait=0.0, confirmed=False, posts=True):
    backend = Posting() if posts else DryRunBackend()
    ex = Executor(backend, SessionClock(), live=live, focus=focus)
    ex.type_land_wait = wait
    cmd = parse_line(line)
    if confirmed:
        cmd = replace(cmd, args={**cmd.args, "confirmed": True})
    res = asyncio.run(ex.execute(cmd, None))
    return res, backend


SPOTLIGHT_LIVE = dict(pid=SPOTLIGHT, bundle="com.apple.Spotlight")


# ------------------------------------------------------------ the password field (B6)
def test_typing_into_safaris_password_field_is_refused_and_nothing_is_posted():
    """Live: Safari names no focused element and holds Secure Input."""
    focus = FakeFocus(SAFARI, FocusRead.nothing(), secure_input=True, browser=True)
    res, backend = run("type hunter2", focus)
    assert res.error == "secure_field" and backend.posted == [] and res.events == [] and res.observed is None
    assert res.refusal_detail and "password field" in res.refusal_detail
    assert focus.reads == 1


@pytest.mark.parametrize("line", ["press return", "press cmd+return", "press space", "hold return"])
def test_return_and_space_into_a_password_field_are_refused_too(line):
    res, backend = run(line, FakeFocus(SAFARI, FocusRead.of(field([""], secure=True, editable=False))))
    assert res.error == "secure_field" and backend.posted == []


def test_secure_input_with_a_readable_ordinary_field_proceeds_with_its_account():
    """Verify 3j: Secure Input alone (Terminal's Secure Keyboard Entry, another
    app taking a secret) is no secure determination while an ordinary field
    has the keyboard; the refusal needs the focused element itself secure, or
    no element that can be read."""
    focus = FakeFocus(FINDER, FocusRead.of(field(["", "x"], pid=FINDER)), secure_input=True, bundle="com.apple.finder")
    res, backend = run("type x", focus)
    assert res.error is None and backend.posted and focus.reads == 1
    assert res.observed["typed_bundle"] == "com.apple.finder" and res.observed["typed_landed"] == "true"


def test_no_field_named_while_a_secret_is_taken_refuses_and_a_browser_naming_nothing_refuses():
    res, backend = run("type x", FakeFocus(FINDER, FocusRead.nothing(), secure_input=True))
    assert res.error == "secure_field" and backend.posted == []
    res, backend = run("type x", FakeFocus(SAFARI, FocusRead.nothing(), browser=True))
    assert res.error == "secure_field" and backend.posted == []
    res, backend = run("type x", FakeFocus(FINDER, FocusRead.nothing()))  # no element named: one rule (round 12)
    assert res.error == "unread_focus" and backend.posted == [] and res.observed is None


def test_a_type_into_an_unknown_keys_focus_is_refused_and_nothing_is_posted():
    """Verify 3k (B7): the system-wide focused-application read named no app
    with Secure Input off, and the type posted blind with no account while
    the same focus denied B3's type at the gate. One rule for a type: no
    element named, nothing posts; the brain asks, forced, as for B3. With
    Secure Input on the refusal is the secure one, as before. A Return or
    Space into an unknown focus still posts when the brain allowed it: the
    brain scores those on the type's own account or asks."""
    focus = FakeFocus(None, FocusRead.unknown())
    res, backend = run("type x", focus)
    assert res.error == "unread_focus" and backend.posted == [] and res.events == [] and res.observed is None
    assert res.refusal_detail and "nothing was typed" in res.refusal_detail and focus.reads == 1
    res, backend = run("type x", FakeFocus(None, FocusRead.unknown(), secure_input=True))
    assert res.error == "secure_field" and backend.posted == [] and res.observed is None
    for line in ("press return", "press space"):
        res, backend = run(line, FakeFocus(None, FocusRead.unknown()))
        assert res.error is None and backend.posted


def test_the_confirmed_type_into_an_unknown_focus_is_posted():
    focus = FakeFocus(None, FocusRead.unknown())
    res, backend = run("type x", focus, confirmed=True)
    assert res.error is None and backend.posted and focus.reads == 0 and res.observed is None


def test_an_unreadable_focus_refuses():
    res, backend = run("type x", FakeFocus(None, FocusRead.unreadable()))
    assert res.error == "secure_field" and backend.posted == []


def test_the_confirmed_line_is_posted():
    focus = FakeFocus(SAFARI, FocusRead.nothing(), secure_input=True, browser=True)
    res, backend = run("type hunter2", focus, confirmed=True)
    assert res.error is None and backend.posted and focus.reads == 0 and res.observed is None


@pytest.mark.parametrize("line", ["press cmd+space", "press cmd+l", "press escape", "click 10 10", "wait 10"])
def test_other_lines_never_read_the_focus(line):
    focus = FakeFocus(SAFARI, FocusRead.unreadable())
    backend = DryRunBackend()
    ex = Executor(backend, SessionClock(), live=True, focus=focus)
    cmd = parse_line(line)
    from freefall.types import DisplayGeometry, Frame

    frame = Frame(b"", 1000, 1000, 0.0, display=DisplayGeometry(1, 0, 0, 1000, 1000, 1.0)) if "click" in line else None
    res = asyncio.run(ex.execute(cmd, frame))
    assert res.error is None and focus.reads == 0


def test_dry_run_and_no_reader_never_read():
    focus = FakeFocus(SAFARI, FocusRead.unreadable())
    res, _ = run("type x", focus, live=False)
    assert res.error is None and focus.reads == 0
    res, backend = run("type x", None)
    assert res.error is None and backend.posted and res.observed is None


# ------------------------------------------------------------ the type's own account
def test_a_query_typed_into_spotlight_over_finder_carries_the_account():
    """Live: Spotlight's field held "" and showed "TextEdit" 250 ms later."""
    focus = FakeFocus(SPOTLIGHT, FocusRead.of(field(["", "TextEdit"])), bundle="com.apple.Spotlight")
    res, backend = run("type TextEdit", focus)
    assert res.error is None and [e.kind for e in backend.posted] == ["unicode"]
    assert res.observed == {
        "focus_verified": "true",
        "focus_role": "AXTextField",
        "focus_subrole": "AXSearchField",
        "focus_name": "Spotlight Search",
        "focus_id": "SpotlightSearchField",
        "focus_editable": "true",
        "focus_chrome": "true",
        "typed_bundle": "com.apple.Spotlight",
        "typed_landed": "true",
    }
    assert "TextEdit" not in str({k: v for k, v in res.observed.items() if k != "focus_name"})


def test_a_url_typed_into_safaris_address_bar_carries_the_account():
    """Live: the bar held "about:blank" selected and showed the URL after."""
    bar = field(
        ["about:blank", "https://example.com"],
        pid=SAFARI,
        subrole="",
        name="smart search field",
        identifier="WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD",
    )
    res, _ = run(
        "type https://example.com", FakeFocus(SAFARI, FocusRead.of(bar), browser=True, bundle="com.apple.Safari")
    )
    assert res.observed["typed_bundle"] == "com.apple.Safari" and res.observed["typed_landed"] == "true"
    assert res.observed["focus_id"] == "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD" and res.observed["focus_chrome"] == "true"
    assert "focus_subrole" not in res.observed


def test_the_verdict_is_false_when_read_back_without_a_new_occurrence_and_absent_when_unreadable():
    res, _ = run("type Chrome", FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field(["Chrome", "Chrome"]))))
    assert res.error is None and res.observed["typed_landed"] == "false"
    res, _ = run("type Chrome", FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field(["Chrome", "ChromeX"]))))
    assert res.observed["typed_landed"] == "false"  # shown, no new occurrence (verify 3e)
    res, _ = run("type Chrome", FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field([None, None]))))
    assert "typed_landed" not in res.observed and res.observed["typed_bundle"] == "com.apple.Spotlight"
    res, _ = run("type Chrome", FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field(["", None]))))
    assert "typed_landed" not in res.observed  # read before, never after


def test_the_poll_keeps_reading_until_the_text_lands():
    # Keys arrive one by one: a read midway shows part of the text.
    focus = FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field(["", "Te", "Text", "TextEdit"])))
    res, _ = run("type TextEdit", focus, wait=0.1)
    assert res.observed["typed_landed"] == "true"


def test_text_with_a_line_break_or_tab_gets_no_verdict():
    for text in ("cats\\n", "a\\tb"):
        res, _ = run(f'type "{text}"', FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field(["", "cats"]))))
        assert res.error is None and "typed_landed" not in res.observed and res.observed["focus_verified"] == "true"


def test_a_backend_that_posts_nothing_gives_no_attestation():
    """Verify 3j: a backend that records instead of posting (a dry run, a
    guide) while the field's value changes meanwhile is no delivery. The
    account exists only when this action's keys went out through the path
    that claims it."""
    focus = FakeFocus(SPOTLIGHT, FocusRead.of(field(["", "TextEdit"])), bundle="com.apple.Spotlight")
    res, backend = run("type TextEdit", focus, posts=False)
    assert res.error is None and backend.posted and res.observed is None
    assert focus.reads == 1  # the refusal check still ran before the keys


def test_a_panel_outside_system_is_not_named():
    res, _ = run("type x", FakeFocus(999, FocusRead.of(field(["", "x"], pid=999)), bundle=None))
    assert "typed_bundle" not in res.observed and res.observed["typed_landed"] == "true"


def test_typing_into_a_non_text_focus_posts_as_before_with_no_account():
    """A named element that takes no text (Finder's desktop): the type posts
    as before, with no account (no focus_verified); the result names the
    element it was read on, so the run log says what the keys landed on."""
    desktop = FocusedInput(role="AXGroup", name="desktop", editable=False, pid=FINDER)
    res, backend = run("type bench", FakeFocus(FINDER, FocusRead.of(desktop), bundle="com.apple.finder"))
    assert res.error is None and backend.posted
    assert res.observed == {
        "focus_role": "AXGroup",
        "focus_name": "desktop",
        "focus_editable": "false",
        "typed_bundle": "com.apple.finder",
    }
    res, backend = run("type bench", FakeFocus(FINDER, FocusRead.of(desktop)), posts=False)
    assert res.error is None and res.observed is None  # nothing delivered: nothing landed anywhere


def test_typing_where_the_focused_object_has_no_readable_role_is_refused_and_nothing_is_posted():
    """Verify 3l's reproduction: a focused object whose AXRole could not be
    read came as an element with role "", and the type posted unconfirmed
    with `focus_role: ""` as its observed. One definition of a named element
    (input_focus.names_element, applied where the reader makes its read,
    FocusRead.of): the read holds no element, the type is refused
    `unread_focus` (the brain's forced unknown-focus ask) and nothing is
    posted; the brain's read through the executor names nothing, as for a
    read of nothing. The user's yes posts it as any type nobody could name:
    no account."""
    roleless = FocusedInput(role="", name="desktop", editable=False, pid=FINDER)
    focus = FakeFocus(FINDER, FocusRead.of(roleless), bundle="com.apple.finder")
    res, backend = run("type bench", focus)
    assert res.error == "unread_focus" and res.refusal_detail == REFUSAL_DETAILS["unread_focus"]
    assert backend.posted == [] and res.events == [] and res.observed is None
    assert focus.reads == 1
    ex = Executor(Posting(), SessionClock(), live=True, focus=focus)
    assert ex.read_focus() == ("unnamed", None) and ex.field_with_keys() is None
    res, backend = run("type bench", focus, confirmed=True)
    assert res.error is None and backend.posted and res.observed is None


def test_the_reader_over_a_roleless_focused_object_gives_the_executor_the_same_refusal():
    """The production reader over a fake AX source (the verifier's second
    reproduction): the focused object it describes has no readable AXRole.
    The executor's read of it is `unnamed` and the type is refused, with
    nothing posted: one definition, whichever read meets the object."""
    desktop = El(FINDER, window(FINDER, "AXScrollArea"), AXDescription="desktop")
    bundles = {FINDER: ("com.apple.finder", "/System/Library/CoreServices/Finder.app")}
    ax = FakeAX(focused_app=FINDER, front=FINDER, focus={FINDER: ("element", desktop)}, bundles=bundles)
    backend = Posting()
    ex = Executor(backend, SessionClock(), live=True, focus=InputFocus(ax, retry_s=0))
    res = asyncio.run(ex.execute(parse_line("type bench"), None))
    assert res.error == "unread_focus" and backend.posted == [] and res.observed is None
    assert ex.read_focus() == ("unnamed", None)
    desktop.attrs["AXRole"] = "AXGroup"  # its role read, the same object is a named element that takes no text
    res = asyncio.run(
        Executor(backend, SessionClock(), live=True, focus=InputFocus(ax, retry_s=0)).execute(
            parse_line("type bench"), None
        )
    )
    assert res.error is None and backend.posted
    assert res.observed == {
        "focus_role": "AXGroup",
        "focus_name": "desktop",
        "focus_editable": "false",
        "focus_chrome": "true",
        "typed_bundle": "com.apple.finder",
    }


def test_a_stop_during_the_type_leaves_the_account_out():
    from freefall.safety.killswitch import KillSwitch

    ks = KillSwitch()
    ks.trigger("Stop")
    ex = Executor(
        DryRunBackend(),
        SessionClock(),
        ks,
        live=True,
        focus=FakeFocus(**SPOTLIGHT_LIVE, read=FocusRead.of(field(["", "x"]))),
    )
    res = asyncio.run(ex.execute(parse_line("type x"), None))
    assert res.error == "stopped by kill switch" and res.observed is None


# ------------------------------------------------------------ the field with the keys now
def test_the_field_with_the_keys_now_is_the_accounts_shape_without_a_verdict():
    """The brain's confirming read at a Return after a pass-through line
    (sequence evidence classes (c) and (d)): the field with the keyboard now,
    as the account names a field, with no focus_verified and no typed_landed."""
    focus = FakeFocus(SPOTLIGHT, FocusRead.of(field(["TextEdit"])), bundle="com.apple.Spotlight")
    ex = Executor(Posting(), SessionClock(), live=True, focus=focus)
    assert ex.field_with_keys() == {
        "focus_role": "AXTextField",
        "focus_subrole": "AXSearchField",
        "focus_name": "Spotlight Search",
        "focus_id": "SpotlightSearchField",
        "focus_editable": "true",
        "focus_chrome": "true",
        "typed_bundle": "com.apple.Spotlight",
    }
    assert focus.reads == 1
    for read in (FocusRead.unknown(), FocusRead.nothing(), FocusRead.unreadable()):
        assert Executor(Posting(), SessionClock(), live=True, focus=FakeFocus(SAFARI, read)).field_with_keys() is None
    assert Executor(Posting(), SessionClock(), live=True, focus=None).field_with_keys() is None
    desktop = FocusedInput(role="AXGroup", name="desktop", editable=False, pid=FINDER)
    ex = Executor(Posting(), SessionClock(), live=True, focus=FakeFocus(FINDER, FocusRead.of(desktop)))
    assert ex.field_with_keys() == {"focus_role": "AXGroup", "focus_name": "desktop", "focus_editable": "false"}


# ------------------------------------------------------------ the brain's read, through the executor (round 12)
def test_the_brains_read_is_the_executors_read():
    """Brain.read_focus_now on the CLI path reads through the executor: the
    element with the keyboard as the reader names it, in the account's shape
    without a verdict, a password field included (marked, never its value),
    and the read's kind; no element named gives the kind alone; no reader,
    nothing."""
    focus = FakeFocus(SPOTLIGHT, FocusRead.of(field(["TextEdit"])), bundle="com.apple.Spotlight")
    ex = Executor(Posting(), SessionClock(), live=True, focus=focus)
    assert ex.read_focus() == ("element", ex.field_with_keys()) and focus.reads == 2
    secure = FocusedInput(role="AXTextField", subrole="AXSecureTextField", name="Password", secure=True, pid=SAFARI)
    kind, observed = Executor(
        Posting(), SessionClock(), live=True, focus=FakeFocus(SAFARI, FocusRead.of(secure), bundle="com.apple.Safari")
    ).read_focus()
    assert kind == "element" and observed["focus_secure"] == "true" and observed["focus_editable"] == "false"
    assert observed["typed_bundle"] == "com.apple.Safari" and "focus_verified" not in observed
    for read in (FocusRead.unknown(), FocusRead.nothing(), FocusRead.unreadable()):
        assert Executor(Posting(), SessionClock(), live=True, focus=FakeFocus(SAFARI, read)).read_focus() == (
            read.kind,
            None,
        )
    assert Executor(Posting(), SessionClock(), live=True, focus=None).read_focus() is None
    assert Executor(Posting(), SessionClock(), live=False, focus=focus).read_focus() is None


def test_a_type_judged_on_a_read_posts_only_into_that_element():
    """ClientSession.FocusCheck: a line carrying the read the gate judged it
    on (`expect_focus`, role and title) is refused `stale_target` when the
    element with the keyboard now is another one, or none; the same element
    types with its account."""
    same = {"expect_focus": {"role": "AXTextField", "title": "Spotlight Search"}}
    focus = FakeFocus(SPOTLIGHT, FocusRead.of(field(["", "x"])), bundle="com.apple.Spotlight")
    ex = Executor(Posting(), SessionClock(), live=True, focus=focus)
    ex.type_land_wait = 0
    cmd = parse_line("type x")
    res = asyncio.run(ex.execute(replace(cmd, args={**cmd.args, **same}), None))
    assert res.error is None and res.observed["focus_verified"] == "true" and res.observed["typed_landed"] == "true"
    for other in (
        {"role": "AXTextArea", "title": "Spotlight Search"},
        {"role": "AXTextField", "title": "Name"},
        {"role": "AXTextField"},
    ):
        backend = Posting()
        ex = Executor(backend, SessionClock(), live=True, focus=FakeFocus(SPOTLIGHT, FocusRead.of(field(["", "x"]))))
        res = asyncio.run(ex.execute(replace(cmd, args={**cmd.args, "expect_focus": other}), None))
        assert res.error == "stale_target" and backend.posted == [] and res.events == [] and res.observed is None
        assert res.refusal_detail and "changed after the safety check" in res.refusal_detail
    backend = Posting()
    ex = Executor(backend, SessionClock(), live=True, focus=FakeFocus(None, FocusRead.unknown()))
    res = asyncio.run(ex.execute(replace(cmd, args={**cmd.args, **same}), None))
    assert res.error == "stale_target" and backend.posted == []
    # The secure determination comes first: a password field with the keyboard is the credentials ask.
    secure = FocusedInput(
        role="AXTextField", subrole="AXSecureTextField", name="Spotlight Search", secure=True, pid=SPOTLIGHT
    )
    ex = Executor(Posting(), SessionClock(), live=True, focus=FakeFocus(SPOTLIGHT, FocusRead.of(secure)))
    assert asyncio.run(ex.execute(replace(cmd, args={**cmd.args, **same}), None)).error == "secure_field"


# ------------------------------------------------------------ evidence is immutable once read (fix round 14)
def test_the_verifiers_mutation_fails_at_the_mutation_and_the_executor_keeps_the_named_elements_account():
    """Verify 3m built a valid element read, set its stored element's role
    to "" and typed through the real executor: refusal None, one event
    posted, `focus_role: ''`. The record is frozen: the mutation raises, the
    read is as it was read, and the type posts with the named element's own
    account (role AXGroup), as a type into a named element that takes no
    text does. The executor's carrier of a verified input (`_Typing`) is
    frozen with the record it carries."""
    desktop = FocusedInput(role="AXGroup", name="desktop", editable=False, pid=FINDER)
    read = FocusRead.of(desktop)
    with pytest.raises(dataclasses.FrozenInstanceError):
        read.element.role = ""
    assert read.kind == "element" and read.element is desktop and desktop.role == "AXGroup"
    res, backend = run("type bench", FakeFocus(FINDER, read, bundle="com.apple.finder"))
    assert res.error is None and backend.posted
    assert res.observed == {
        "focus_role": "AXGroup",
        "focus_name": "desktop",
        "focus_editable": "false",
        "typed_bundle": "com.apple.finder",
    }
    spot = FakeFocus(SPOTLIGHT, FocusRead.of(field(["", "bench"])), bundle="com.apple.Spotlight")
    refusal, typing, landed_on = Executor(Posting(), SessionClock(), live=True, focus=spot)._focus_check(
        parse_line('type "bench"')
    )
    assert refusal is None and landed_on is None and typing.before == ""
    with pytest.raises(dataclasses.FrozenInstanceError):
        typing.before = "bench"
    with pytest.raises(dataclasses.FrozenInstanceError):
        typing.element.editable = False
    assert _Typing.__dataclass_params__.frozen
