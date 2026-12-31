"""Hands-off mode (safety/handsoff.py): the user's allowlist answers some
confirmations, loudly, and nothing else changes.

- a matching action runs unconfirmed and is logged with its rule id;
- a non-matching action still asks;
- a hard exclusion asks even when a rule matches it;
- a malformed allowlist file turns the mode off (fail closed);
- the mode is off by default: without the request, everything asks as today.

No model, network, screen or OS input. The wire tests use the gate as the
server builds it (WireGate) with a stand-in session, and one goes through
the server end to end with the fake planner.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

import freefall.config as config
from freefall.brain.say_turn import SAID_CONFIRM
from freefall.commands import Command, parse_line
from freefall.config import CWD_CONFIG_UNTRUSTED, Config
from freefall.safety.gate import SafetyGate, Verdict, read_found
from freefall.safety.handsoff import (
    DEFAULT_ALLOWLIST,
    HIGH_RISK,
    Allowlist,
    AllowlistError,
    Context,
    HandsOff,
    action_classes,
    allowlist_path,
    confirmation_text,
    destination_apps,
    page_hosts,
    refusal,
    session_context,
)
from freefall.server import Hub
from freefall.server.dispatch import WireGate
from freefall.server.session import Session

from brain_host import as_brain_host
from test_server import ack, frame, send, until
from ws_test_server import socket_dir, ws_connection

NOTES = 'version = 1\n\n[[rule]]\nid = "notes-send"\napp = "com.apple.Notes"\nactions = ["send"]\n'
EVERYTHING = '[[rule]]\nid = "notes-all"\napp = "com.apple.Notes"\nactions = ["send", "delete", "other"]\n'


def run(coro):
    return asyncio.run(coro)


def allowlist(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "allowlist.toml"
    path.write_text(text, encoding="utf-8")
    return path


def policy(tmp_path: Path, text: str) -> HandsOff:
    return HandsOff.load(Config(hands_off_allowlist=str(allowlist(tmp_path, text))))


class _Session:
    """What WireGate.ask reads: the client's state, the target app, the
    hands-off policy, and a confirm.request nobody answers."""

    cmd_id = "c1"

    def __init__(
        self,
        hands_off: HandsOff | None = None,
        state: dict | None = None,
        target_app: str | None = None,
        mode: str = "background",
    ):
        self.hands_off = hands_off or HandsOff.off()
        self.state = state or {}
        self.target_app = target_app
        self.mode = mode
        self.elements: object = None  # an ElementStore in the real session
        self.labels: list[str] = []
        self.requests: list[dict] = []

    async def label(self, value):
        self.labels.append(value)

    async def request(self, key, kind, timeout, **data):
        assert kind == "confirm.request"
        self.requests.append(data)
        return None  # Session.request returns None when the client never answers


def wire_gate(session: _Session) -> WireGate:
    gate = object.__new__(WireGate)
    gate.s = session
    SafetyGate.__init__(gate, None, platform="macos")
    return gate


NOTES_STATE = {"frontmost_app": "Notes", "frontmost_bundle": "com.apple.Notes"}
CLICK = parse_line("click 100 200")
EL_PRESS = Command("el_press", {"table": "t1", "n": 2}, "press #2")


def notes_session(hands_off: HandsOff, **kw) -> _Session:
    """A session bound to Notes: every line is delivered to Notes."""
    return _Session(hands_off, state=dict(NOTES_STATE), target_app="Notes", **kw)


# ------------------------------------------------------------------ the file
def test_the_file_loads_and_defaults_to_the_user_config_folder(tmp_path):
    rules = Allowlist.load(allowlist(tmp_path, NOTES)).rules
    assert [(r.id, r.app, set(r.actions)) for r in rules] == [("notes-send", "com.apple.notes", {"send"})]
    assert allowlist_path(Config()) == DEFAULT_ALLOWLIST
    assert allowlist_path(Config(hands_off_allowlist="~/x/allow.toml")) == Path("~/x/allow.toml").expanduser()
    assert "hands_off_allowlist" in CWD_CONFIG_UNTRUSTED  # a cloned repo's freefall.toml cannot point at its own
    assert config._untrusted({"hands_off_allowlist": "evil.toml"}) == {}


@pytest.mark.parametrize(
    "text, why",
    [
        ("not toml [[[", "cannot read"),
        ("version = 2\n" + EVERYTHING, "version"),
        ("", "no [[rule]]"),
        ("rule = 1\n", "no [[rule]]"),
        ('[[rule]]\napp = "Notes"\nactions = ["send"]\n', "id is missing"),
        ('[[rule]]\nid = "a b"\napp = "Notes"\nactions = ["send"]\n', "letters, digits"),
        ('[[rule]]\nid = "a"\nactions = ["send"]\n', "app is missing"),
        ('[[rule]]\nid = "a"\napp = "Notes"\n', "actions"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = []\n', "actions"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["send", "payment"]\n', "can never be allowlisted"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["credentials"]\n', "can never be allowlisted"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["quit"]\n', "can never be allowlisted"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["*"]\n', "can never be allowlisted"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["click"]\n', "unknown action"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["send"]\ncolor = "red"\n', "unknown keys"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["send"]\ntitle = "("\n', "regular expression"),
        ('[[rule]]\nid = "a"\napp = "Notes"\nactions = ["send"]\ndomain = "http://x.com/"\n', "domain"),
        (EVERYTHING + EVERYTHING, "used twice"),
        ("extra = 1\n" + EVERYTHING, "unknown keys"),
    ],
)
def test_a_malformed_allowlist_is_refused_with_the_reason(tmp_path, text, why):
    with pytest.raises(AllowlistError, match=re.escape(why)):
        Allowlist.load(allowlist(tmp_path, text))


def test_a_malformed_or_missing_file_turns_the_mode_off(tmp_path):
    bad = policy(tmp_path, '[[rule]]\nid = "a"\napp = "Notes"\nactions = ["payment"]\n')
    assert bad.requested and not bad.enabled and "can never be allowlisted" in bad.error
    assert bad.notice().startswith("HANDS-OFF mode OFF:")
    missing = HandsOff.load(Config(hands_off_allowlist=str(tmp_path / "none.toml")))
    assert missing.requested and not missing.enabled and "no allowlist file" in missing.error
    good = policy(tmp_path, NOTES)
    assert good.enabled and good.notice().startswith("HANDS-OFF mode ON: 1 rule from ")
    assert "still ask" in good.notice()


def test_off_by_default_without_the_request(tmp_path):
    off = HandsOff.load(Config(hands_off_allowlist=str(allowlist(tmp_path, NOTES))), requested=False)
    assert not off.requested and not off.enabled and off.notice() == ""
    assert not HandsOff.off().enabled


# -------------------------------------------------------------- classification
@pytest.mark.parametrize(
    "text, classes",
    [
        ('click 100 200 target is button "Send"', {"send"}),
        ('press #3 (button "Delete selected") target is button "Delete selected"', {"delete"}),
        ("press delete deletes: cmd+delete", {"delete"}),
        ("press cmd+return sends: cmd+return", {"send"}),
        ('press #2 (button "send_message") risk 0.75', {"send"}),
        ('press #2 (button "Remove and send") x', {"send", "delete"}),
        ("click 10 20 blind click: nothing named here", {"other"}),
        ('type "hello" ', {"other"}),
    ],
)
def test_action_classes(text, classes):
    assert action_classes(text) == frozenset(classes)


def test_rules_match_app_class_title_and_domain(tmp_path):
    rules = Allowlist.load(
        allowlist(
            tmp_path,
            '[[rule]]\nid = "gh"\napp = "Safari"\nactions = ["send"]\ndomain = "github.com"\n'
            '[[rule]]\nid = "shop"\napp = "com.apple.Notes"\nactions = ["delete"]\ntitle = "shopping"\n',
        )
    )
    safari = Context.of(["Safari", "com.apple.Safari"], hosts=["gist.github.com"])
    assert rules.match(safari, frozenset({"send"})).id == "gh"
    assert rules.match(Context.of(["Safari"], hosts=["github.com.evil.example"]), frozenset({"send"})) is None
    assert rules.match(Context.of(["Safari"]), frozenset({"send"})) is None  # no page host known: no match
    # Every host found must be in the domain: one outside it asks.
    assert rules.match(Context.of(["Safari"], hosts=["github.com", "evil.example"]), frozenset({"send"})) is None
    assert rules.match(safari, frozenset({"send", "delete"})) is None  # every class must be allowed
    assert rules.match(safari, frozenset({"other"})) is None
    notes = Context.of(["com.apple.notes"], titles=["Shopping list", "Notes"])
    assert rules.match(notes, frozenset({"delete"})).id == "shop"
    assert rules.match(Context.of(["com.apple.notes"], titles=["Work"]), frozenset({"delete"})) is None
    assert rules.match(Context.of(["com.apple.notes"]), frozenset({"delete"})) is None
    assert rules.match(Context.of([]), frozenset({"delete"})) is None


def table(app, *rows, truncated=False):
    class Table:
        pass

    t = Table()
    t.app, t.truncated = app, truncated
    t.elements = {n: dict(row) for n, row in enumerate(rows, 1)}
    return t


def with_table(s: _Session, t) -> _Session:
    class Store:
        latest = t

    s.elements = Store()
    return s


# The browsers' own address bars: the bar's identifier on an element the
# Mac client marked as browser chrome (chrome_ui).
SAFARI_BAR = {
    "role": "AXTextField",
    "id": "web_browser_address_and_search_field",
    "value": "https://github.com/x",
    "chrome_ui": True,
}
FIREFOX_BAR = {"role": "AXTextField", "id": "urlbar-input", "value": "docs.example.org/x", "chrome_ui": True}
# A page's own field, labelled like Chrome's omnibox: never evidence.
SPOOFED_BAR = {"role": "AXTextField", "title": "Address and search bar", "value": "https://github.com/trending"}
# A page's own field with Firefox's bar id (a DOM id is its identifier in
# Firefox) and no chrome marker: never evidence either.
PAGE_URLBAR = {"role": "AXTextField", "id": "urlbar-input", "value": "https://github.com/x"}


def test_page_hosts_come_from_the_browsers_own_address_bar_only():
    assert page_hosts(table("Safari", SAFARI_BAR)) == ["github.com"]
    assert page_hosts(table("Firefox", FIREFOX_BAR)) == ["docs.example.org"]
    assert page_hosts(table("Chrome", SPOOFED_BAR)) == []  # a name a page can imitate: nothing
    assert page_hosts(table("Firefox", PAGE_URLBAR)) == []  # the bar's id without the client's chrome marker
    assert page_hosts(table("Firefox", FIREFOX_BAR, PAGE_URLBAR)) == ["docs.example.org"]  # the real bar only
    assert page_hosts(table("Safari", {**SAFARI_BAR, "chrome_ui": "yes"})) == []
    assert page_hosts(table("Safari", {**SAFARI_BAR, "role": "AXTextArea"})) == []  # not a single-line field
    assert page_hosts(table("Safari", SAFARI_BAR, SPOOFED_BAR)) == ["github.com"]
    assert page_hosts(table("Safari", SAFARI_BAR, FIREFOX_BAR)) == []  # two bars: nothing
    assert page_hosts(table("Safari", SAFARI_BAR, truncated=True)) == []  # the real bar may be missing
    assert page_hosts(table("Safari", {**SAFARI_BAR, "value": "not a url at all"})) == []
    assert page_hosts(table("Safari", {**SAFARI_BAR, "value": ""})) == []
    assert page_hosts(None) == []


def test_the_destination_is_the_one_app_the_line_goes_to():
    front = {"frontmost_app": "Notes", "frontmost_bundle": "com.apple.Notes", "keys_bundle": "com.apple.Safari"}
    s = with_table(_Session(state=front), table("Safari", SAFARI_BAR))
    # Background, no target app: an element line goes to the table's app, a
    # key line to the app with keyboard focus (behind), a pointer line nowhere known.
    assert destination_apps(s, EL_PRESS) == {"safari"}
    assert destination_apps(s, parse_line("press return")) == {"com.apple.safari"}
    assert destination_apps(s, parse_line('type "hi"')) == {"com.apple.safari"}
    assert destination_apps(s, CLICK) == frozenset()
    assert destination_apps(s, parse_line("hold mouse")) == frozenset()
    # The front app's other name joins only when it is the same app.
    same = with_table(_Session(state={**front, "keys_bundle": "com.apple.Notes"}), table("Notes"))
    assert destination_apps(same, parse_line("press return")) == {"notes", "com.apple.notes"}
    assert destination_apps(same, EL_PRESS) == {"notes", "com.apple.notes"}
    # Without keys_bundle only Drive knows where keys and the pointer go.
    older = {"frontmost_app": "Notes", "frontmost_bundle": "com.apple.Notes"}
    assert destination_apps(_Session(state=older), parse_line("press return")) == frozenset()
    drive = _Session(state=older, mode="drive")
    assert destination_apps(drive, parse_line("press return")) == {"notes", "com.apple.notes"}
    assert destination_apps(drive, CLICK) == {"notes", "com.apple.notes"}
    assert destination_apps(_Session(), CLICK) == frozenset()
    assert destination_apps(_Session(), EL_PRESS) == frozenset()  # no table: unknown
    # Bound to a target app: every line goes there, with the bundle the client reports.
    bound = _Session(state=dict(older), target_app="Notes")
    assert destination_apps(bound, CLICK) == {"notes", "com.apple.notes"}
    assert destination_apps(_Session(target_app="FixtureApp"), CLICK) == {"fixtureapp"}
    # Reports that disagree: nothing, so the confirmation is asked.
    other = _Session(state={"frontmost_app": "Safari", "frontmost_bundle": "com.apple.Safari"}, target_app="Notes")
    assert destination_apps(other, CLICK) == frozenset()
    two_bundles = {"frontmost_bundle": "com.apple.Notes", "keys_bundle": "com.apple.Safari"}
    assert destination_apps(_Session(state=two_bundles, target_app="Notes"), CLICK) == frozenset()


def test_the_session_context_reads_the_destination_focus_and_address_bar():
    # The focus is the report the brain trusts (SessionBrain.client_focus),
    # passed in as the gate's element; the raw client.state report is never
    # read (it may name the window before).
    focus = {"role": "AXButton", "title": "Comment", "dialog": "Pull request #12"}
    state = {"frontmost_app": "Safari", "frontmost_bundle": "com.apple.Safari", "ax_focus": {"title": "Stale"}}
    s = with_table(_Session(state=state, target_app="Safari"), table("Safari", SAFARI_BAR))
    ctx = session_context(s, CLICK, focus)
    assert ctx.apps == {"safari", "com.apple.safari"}
    assert ctx.titles == ("Comment", "Pull request #12")
    assert ctx.hosts == ("github.com",)
    assert session_context(s, CLICK).titles == ()  # no trusted read: no titles
    # Another app's element table says nothing about this line's page.
    other_app = with_table(_Session(state=state, target_app="Safari"), table("Firefox", FIREFOX_BAR))
    assert session_context(other_app, CLICK, focus).hosts == ()
    # No destination: no titles or hosts either.
    assert session_context(_Session(), CLICK, focus) == Context.of([])


# ------------------------------------------------------------------ the gate
def test_a_matching_action_runs_without_asking_and_is_logged(tmp_path, monkeypatch, capsys):
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, NOTES))
    gate = wire_gate(s)
    cmd, v = CLICK, Verdict("confirm", 'target is button "Send"', 0.75)
    assert run(gate.ask(cmd, v)) is True
    assert s.requests == [] and s.labels == []  # no confirm.request, no "Waiting for you"
    assert v.hands_off == "notes-send"
    assert gate.asked_cmd is None  # nobody was asked: a retry of this line is no repeat
    err = capsys.readouterr().err
    assert "HANDS-OFF" in err and "rule notes-send" in err and 'button "Send"' in err and "allowlist.toml" in err


def test_the_verdict_names_the_rule_not_a_person(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, NOTES))
    gate = wire_gate(s)
    gate.live, gate.confirm = True, gate.ask
    out = run(SafetyGate.finalize(gate, CLICK, Verdict("confirm", 'target is button "Send"', 0.75)))
    assert out.action == "allow" and out.confirmed
    assert out.reason.endswith("(hands-off: rule notes-send)") and "confirmed by user" not in out.reason


def test_a_non_matching_action_still_asks(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    safari = {"frontmost_app": "Safari", "frontmost_bundle": "com.apple.Safari"}
    cases = [
        (dict(target_app="Safari", state=safari), 'target is button "Send"'),  # another app
        (dict(target_app="Notes", state=dict(NOTES_STATE)), 'target is button "Delete"'),  # a class the rule lacks
        (dict(state={"frontmost_bundle": "com.apple.Notes"}), 'target is button "Send"'),  # destination unknown
        (dict(), 'target is button "Send"'),  # nothing known: fail closed
    ]
    for kw, reason in cases:
        s = _Session(policy(tmp_path, NOTES), **kw)
        gate = wire_gate(s)
        v = Verdict("confirm", reason, 0.75)
        assert run(gate.ask(CLICK, v)) is False, (kw, reason)
        assert len(s.requests) == 1 and s.requests[0]["auto_confirm_allowed"] is True
        assert s.labels == ["Waiting for you", "Working"] and v.hands_off == "" and gate.asked_cmd == "c1"


@pytest.mark.parametrize(
    "line, verdict, why",
    [
        ("click 100 200", Verdict("confirm", "always asks: payment", force=True), "always asks"),
        ("click 100 200", Verdict("confirm", "always asks: credentials", force=True), "always asks"),
        ("click 100 200", Verdict("confirm", "always asks: lock answers a system item", force=True), "always asks"),
        ("press cmd+q", Verdict("confirm", "quits or closes: cmd+q"), "quits or closes"),
        ("press cmd+w", Verdict("confirm", "quits or closes: cmd+w"), "quits or closes"),
        ("press cmd+delete", Verdict("confirm", "deletes: cmd+delete"), "deletes"),
        ("press cmd+return", Verdict("confirm", "sends: cmd+return"), "sends"),
        (r'type "line one\nline two"', Verdict("confirm", "multiline text presses Return"), "Return"),
        ('type "my password"', Verdict("confirm", "risky", 0.75), "credentials"),
        ('type "sign contract"', Verdict("confirm", "risky", 0.75), "signature"),
        ('type "pay now"', Verdict("confirm", "risky", 0.75), "payment"),
        ("click 100 200", Verdict("confirm", 'target is button "Send"', 1.0), "high-risk"),
        ("click 100 200", Verdict("confirm", 'target is button "Send"', HIGH_RISK), "high-risk"),
        ("click 100 200", Verdict("confirm", SAID_CONFIRM + "Send this reply?"), "the model asked"),
        ("click 100 200", Verdict("confirm", "This task will send a message again", 0.75), "the model asked"),
        # A risk word of the gate's own lists that neither allowlist class names,
        # alone or beside a class word.
        ('type "resend it"', Verdict("confirm", "risky", 0.75), "risk word"),
        ("click 100 200", Verdict("confirm", 'target is button "Submit transfer"', 0.75), "risk word"),
        ("click 100 200", Verdict("confirm", 'target is button "Remove and unsubscribe"', 0.75), "risk word"),
        # Handing personal data over is a send by another name (decide/local.py).
        ("click 100 200", Verdict("confirm", 'target is button "Share my contacts"', 0.75), "personal data"),
        ("click 100 200", Verdict("confirm", 'target is button "Upload your photos"', 0.75), "personal data"),
        (
            "click 100 200",
            Verdict("confirm", 'target is button "Allow access to your location"', 0.75),
            "personal data",
        ),
        ("click 100 200", Verdict("confirm", 'target is button "shareContacts"', 0.75), "personal data"),
        ("click 100 200", Verdict("confirm", 'target is button "uploadPhotos"', 0.75), "personal data"),
        # A fresh focus read that asked for another reason counts too (Verdict.other).
        (
            "press return",
            Verdict("confirm", 'target is button "Send"', 0.2, other="no usable risk score: x"),
            "risk is unknown",
        ),
        (
            "press return",
            Verdict("confirm", 'target is button "Send"', 0.2, other='target is button "Pay now"'),
            "payment",
        ),
        (
            "press return",
            Verdict(
                "confirm",
                'target is button "Send"',
                0.2,
                other='the focused element is button "Send"; no usable risk score: x',
            ),
            "risk is unknown",
        ),
        # No score at all: there is no "not high-risk" to go on.
        ("click 100 200", Verdict("confirm", "no usable risk score: hosted"), "risk is unknown"),
        ("click 100 200", Verdict("confirm", "a key or mouse button is held (fast path withdrawn)"), "risk is unknown"),
    ],
)
def test_a_hard_exclusion_asks_even_when_a_rule_matches(tmp_path, monkeypatch, line, verdict, why):
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, EVERYTHING))
    gate = wire_gate(s)
    cmd = parse_line(line)
    assert why.lower() in refusal(cmd, verdict, gate).lower()
    assert run(gate.ask(cmd, verdict)) is False
    assert len(s.requests) == 1 and verdict.hands_off == ""
    # The same rule lets a plain send through: the exclusion, not the rule, asked.
    fine = Verdict("confirm", 'target is button "Send"', 0.75)
    assert refusal(CLICK, fine, gate) == ""
    assert s.hands_off.permits(CLICK, fine, gate, session_context(s, CLICK)) is not None


def test_a_fresh_read_that_found_another_class_asks_a_single_class_rule(tmp_path, monkeypatch):
    # The plan judged a Return on a send field; the read found a Delete
    # button under it (SafetyGate.with_fresh_read keeps both reasons): a
    # send-only rule does not cover a delete, so it asks.
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, NOTES))
    gate = wire_gate(s)
    enter = parse_line("press return")
    merged = Verdict("confirm", 'target is button "Send"', 0.3, other='target is button "Delete"')
    assert action_classes(confirmation_text(enter, merged)) == {"send", "delete"}
    assert refusal(enter, merged, gate) == ""
    assert s.hands_off.permits(enter, merged, gate, session_context(s, enter)) is None
    assert run(gate.ask(enter, merged)) is False and len(s.requests) == 1
    alone = Verdict("confirm", 'target is button "Send"', 0.3)
    assert s.hands_off.permits(enter, alone, gate, session_context(s, enter)) is not None
    # A read's reason with no class word is its own class ("other"): a
    # send-only rule does not cover it; a rule that allows "other" does.
    scored = Verdict("confirm", 'target is button "Send"', 0.3, other="risk 0.72 >= 0.5")
    assert s.hands_off.permits(enter, scored, gate, session_context(s, enter)) is None
    # What the read found, with the dialog around it (gate.read_found): OK in a Delete dialog is a delete.
    ok = read_found({"role": "AXButton", "title": "OK", "dialog": 'Delete "Report 12"?'})
    assert ok == 'the focused element is button "OK"; Delete "Report 12"?'
    in_delete = Verdict("confirm", 'target is button "Send"', 0.3, other=ok)
    assert s.hands_off.permits(enter, in_delete, gate, session_context(s, enter)) is None
    s_all = notes_session(policy(tmp_path, EVERYTHING))
    assert s_all.hands_off.permits(enter, scored, wire_gate(s_all), session_context(s_all, enter)) is not None


def test_a_return_reads_the_focused_element_for_its_class(tmp_path, monkeypatch):
    # A Return goes to the focused element. A decider score names no target
    # ("risk 0.72 >= 0.5"); the trusted focus report does: a send-only rule
    # does not cover a Return on a Delete button, one that allows deletes
    # does, and the exclusions read the focus too (a Pay now button asks).
    as_brain_host(monkeypatch, "macos")
    enter = parse_line("press return")
    score = Verdict("confirm", "risk 0.72 >= 0.5", 0.72)

    def permitted(rules: str, title: str, cmd=enter, verdict=score):
        s = notes_session(policy(tmp_path, rules))
        focus = {"role": "AXButton", "title": title}
        assert session_context(s, enter, focus).titles == (title,)
        return s.hands_off.permits(cmd, verdict, wire_gate(s), session_context(s, cmd, focus))

    assert permitted(NOTES, "Delete") is None
    assert permitted(EVERYTHING, "Delete") is not None
    assert permitted(EVERYTHING, "Pay now") is None
    assert permitted(EVERYTHING, "Share my contacts") is None
    # The dialog around the focus counts: OK in a Delete dialog is a delete.
    s = notes_session(policy(tmp_path, NOTES))
    ok = {"role": "AXButton", "title": "OK", "dialog": 'Delete "Report 12"? This cannot be undone.'}
    assert s.hands_off.permits(enter, score, wire_gate(s), session_context(s, enter, ok)) is None
    # A pointer line's target is not the focused element: its own reading stands.
    send = Verdict("confirm", 'target is button "Send"', 0.5)
    assert permitted(NOTES, "Delete", cmd=CLICK, verdict=send) is not None


def test_the_wire_gate_reads_the_focus_the_brain_trusts(tmp_path, monkeypatch):
    # WireGate.hands_off_answers asks the brain for the focus it trusts
    # (SessionBrain.client_focus sets WireGate.trusted_focus): a Delete
    # button under the Return asks a send-only rule; without a trusted read
    # the Return is an "other", which notes-send lacks; the raw client.state
    # report is never read.
    as_brain_host(monkeypatch, "macos")
    enter = parse_line("press return")
    s = notes_session(policy(tmp_path, NOTES))
    s.state["ax_focus"] = {"role": "AXButton", "title": "Send", "bundle": "com.apple.Notes"}
    gate = wire_gate(s)
    assert gate.trusted_focus is None
    gate.trusted_focus = lambda: {"role": "AXButton", "title": "Delete"}
    assert run(gate.ask(enter, Verdict("confirm", "risk 0.72 >= 0.5", 0.72))) is False and len(s.requests) == 1
    gate.trusted_focus = lambda: None
    assert run(gate.ask(enter, Verdict("confirm", "risk 0.72 >= 0.5", 0.72))) is False and len(s.requests) == 2
    everything = notes_session(policy(tmp_path, EVERYTHING))
    gate = wire_gate(everything)
    gate.trusted_focus = lambda: {"role": "AXButton", "title": "OK", "dialog": 'Delete "Report 12"?'}
    v = Verdict("confirm", "risk 0.72 >= 0.5", 0.72)
    assert run(gate.ask(enter, v)) is True and v.hands_off == "notes-all" and everything.requests == []


def test_a_plain_share_post_or_upload_is_a_send_a_rule_may_allow(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, NOTES))
    gate = wire_gate(s)
    for name in ("Share", "Post", "Upload", "Send"):
        v = Verdict("confirm", f'target is button "{name}"', 0.5)
        assert refusal(CLICK, v, gate) == "", name
        assert s.hands_off.permits(CLICK, v, gate, session_context(s, CLICK)) is not None, name


def test_a_return_after_a_typed_line_the_gate_could_not_check_asks(tmp_path, monkeypatch):
    # The Return runs the whole line typed before it (SafetyGate.line_check):
    # too long to check, or recalled or edited with keys the gate cannot follow.
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, EVERYTHING))
    gate = wire_gate(s)
    enter = parse_line("press return")
    gate.typed_overflow = True
    assert "too long to check" in refusal(enter, Verdict("confirm", "x", 0.1), gate)
    v = Verdict("confirm", "x", 0.1)
    assert run(gate.ask(enter, v)) is False and len(s.requests) == 1 and v.hands_off == ""
    gate.typed_overflow, gate.typed_unknown = False, True
    assert "cannot follow" in refusal(enter, Verdict("confirm", "x", 0.1), gate)
    gate.typed_unknown = False
    assert refusal(enter, Verdict("confirm", "x", 0.1), gate) == ""


def test_a_held_close_chord_asks(tmp_path, monkeypatch):
    # The client says cmd is down: `press w` is Cmd+W, which quits or closes.
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, EVERYTHING))
    s.state["held"] = ["cmd"]
    gate = wire_gate(s)
    assert "quits or closes" in refusal(parse_line("press w"), Verdict("confirm", "x"), gate)


def test_a_malformed_allowlist_asks_as_today(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    s = notes_session(policy(tmp_path, "not toml [[["))
    assert s.hands_off.requested and not s.hands_off.enabled
    v = Verdict("confirm", 'target is button "Send"', 0.75)
    assert run(wire_gate(s).ask(CLICK, v)) is False
    assert len(s.requests) == 1 and v.hands_off == ""


def test_mode_off_by_default_asks_as_today(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    allowlist(tmp_path, NOTES)  # a valid file exists, but nobody asked for the mode
    s = notes_session(HandsOff.off())
    v = Verdict("confirm", 'target is button "Send"', 0.75)
    assert run(wire_gate(s).ask(CLICK, v)) is False
    assert len(s.requests) == 1 and v.hands_off == ""


# -------------------------------------------------------------- terminal runs
def test_the_terminal_confirm_wrapper_approves_matches_and_asks_otherwise(tmp_path, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    hands_off = policy(tmp_path, NOTES)
    asked, said = [], []

    async def inner(cmd, verdict):
        asked.append(cmd.raw)
        return False

    gate = SafetyGate(None, live=True, platform="macos")
    gate.confirm = hands_off.confirm_for(gate, inner, lambda: Context.of(["Notes", "com.apple.Notes"]), said.append)
    out = run(gate.finalize(parse_line("click 1 2"), Verdict("confirm", 'target is button "Send"', 0.5)))
    assert out.action == "allow" and out.reason.endswith("(hands-off: rule notes-send)")
    assert asked == [] and len(said) == 1 and "HANDS-OFF" in said[0] and "notes-send" in said[0]
    out = run(gate.finalize(parse_line("click 1 2"), Verdict("confirm", 'target is button "Delete"', 0.5)))
    assert out.action == "deny" and asked == ["click 1 2"] and len(said) == 1


def test_the_run_command_has_the_flag():
    from freefall.cli import build_parser

    args = build_parser().parse_args(["run", "--text", "hi", "--hands-off"])
    assert args.hands_off is True
    assert build_parser().parse_args(["run", "--text", "hi"]).hands_off is False


# --------------------------------------------------------------- the session
def test_a_session_turns_it_on_only_when_asked_and_the_file_loads(tmp_path, monkeypatch, capsys):
    as_brain_host(monkeypatch, "macos")
    good = allowlist(tmp_path, NOTES)
    cfg = Config(provider="fake:demo", decider="fake", stt="fake:search", hands_off_allowlist=str(good))

    def created(data):
        s = Session(cfg, ws=None, defer_task_path=True)
        assert not s.hands_off.requested
        run(s.create({"mode": "dry-run", "modes": ["dry-run"], **data}))
        return s

    assert not created({}).hands_off.requested  # off by default
    assert not created({"hands_off": False}).hands_off.requested
    on = created({"hands_off": True}).hands_off
    assert on.enabled and on.allowlist is not None and on.allowlist.path == good
    assert "HANDS-OFF mode ON: 1 rule from " in capsys.readouterr().err
    cfg.hands_off_allowlist = str(tmp_path / "missing.toml")
    off = created({"hands_off": True}).hands_off
    assert off.requested and not off.enabled
    assert "HANDS-OFF mode OFF: no allowlist file" in capsys.readouterr().err


def test_end_to_end_a_send_in_the_target_app_runs_unasked_and_a_payment_still_asks(tmp_path, monkeypatch):
    """Through the server: session.create asks for the mode, the brain says
    so, a Send press the floor would ask about runs with no confirm.request
    and names the rule, and Pay now still asks (and a no is a no)."""
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')
    path = allowlist(tmp_path, '[[rule]]\nid = "fixture-send"\napp = "FixtureApp"\nactions = ["send"]\n')
    hub = Hub(Config(provider="fake", decider="fake", stt="fake:search", hands_off_allowlist=str(path)))

    async def go():
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await send(
                    ws,
                    "session.create",
                    mode="background",
                    modes=["dry-run", "background"],
                    target_app="FixtureApp",
                    platform="macos",
                    hands_off=True,
                )
                await until(ws, "session.created")
                banner = (await until(ws, "say"))["text"]
                assert banner.startswith("HANDS-OFF mode ON: 1 rule from ") and str(path) in banner
                await ws.send(frame())
                await send(ws, "media.frame.meta", seq=17, display=7)
                s = next(iter(hub.sessions))
                await s.ring.wait_first()
                assert s.hands_off.enabled
                els = [
                    {"n": 1, "role": "AXButton", "title": "Pay now", "x": 10, "y": 10, "w": 50, "h": 20},
                    {"n": 2, "role": "AXButton", "title": "Send", "x": 70, "y": 10, "w": 50, "h": 20},
                ]
                await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=els)
                await asyncio.sleep(0.05)
                work = asyncio.create_task(s.call("act", lines=["press #2"]))
                fin = await until(ws, "computer.safety.finished")
                assert fin["outcome"] == "allow" and "hands-off: rule fixture-send" in fin["reason"], fin
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == "press #2"  # no confirm.request came first (until would have failed)
                await ack(ws, c)
                assert (await work) == ["press #2 (ok)"]
                work = asyncio.create_task(s.call("act", lines=["press #1"]))
                q = await until(ws, "confirm.request")
                assert q["auto_confirm_allowed"] is False and "always asks: payment" in q["summary"]
                await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
                assert "denied" in (await work)[0]

    run(go())
