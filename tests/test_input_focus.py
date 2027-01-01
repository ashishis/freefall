"""The CLI's focus reader (act/input_focus.py): what the keyboard lands on,
read as the Mac client reads it (Executor.swift, InputFocus.swift), over the
brain's own Accessibility (pyobjc). Shaped like the reports captured in the
Tart guest on Jan 1 2027 (PROGRESS.md, round 9): Safari's password field
(Secure Input on, the app names no focused element), Safari's address bar,
Spotlight's search field over Finder, Finder's desktop. No AX, no OS input:
a fake over the few reads the reader makes.
"""

from __future__ import annotations

import dataclasses

import pytest

from freefall.act import input_focus as fx
from freefall.act.input_focus import FocusRead, InputFocus, delivered_bundle, goes_to_focused_field, read_back
from freefall.commands import parse_line

OWN, FINDER, SAFARI, SPOTLIGHT, PANEL = 7, 360, 12131, 423, 999


@pytest.fixture(autouse=True)
def no_retry(monkeypatch):
    """The scripted reads answer at once: a failed system read is final here
    (the retry has its own tests below)."""
    monkeypatch.setattr(fx, "SYSTEM_READ_RETRY_S", 0.0)


SPOTLIGHT_PATH = "/System/Library/CoreServices/Spotlight.app"
SAFARI_PATH = "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app"
FINDER_PATH = "/System/Library/CoreServices/Finder.app"
PANEL_PATH = "/Applications/Other Launcher.app"


class El:
    """One AX element: its attributes and its parent."""

    def __init__(self, pid, parent=None, **attrs):
        self.pid = pid
        self.parent = parent
        self.attrs = attrs


class FakeAX:
    """The reads the reader makes, answered from a script."""

    def __init__(self, *, focused_app=None, front=None, focus=None, bundles=None, secure_input=None, own=OWN):
        self._focused_app = focused_app  # pid, or None: the system-wide read failed
        self._front = front
        self._focus = focus or {}  # pid -> ("element", El) | ("nothing", None) | ("unreadable", None)
        self._bundles = bundles or {}
        self._secure_input = secure_input
        self._own = own
        self.reads: list = []

    def own_pid(self):
        return self._own

    def front_pid(self):
        return self._front

    def focused_app_pid(self):
        return self._focused_app

    def focused_element(self, pid):
        self.reads.append(pid)
        return self._focus.get(pid, ("unreadable", None))

    def attr(self, el, name):
        return el.attrs.get(name)

    def parent(self, el):
        return el.parent

    def pid_of(self, el):
        return el.pid

    def bundle_of(self, pid):
        return self._bundles.get(pid, (None, None))

    def secure_input_pid(self):
        return self._secure_input


def window(pid, *roles):
    """A parent chain ending at the window: the element's parents, nearest
    first, as `roles` names them, under AXWindow and AXApplication."""
    app = El(pid, AXRole="AXApplication")
    node = El(pid, app, AXRole="AXWindow")
    for role in reversed(roles):
        node = El(pid, node, AXRole=role)
    return node


# The reports as captured live.
def spotlight_field(value=""):
    return El(
        SPOTLIGHT,
        window(SPOTLIGHT, "AXGroup"),
        AXRole="AXTextField",
        AXSubrole="AXSearchField",
        AXPlaceholderValue="Spotlight Search",
        AXIdentifier="SpotlightSearchField",
        AXValue=value,
    )


def safari_bar(value="about:blank"):
    return El(
        SAFARI,
        window(SAFARI, "AXToolbar", "AXGroup"),
        AXRole="AXTextField",
        AXDescription="smart search field",
        AXPlaceholderValue="Search or enter website name",
        AXIdentifier="WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD",
        AXValue=value,
    )


def page_field(value=""):
    # Safari's page field (Name): a text field under the web area, with empty names.
    return El(
        SAFARI,
        window(
            SAFARI,
            "AXSplitGroup",
            "AXTabGroup",
            "AXGroup",
            "AXGroup",
            "AXScrollArea",
            "AXWebArea",
            "AXGroup",
            "AXGroup",
        ),
        AXRole="AXTextField",
        AXTitle="",
        AXDescription="",
        AXPlaceholderValue="",
        AXValue=value,
    )


def finder_desktop():
    return El(FINDER, window(FINDER, "AXScrollArea"), AXRole="AXGroup", AXDescription="desktop")


BUNDLES = {
    FINDER: ("com.apple.finder", FINDER_PATH),
    SAFARI: ("com.apple.Safari", SAFARI_PATH),
    SPOTLIGHT: ("com.apple.Spotlight", SPOTLIGHT_PATH),
    PANEL: ("com.example.launcher", PANEL_PATH),
}


# ------------------------------------------------------------ the read-back classifier
def test_read_back_is_a_new_occurrence_of_the_whole_text():
    assert read_back("TextEdit", "", "TextEdit") == "landed"  # Spotlight, live
    assert read_back("https://example.com", "about:blank", "https://example.com") == "landed"  # Safari's bar, live
    assert read_back("Chrome", "Chrome", "ChromeX") == "shown"  # changed and shows it, no new occurrence
    assert read_back("Chrome", "Chrome", "Chrome") == "not_seen"
    assert read_back("Chrome", "", "") == "not_seen"
    assert read_back("Chrome", "", "Chrom") == "not_seen"
    assert read_back("", "", "x") == "not_seen"
    assert read_back("a b", "", "a b") == "landed"  # NBSP normalizes
    assert read_back("a\nb", "", "a\r\nb") == "landed"  # line endings normalize
    assert read_back("aa", "aa", "aaaa") == "landed"  # counted without overlap: 2 > 1


def test_which_text_is_checked_for_landing():
    assert fx.checks_landing("TextEdit") and fx.checks_landing("https://example.com")
    assert not fx.checks_landing("cats\n") and not fx.checks_landing("a\tb") and not fx.checks_landing("")
    assert not fx.checks_landing("\n") and not fx.checks_landing("x" * 501)


# ------------------------------------------------------------ which lines reach the focus
@pytest.mark.parametrize(
    "line, goes",
    [
        ("type hello", True),
        ("press return", True),
        ("press cmd+return", True),
        ("press shift+return", True),
        ("press space", True),
        ("press shift+space", True),
        ("press cmd+space", False),  # a system shortcut
        ("press control+space", False),
        ("press cmd+l", False),
        ("press escape", False),
        ("hold return", True),
        ("hold space", True),
        ("hold shift", False),
        ("click 10 10", False),
        ("wait 100", False),
    ],
)
def test_lines_that_put_keys_into_the_focused_field(line, goes):
    assert goes_to_focused_field(parse_line(line)) is goes


# ------------------------------------------------------------ the delivered bundle rule
def test_the_app_in_front_is_named_whatever_its_path():
    assert delivered_bundle(SAFARI, SAFARI, OWN, "com.apple.Safari", SAFARI_PATH) == "com.apple.Safari"
    assert delivered_bundle(FINDER, FINDER, OWN, "com.apple.Notes", "/Applications/Notes.app") == "com.apple.Notes"


def test_a_panel_with_the_keyboard_is_named_only_under_system():
    assert delivered_bundle(SPOTLIGHT, FINDER, OWN, "com.apple.Spotlight", SPOTLIGHT_PATH) == "com.apple.Spotlight"
    assert delivered_bundle(PANEL, FINDER, OWN, "com.apple.Spotlight", PANEL_PATH) is None
    assert (
        delivered_bundle(PANEL, FINDER, OWN, "com.apple.Spotlight", "/System/Volumes/Data/Applications/X.app") is None
    )
    assert delivered_bundle(PANEL, FINDER, OWN, "com.apple.Spotlight", None) is None
    assert delivered_bundle(OWN, OWN, OWN, "ai.freefall.app", "/Applications/Freefall.app") is None
    assert delivered_bundle(None, FINDER, OWN, "com.apple.finder", FINDER_PATH) is None
    assert delivered_bundle(FINDER, FINDER, OWN, "", FINDER_PATH) is None
    assert delivered_bundle(FINDER, FINDER, OWN, "x" * 256, FINDER_PATH) is None


# ------------------------------------------------------------ the focus as read
def test_spotlight_over_finder_is_read_in_spotlight():
    """Live: lsappinfo names Finder in front, the system-wide focused
    application is Spotlight, whose field is a search field named by its
    placeholder, in Spotlight's window (browser-chrome walk: a window with
    no web area)."""
    ax = FakeAX(
        focused_app=SPOTLIGHT,
        front=FINDER,
        focus={SPOTLIGHT: ("element", spotlight_field("TextEdit")), FINDER: ("element", finder_desktop())},
        bundles=BUNDLES,
    )
    pid, read = InputFocus(ax).read_keys_focus()
    assert pid == SPOTLIGHT and ax.reads == [SPOTLIGHT]
    f = read.element
    assert (f.role, f.subrole, f.name, f.identifier) == (
        "AXTextField",
        "AXSearchField",
        "Spotlight Search",
        "SpotlightSearchField",
    )
    assert f.editable and not f.secure and f.chrome is True and f.pid == SPOTLIGHT
    assert f.read_value() == "TextEdit"
    assert f.report() == {
        "focus_role": "AXTextField",
        "focus_subrole": "AXSearchField",
        "focus_name": "Spotlight Search",
        "focus_id": "SpotlightSearchField",
        "focus_editable": "true",
        "focus_chrome": "true",
    }
    assert InputFocus(ax).delivered_bundle(SPOTLIGHT) == "com.apple.Spotlight"


def test_the_system_wide_read_failing_names_no_field():
    """Live (verify 3j): Spotlight open over Safari, the system-wide
    focused-application read answered nothing, Safari stayed in front with
    its stale address bar as its focused element while Spotlight held the
    keyboard. The app in front's focus is no evidence: no app is read in the
    keyboard's place, no field is named, no bundle is delivered."""
    ax = FakeAX(
        focused_app=None,
        front=SAFARI,
        focus={SAFARI: ("element", safari_bar()), SPOTLIGHT: ("element", spotlight_field())},
        bundles=BUNDLES,
    )
    pid, read = InputFocus(ax).read_keys_focus()
    assert (pid, read.kind, read.element) == (None, "unknown", None)
    assert ax.reads == []
    assert InputFocus(ax).delivered_bundle(pid) is None


def test_this_process_is_never_the_one_read():
    """Accessibility naming this process as focused: its own fields are no
    field of the task, and the app in front does not stand in either."""
    ax = FakeAX(focused_app=OWN, front=FINDER, focus={FINDER: ("element", finder_desktop())})
    pid, read = InputFocus(ax).read_keys_focus()
    assert (pid, read.kind) == (None, "unknown") and ax.reads == []


def test_no_app_to_read_is_unknown():
    pid, read = InputFocus(FakeAX(focused_app=None, front=None)).read_keys_focus()
    assert pid is None and read.kind == "unknown"


def test_a_page_field_is_not_chrome_and_finders_desktop_is_no_input():
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", page_field())})
    f = InputFocus(ax).read_keys_focus()[1].element
    assert (
        f.editable
        and f.chrome is False
        and f.name == ""
        and f.report()
        == {
            "focus_role": "AXTextField",
            "focus_editable": "true",
            "focus_chrome": "false",
        }
    )
    ax = FakeAX(focused_app=FINDER, front=FINDER, focus={FINDER: ("element", finder_desktop())})
    f = InputFocus(ax).read_keys_focus()[1].element
    assert not f.editable and not f.secure and f.name == "desktop" and f.read_value() is None


def test_a_walk_that_reaches_no_window_leaves_chrome_unknown():
    deep = El(SAFARI, None, AXRole="AXTextField")
    node = deep
    for _ in range(50):
        node.parent = El(SAFARI, None, AXRole="AXGroup")
        node = node.parent
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", deep)})
    f = InputFocus(ax).read_keys_focus()[1].element
    assert f.chrome is None and "focus_chrome" not in f.report()
    area = El(SAFARI, window(SAFARI), AXRole="AXWebArea")
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", area)})
    assert InputFocus(ax).read_keys_focus()[1].element.chrome is False


def test_a_password_field_by_role_or_subrole_is_secure_and_never_read():
    secure = El(
        SAFARI,
        window(SAFARI, "AXWebArea", "AXGroup"),
        AXRole="AXTextField",
        AXSubrole="AXSecureTextField",
        AXValue="hunter2",
    )
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", secure)})
    f = InputFocus(ax).read_keys_focus()[1].element
    assert f.secure and f.report()["focus_secure"] == "true" and f.report()["focus_editable"] == "false"
    assert f.read_value() is None
    by_role = El(SAFARI, window(SAFARI), AXRole="AXSecureTextField")
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", by_role)})
    assert InputFocus(ax).read_keys_focus()[1].element.secure


# ------------------------------------------------------------ secure or unread
def secure(read, *, secure_input=False, browser=False):
    return fx.secure_or_unread(read, secure_input=secure_input, browser=browser)


def test_safaris_password_field_as_captured_forces():
    """Live: Safari turns Secure Input on and answers kAXErrorNoValue for its
    focused element while the password field has the keyboard. Read in
    Safari (the system-wide read names it), a browser naming nothing refuses
    with or without Secure Input."""
    ax = FakeAX(
        focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("nothing", None)}, bundles=BUNDLES, secure_input=SAFARI
    )
    reader = InputFocus(ax)
    pid, read = reader.read_keys_focus()
    assert read.kind == "nothing" and reader.secure_input_on() and reader.is_browser(pid)
    assert secure(read, secure_input=True, browser=True)
    assert secure(read, secure_input=False, browser=True)  # a browser naming nothing alone is enough
    assert secure(read, secure_input=True, browser=False)  # no field named while a secret is taken


def test_safaris_password_field_with_the_system_read_failing_still_forces():
    """Round 9's capture: the system-wide read answered nothing while Safari's
    password field had the keyboard. No app is read in its place; the refusal
    rests on Secure Input with no field named, never on Safari's focus."""
    ax = FakeAX(focused_app=None, front=SAFARI, focus={SAFARI: ("nothing", None)}, bundles=BUNDLES, secure_input=SAFARI)
    reader = InputFocus(ax)
    pid, read = reader.read_keys_focus()
    assert (pid, read.kind) == (None, "unknown") and ax.reads == [] and not reader.is_browser(pid)
    assert reader.secure_input_on() and secure(read, secure_input=True, browser=False)
    assert not secure(read, secure_input=False, browser=False)  # unknown alone: the gate's unknown focus


def test_nothing_focused_outside_a_browser_is_not_a_password_field():
    assert not secure(FocusRead.nothing())
    assert secure(FocusRead.nothing(), secure_input=True)  # no field named while a secret is taken


def test_an_unknown_keys_focus_refuses_only_while_a_secret_is_taken():
    assert not secure(FocusRead.unknown())
    assert not secure(FocusRead.unknown(), browser=True)
    assert secure(FocusRead.unknown(), secure_input=True)


def test_an_unreadable_focus_forces():
    assert secure(FocusRead.unreadable())


def test_a_readable_field_forces_only_when_it_is_secure():
    """Secure Input alone is no secure determination (verify 3j): Terminal's
    Secure Keyboard Entry, or another app taking a secret, while an ordinary
    field has the keyboard."""
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", safari_bar())})
    bar = InputFocus(ax).read_keys_focus()[1]
    assert not secure(bar, browser=True)
    assert not secure(bar, secure_input=True, browser=True)
    assert not secure(bar, secure_input=True, browser=False)
    secure_el = El(SAFARI, window(SAFARI), AXRole="AXTextField", AXSubrole="AXSecureTextField")
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", secure_el)})
    assert secure(InputFocus(ax).read_keys_focus()[1])
    assert secure(InputFocus(ax).read_keys_focus()[1], secure_input=True)


def test_secure_input_held_by_this_process_does_not_count():
    assert not InputFocus(FakeAX(secure_input=OWN)).secure_input_on()
    assert InputFocus(FakeAX(secure_input=SAFARI)).secure_input_on()
    assert not InputFocus(FakeAX(secure_input=None)).secure_input_on()


def test_browsers_by_bundle_id():
    ax = FakeAX(bundles=BUNDLES)
    reader = InputFocus(ax)
    assert reader.is_browser(SAFARI) and not reader.is_browser(FINDER) and not reader.is_browser(None)
    ax = FakeAX(bundles={1: ("com.google.Chrome", "/Applications/Google Chrome.app"), 2: ("org.mozilla.firefox", "/x")})
    assert InputFocus(ax).is_browser(1) and InputFocus(ax).is_browser(2)


def test_without_a_mac_the_reader_is_off(monkeypatch):
    monkeypatch.setattr(fx.sys, "platform", "win32")
    assert fx.make_input_focus(True) is None
    monkeypatch.setattr(fx.sys, "platform", "darwin")
    assert fx.make_input_focus(False) is None


# ------------------------------------------------------------ one rule for a type (fix round 12)
def test_a_type_posts_only_where_an_element_is_named():
    """Verify 3k: B7's type on an unknown focus with Secure Input off posted
    blind while B3's was denied at the gate. One rule: a type whose read
    names no element (unknown, unreadable, nothing) is refused `unread_focus`
    unless the secure determination refuses it first; a named ordinary
    element proceeds; a named password field is `secure_field`."""

    def refuse(read, **kw):
        return fx.focus_refusal(parse_line('type "x"'), read, **{"secure_input": False, "browser": False, **kw})

    assert refuse(FocusRead.unknown()) == fx.UNREAD_FOCUS
    assert refuse(FocusRead.nothing()) == fx.UNREAD_FOCUS
    assert refuse(FocusRead.unreadable()) == fx.SECURE_FIELD  # the app does not answer: as before
    assert refuse(FocusRead.unknown(), secure_input=True) == fx.SECURE_FIELD  # a secret is taken: as before
    assert refuse(FocusRead.nothing(), browser=True) == fx.SECURE_FIELD  # Safari hiding a password field
    assert refuse(FocusRead.nothing(), secure_input=True) == fx.SECURE_FIELD
    ax = FakeAX(focused_app=SPOTLIGHT, front=FINDER, focus={SPOTLIGHT: ("element", spotlight_field())})
    field = InputFocus(ax).read_keys_focus()[1]
    assert refuse(field) is None and refuse(field, secure_input=True) is None
    ax = FakeAX(focused_app=FINDER, front=FINDER, focus={FINDER: ("element", finder_desktop())})
    assert refuse(InputFocus(ax).read_keys_focus()[1]) is None  # a named element that takes no text: as before
    secure_el = El(SAFARI, window(SAFARI), AXRole="AXTextField", AXSubrole="AXSecureTextField")
    ax = FakeAX(focused_app=SAFARI, front=SAFARI, focus={SAFARI: ("element", secure_el)})
    assert refuse(InputFocus(ax).read_keys_focus()[1]) == fx.SECURE_FIELD


@pytest.mark.parametrize("line", ["press return", "press space", "hold return", "press cmd+return"])
def test_return_and_space_keep_the_secure_refusal_only(line):
    """The Return after the agent's own typing is scored by the brain on the
    type's account (the sequence classes) or asks; the executor refuses it
    only as the secure determination says."""
    cmd = parse_line(line)
    assert fx.focus_refusal(cmd, FocusRead.unknown(), secure_input=False, browser=False) is None
    assert fx.focus_refusal(cmd, FocusRead.nothing(), secure_input=False, browser=False) is None
    assert fx.focus_refusal(cmd, FocusRead.unknown(), secure_input=True, browser=False) == fx.SECURE_FIELD
    assert fx.focus_refusal(cmd, FocusRead.unreadable(), secure_input=False, browser=False) == fx.SECURE_FIELD


def test_the_refusals_have_their_details_and_name_no_field():
    assert fx.REFUSAL_DETAILS[fx.SECURE_FIELD] == fx.SECURE_DETAIL
    assert (
        "nothing was typed" in fx.REFUSAL_DETAILS[fx.UNREAD_FOCUS] and "unknown" in fx.REFUSAL_DETAILS[fx.UNREAD_FOCUS]
    )
    assert (
        fx.REFUSAL_DETAILS[fx.STALE_TARGET] == fx.FIELD_CHANGED and "changed after the safety check" in fx.FIELD_CHANGED
    )


def test_a_line_judged_on_a_read_is_refused_when_that_element_is_gone():
    """The expectation comes after the secure determination and before the
    unread rule: a password field is the credentials ask; the element gone
    (another, or none) is stale_target, for a Return too."""
    bar = InputFocus(FakeAX(focused_app=SAFARI, focus={SAFARI: ("element", safari_bar())})).read_keys_focus()[1]
    same = {"role": "AXTextField", "title": "smart search field"}
    kw = dict(secure_input=False, browser=False)
    assert fx.focus_refusal(parse_line('type "x"'), bar, expected=same, **kw) is None
    assert fx.focus_refusal(parse_line("press return"), bar, expected=same, **kw) is None
    assert fx.focus_refusal(parse_line('type "x"'), bar, expected={"role": "AXTextArea"}, **kw) == fx.STALE_TARGET
    assert fx.focus_refusal(parse_line("press return"), bar, expected={"role": "AXTextArea"}, **kw) == fx.STALE_TARGET
    assert fx.focus_refusal(parse_line('type "x"'), FocusRead.unknown(), expected=same, **kw) == fx.STALE_TARGET
    assert (
        fx.focus_refusal(parse_line('type "x"'), FocusRead.unknown(), expected=same, secure_input=True, browser=False)
        == fx.SECURE_FIELD
    )
    assert fx.focus_refusal(parse_line('type "x"'), FocusRead.unreadable(), expected=same, **kw) == fx.SECURE_FIELD


def test_the_element_the_gate_judged_is_the_one_with_the_keys():
    """ClientSession.FocusCheck.same: the fresh read names the same role and
    title (the reader's name) as the read the gate judged the line on
    (`expect_focus`); nothing named is not the same."""
    bar = InputFocus(FakeAX(focused_app=SAFARI, focus={SAFARI: ("element", safari_bar())})).read_keys_focus()[1].element
    assert fx.same_element(bar, {"role": "AXTextField", "title": "smart search field"})
    assert not fx.same_element(bar, {"role": "AXTextField", "title": "Spotlight Search"})
    assert not fx.same_element(bar, {"role": "AXTextArea", "title": "smart search field"})
    assert not fx.same_element(None, {"role": "AXTextField", "title": "smart search field"})
    assert not fx.same_element(bar, {"role": "AXTextField"})  # a title is part of the identity, "" when none
    area = fx.FocusedInput(role="AXTextArea", editable=True)
    assert fx.same_element(area, {"role": "AXTextArea", "title": ""}) and fx.same_element(area, {"role": "AXTextArea"})


# ------------------------------------------------------------ the system-wide read's reliability
class FlakyAX(FakeAX):
    """The system-wide focused-application read answering from a script,
    one answer per read (kAXErrorCannotComplete is None)."""

    def __init__(self, answers, **kw):
        super().__init__(**kw)
        self.answers = list(answers)
        self.system_reads = 0

    def focused_app_pid(self):
        self.system_reads += 1
        return self.answers.pop(0) if self.answers else self._focused_app


def test_a_system_read_that_answers_nothing_is_read_again_within_the_budget():
    """Live (verify 3k's first B2, and the idle state the probes saw): the
    system-wide read answers kAXErrorCannotComplete now and then while an
    app does hold the keyboard. The same read is made again, briefly, before
    no app is named; the evidence is unchanged (the app the system names,
    its focused element, read right before the keys)."""
    slept: list[float] = []
    ax = FlakyAX(
        [None, None, SPOTLIGHT], focused_app=SPOTLIGHT, front=FINDER, focus={SPOTLIGHT: ("element", spotlight_field())}
    )
    reader = InputFocus(ax, retry_s=0.3, sleep=slept.append)
    pid, read = reader.read_keys_focus()
    assert (pid, read.kind, read.element.identifier) == (SPOTLIGHT, "element", "SpotlightSearchField")
    assert ax.system_reads == 3 and slept == [fx.SYSTEM_READ_STEP_S] * 2


def test_a_system_read_that_keeps_answering_nothing_is_unknown_after_the_budget():
    slept: list[float] = []
    ax = FlakyAX([], focused_app=None, front=FINDER, focus={FINDER: ("element", finder_desktop())})
    reader = InputFocus(ax, retry_s=0.3, sleep=slept.append)
    assert reader.read_keys_focus() == (None, FocusRead.unknown())
    assert ax.reads == []  # the app in front still never stands in
    assert ax.system_reads == 1 + round(0.3 / fx.SYSTEM_READ_STEP_S) and sum(slept) == pytest.approx(0.3)
    assert InputFocus(FlakyAX([], focused_app=None), retry_s=0).read_keys_focus() == (None, FocusRead.unknown())


def test_the_retry_budget_is_short_and_the_live_reader_uses_it(monkeypatch):
    monkeypatch.undo()  # the module's own budget, not the fixture's zero
    assert 0 < fx.SYSTEM_READ_RETRY_S <= 1.0 and 0 < fx.SYSTEM_READ_STEP_S <= 0.05
    assert InputFocus(FakeAX()).retry_s == fx.SYSTEM_READ_RETRY_S


# ------------------------------------------------------------ one definition of a named element (fix round 13)
def roleless_desktop():
    """Finder's desktop as a focused object whose AXRole cannot be read (the
    attribute answers nothing): the object is there, its role is not."""
    return El(FINDER, window(FINDER, "AXScrollArea"), AXDescription="desktop")


def test_a_focused_object_whose_role_cannot_be_read_names_no_element():
    """Verify 3l: the reader made an element with role "" of such an object,
    and the executor's rule, testing only for an element, let a type post
    unconfirmed while the brain's conversion rejected the same report as
    unnamed. One definition (`names_element`): an element is named only
    when its role was read. The reader's read of such an object is
    `unnamed`, holding nothing, so every consumer sees no element; an
    element read holds a named element by construction."""
    ax = FakeAX(focused_app=FINDER, front=FINDER, focus={FINDER: ("element", roleless_desktop())}, bundles=BUNDLES)
    pid, read = InputFocus(ax).read_keys_focus()
    assert (pid, read) == (FINDER, FocusRead.unnamed()) and (read.kind, read.element) == ("unnamed", None)
    assert ax.reads == [FINDER]
    assert fx.FocusedInput(role="").named is False and fx.FocusedInput(role="AXGroup").named is True
    assert FocusRead.of(fx.FocusedInput(role="", name="desktop", pid=FINDER)) == FocusRead.unnamed()
    assert FocusRead.of(fx.FocusedInput(role="AXGroup", name="desktop")).kind == "element"
    assert not fx.names_element("") and not fx.names_element(None) and fx.names_element("AXGroup")
    for kind, element in (("element", fx.FocusedInput(role="")), ("element", None), ("nothing", finder_el())):
        with pytest.raises(ValueError):
            FocusRead(kind, element)


def finder_el():
    return (
        InputFocus(FakeAX(focused_app=FINDER, focus={FINDER: ("element", finder_desktop())}))
        .read_keys_focus()[1]
        .element
    )


def test_a_type_on_a_focused_object_with_no_role_is_the_unread_focus_refusal():
    """The same treatment as no element at all: a type is refused
    `unread_focus` (the brain's forced unknown-focus ask) with Secure Input
    off, `secure_field` while a secret is taken or in a browser; a Return or
    Space is refused only as the secure determination says; a line judged
    on a named element is stale on it. Nothing else in the rule moves."""
    ax = FakeAX(focused_app=FINDER, front=FINDER, focus={FINDER: ("element", roleless_desktop())})
    read = InputFocus(ax).read_keys_focus()[1]
    kw = dict(secure_input=False, browser=False)
    judged = {"role": "AXGroup", "title": "desktop"}
    assert fx.focus_refusal(parse_line('type "bench"'), read, **kw) == fx.UNREAD_FOCUS
    assert fx.focus_refusal(parse_line('type "bench"'), read, secure_input=True, browser=False) == fx.SECURE_FIELD
    assert fx.focus_refusal(parse_line('type "bench"'), read, secure_input=False, browser=True) == fx.SECURE_FIELD
    assert fx.focus_refusal(parse_line("press return"), read, **kw) is None
    assert fx.focus_refusal(parse_line("press space"), read, **kw) is None
    assert fx.focus_refusal(parse_line("press return"), read, secure_input=True, browser=False) == fx.SECURE_FIELD
    assert fx.focus_refusal(parse_line('type "x"'), read, expected=judged, **kw) == fx.STALE_TARGET
    assert fx.focus_refusal(parse_line("press return"), read, expected=judged, **kw) == fx.STALE_TARGET
    assert not secure(read) and secure(read, secure_input=True) and secure(read, browser=True)
    assert not fx.same_element(read.element, {"role": "", "title": "desktop"})
    # The named cases are as they were: the desktop named by its role proceeds, a password field forces.
    assert fx.focus_refusal(parse_line('type "bench"'), FocusRead.of(finder_el()), **kw) is None


# ------------------------------------------------------------ evidence is immutable once read (fix round 14)
def test_the_evidence_cannot_be_changed_after_it_is_read():
    """Verify 3m: a valid element read had its stored element's role set to
    "" afterwards; the read stayed `element`, the refusal came back None and
    a type posted. The evidence objects are frozen: the focused-input record
    and the read that carries it cannot be changed after construction, so
    the mutation itself fails and an element read holds a named element for
    its lifetime, not only at construction. A different value is a new
    record."""
    read = FocusRead.of(fx.FocusedInput(role="AXGroup", name="desktop", pid=FINDER))
    with pytest.raises(dataclasses.FrozenInstanceError):
        read.element.role = ""
    for name in ("role", "subrole", "name", "identifier", "editable", "secure", "chrome", "pid", "read_value"):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(read.element, name, None)
    for name, value in (("kind", "unnamed"), ("element", None)):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(read, name, value)
    assert (read.kind, read.element.role, read.element.named) == ("element", "AXGroup", True)
    assert fx.focus_refusal(parse_line('type "bench"'), read, secure_input=False, browser=False) is None
    # The reader's own description of a focused object is the same frozen record.
    ax = FakeAX(focused_app=FINDER, front=FINDER, focus={FINDER: ("element", finder_desktop())}, bundles=BUNDLES)
    live = InputFocus(ax).read_keys_focus()[1]
    with pytest.raises(dataclasses.FrozenInstanceError):
        live.element.role = ""
    assert live.element.role == "AXGroup" and live.element.read_value() is None
    assert fx.FocusedInput.__dataclass_params__.frozen and FocusRead.__dataclass_params__.frozen
