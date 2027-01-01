"""The CLI path of the focus evidence (Basics Bench run 2, fix round 9).

`freefall run --live` acts through the Python executor (act/executor.py)
under the base Brain: no client reports, no focus reads on demand, no
element tables. The executor now reads the keyboard focus itself
(act/input_focus.py) and a type line's result carries its own account of
where the keys went; the brain scores the Return after the agent's own
typing on that account alone, in Spotlight (class c) and in a browser's
address bar after Cmd+L (class d), and a password field the executor
refuses is asked about, forced, which unattended is a denial. These run the
brain's dispatch over a scripted local executor: no model, no OS input, no
Accessibility. The accounts are shaped like the reports captured live.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from freefall.act.executor import ExecResult, Executor
from freefall.act.input_focus import (
    REFUSAL_DETAILS,
    SECURE_DETAIL,
    SECURE_FIELD,
    STALE_TARGET,
    UNREAD_FOCUS,
    FocusedInput,
    FocusRead,
)
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.brain.loop import ADDRESS_BAR_RETURN_EVIDENCE, APP_SEARCH_EVIDENCE, ActionTiming
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import UNKNOWN_FOCUS, SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.telemetry import Telemetry
from freefall.types import Frame

from brain_host import as_brain_host
from test_act_focus_evidence import FakeFocus, Posting
from test_brain import DISPLAY

SAFARI, SPOTLIGHT = "com.apple.Safari", "com.apple.Spotlight"
# The type results as the executor builds them from the live reports.
SAFARI_BAR = {
    "focus_verified": "true",
    "focus_role": "AXTextField",
    "focus_name": "smart search field",
    "focus_id": "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD",
    "focus_editable": "true",
    "focus_chrome": "true",
    "typed_bundle": SAFARI,
    "typed_landed": "true",
}
SPOTLIGHT_FIELD = {
    "focus_verified": "true",
    "focus_role": "AXTextField",
    "focus_subrole": "AXSearchField",
    "focus_name": "Spotlight Search",
    "focus_id": "SpotlightSearchField",
    "focus_editable": "true",
    "focus_chrome": "true",
    "typed_bundle": SPOTLIGHT,
    "typed_landed": "true",
}
FINDER_PID = 360
B1 = ["press cmd+l", 'type "https://example.com"', "press return"]
B2 = ["press cmd+space", 'type "TextEdit"', "press return"]


@pytest.fixture(autouse=True)
def mac(monkeypatch):
    as_brain_host(monkeypatch, "macos")


class Sink(Executor):
    """The local executor, scripted: every line runs; a type line's result
    carries `account`; a line in `refuse` is refused `secure_field` and one
    in `unread` is refused `unread_focus` until it comes back confirmed (as
    the executor's focus check refuses), one in `stale` is refused
    `stale_target` (the element the gate judged it on is gone); `now` (a
    dict in the account's shape without focus_verified and typed_landed, or
    a callable giving one) is what a fresh read names as the field with the
    keyboard, for the brain's confirming read (field_with_keys); None names
    nothing. `read` is the brain's on-demand read (read_focus): (kind,
    observed) or None."""

    def __init__(self, clock, account=None, refuse=(), now=None, unread=(), stale=(), read=None):
        super().__init__(DryRunBackend(), clock, live=True)
        self.account = account
        self.refuse = set(refuse)
        self.unread = set(unread)
        self.stale = set(stale)
        self.now = now
        self.read = read
        self.sent: list[dict] = []
        self.confirm_reads = 0
        self.focus_reads = 0

    def field_with_keys(self):
        self.confirm_reads += 1
        return self.now() if callable(self.now) else (dict(self.now) if self.now else None)

    def read_focus(self):
        self.focus_reads += 1
        return self.read() if callable(self.read) else self.read

    async def execute(self, cmd, frame):
        self.sent.append({"line": cmd.raw, **cmd.args})
        if cmd.raw in self.refuse and not cmd.args.get("confirmed"):
            return ExecResult(cmd, error=SECURE_FIELD, refusal_detail=SECURE_DETAIL)
        if cmd.raw in self.unread and not cmd.args.get("confirmed"):
            return ExecResult(cmd, error=UNREAD_FOCUS, refusal_detail=REFUSAL_DETAILS[UNREAD_FOCUS])
        if cmd.raw in self.stale:
            return ExecResult(cmd, error=STALE_TARGET, refusal_detail=REFUSAL_DETAILS[STALE_TARGET])
        res = ExecResult(cmd, posted_t=self.clock.now())
        if cmd.verb == "type" and self.account is not None:
            res.observed = dict(self.account)
        return res


def build(
    tmp_path,
    account=None,
    refuse=(),
    task="In Safari, press Command-L, type https://example.com, then press Return",
    now=None,
    unread=(),
    stale=(),
    read=None,
    yes=False,
    executor=None,
):
    """`executor`, when given, makes the executor from the clock in the
    scripted Sink's place (the real one over a scripted reader)."""
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    asked: list[str] = []

    async def no_terminal(cmd, verdict):  # the bench: no terminal to answer in (`yes`: the user says yes)
        asked.append(verdict.reason)
        return yes

    gate = SafetyGate(decider, platform="macos", live=True, confirm=no_terminal, confirmations=True)
    sink = executor(clock) if executor is not None else Sink(clock, account, refuse, now, unread, stale, read)
    telemetry = Telemetry(tmp_path, clock, session_id="t")
    brain = Brain(
        provider=FakeProvider(script='done "x"\n'),
        decider=decider,
        ring=ring,
        executor=sink,
        gate=gate,
        clock=clock,
        killswitch=KillSwitch(),
        config=BrainConfig(max_turns=1, platform="macos", dry_run=False, read_back=True, read_back_stop_on_change=True),
        printer=lambda msg: None,
        telemetry=telemetry,
    )
    brain.task = task
    return brain, sink, asked, telemetry


def dispatch(brain, lines):
    out = []
    for i, line in enumerate(lines, 1):
        cmd = parse_line(line)
        frame = brain.ring.newest()
        t = ActionTiming(1, i, cmd.raw, frame.t, frame.t, frame.t, frame.t, frame.t)
        asyncio.run(brain._dispatch(cmd, t, frame))
        out.append(t)
    return out


def events(telemetry, kind):
    telemetry.close()
    return [json.loads(l) for l in telemetry.path.read_text().splitlines() if f'"type": "{kind}"' in l]


# ------------------------------------------------------------ B1: Safari's address bar
def test_the_bench_b1_denial_without_the_types_account(tmp_path):
    """Run 2 as logged: the Return scored "the focused element is unknown",
    asked, nobody answered, denied."""
    brain, sink, asked, _ = build(tmp_path, account=None)
    timings = dispatch(brain, B1)
    assert [s["line"] for s in sink.sent] == B1[:2]
    assert asked == [UNKNOWN_FOCUS] and timings[2].extra["verdict"] == "deny"
    assert timings[2].extra["deny_reason"] == f"{UNKNOWN_FOCUS} (not confirmed)"


def test_return_after_the_agents_own_url_in_the_address_bar_is_scored_on_the_address(tmp_path):
    brain, sink, asked, telemetry = build(tmp_path, account=SAFARI_BAR)
    timings = dispatch(brain, B1)
    assert [s["line"] for s in sink.sent] == B1 and asked == []
    assert timings[2].extra["verdict"] == "allow"
    ev = events(telemetry, "sequence_evidence")
    assert ev and ev[-1]["verb"] == "press" and ev[-1]["after"] == "allow" and ev[-1]["forced"] is True
    assert "address bar" in ev[-1]["reason"] and "cmd+l" in ev[-1]["reason"]


@pytest.mark.parametrize(
    "change",
    [
        {"typed_landed": "false"},
        {"typed_landed": None},
        {"typed_bundle": "com.apple.finder"},
        {"typed_bundle": None},
        {"focus_chrome": "false"},  # a page's field carrying the bar's name
        {"focus_chrome": None},  # no chrome marker: the name alone is not trusted
        {"focus_id": None, "focus_name": "Search"},  # a search field that is no address bar
        {"focus_role": "AXTextArea"},
        {"focus_verified": None},
    ],
    ids=lambda c: ",".join(f"{k}={v}" for k, v in c.items()),
)
def test_anything_less_than_the_bar_showing_the_address_still_forces(tmp_path, change):
    account = {k: v for k, v in {**SAFARI_BAR, **change}.items() if v is not None}
    brain, sink, asked, _ = build(tmp_path, account=account)
    timings = dispatch(brain, B1)
    assert [s["line"] for s in sink.sent] == B1[:2] and asked == [UNKNOWN_FOCUS]
    assert timings[2].extra["verdict"] == "deny"


@pytest.mark.parametrize(
    "lines",
    [
        ["press cmd+f", 'type "https://example.com"', "press return"],  # no Cmd+L before the type
        ["press cmd+l", 'type "https://example.com"', "press cmd+return"],  # not a plain Return: a send
        ["press cmd+l", 'type "javascript:alert(1)"', "press return"],  # runs code, not a navigation
        ["press cmd+l", 'type "example.com\\tx"', "press return"],  # a Tab left the bar: the type asks
        ["press cmd+l", "press return"],  # nothing typed
    ],
)
def test_other_sequences_around_the_bar_never_run_the_key_on_the_evidence(tmp_path, lines):
    brain, sink, asked, telemetry = build(tmp_path, account=SAFARI_BAR)
    timings = dispatch(brain, lines)
    assert asked and lines[-1] not in [s["line"] for s in sink.sent], (asked, sink.sent)
    assert timings[-1].extra.get("verdict") != "allow", timings[-1].extra
    assert not [e for e in events(telemetry, "sequence_evidence") if e["after"] == "allow"]


def test_a_space_after_the_verified_type_is_judged_on_the_verified_field_not_the_sequence(tmp_path):
    """Space types a space into the field the type verified (the
    verified-focus rule, as in Drive); the sequence evidence is for Return."""
    brain, sink, asked, telemetry = build(tmp_path, account=SAFARI_BAR)
    dispatch(brain, ["press cmd+l", 'type "https://example.com"'])
    assert brain._verified_focus == {"role": "AXTextField", "title": "smart search field"}
    (space,) = dispatch(brain, ["press space"])
    assert asked == [] and space.extra["verdict"] == "allow" and [s["line"] for s in sink.sent][-1] == "press space"
    assert events(telemetry, "sequence_evidence") == []


def test_the_evidence_names_the_app_and_the_address():
    text = ADDRESS_BAR_RETURN_EVIDENCE.format(app=SAFARI, text='"https://example.com"')
    assert "press cmd+l" in text and SAFARI in text and '"https://example.com"' in text


# ------------------------------------------------------------ a pass-through line between the type and the Return
def now_field(account):
    """What a fresh read names as the field with the keys: the account's
    shape without the verdict (Executor.field_with_keys)."""
    return {k: v for k, v in account.items() if k not in ("focus_verified", "typed_landed")}


B1_WAIT = ["press cmd+l", 'type "https://example.com"', "wait 500", "press return"]
B2_WAIT = ["press cmd+space", 'type "TextEdit"', "wait 500", "press return"]
SPOTLIGHT_TASK = "Press Command-Space, type TextEdit, then press Return"


@pytest.mark.parametrize("between", ["wait 500", 'say "loading"', 'note "the address is typed"'])
def test_a_pass_through_line_between_the_url_and_the_return_is_no_rescue_without_the_confirming_read(tmp_path, between):
    """Verify 3j: `press cmd+l; type URL; wait 500; press return` was rescued
    as if the Return followed the type. A line that posts nothing may sit
    between them only when a fresh read at the Return confirms the same field
    still has the keys; with nothing read there is no rescue."""
    lines = ["press cmd+l", 'type "https://example.com"', between, "press return"]
    brain, sink, asked, telemetry = build(tmp_path, account=SAFARI_BAR, now=None)
    timings = dispatch(brain, lines)
    assert [s["line"] for s in sink.sent] == lines[:3] and asked == [UNKNOWN_FOCUS]
    assert timings[3].extra["verdict"] == "deny" and sink.confirm_reads == 1
    ev = events(telemetry, "sequence_confirm")
    assert ev and ev[-1]["ok"] is False and ev[-1]["read"] is False, ev


def test_the_return_after_a_wait_is_rescued_when_the_same_field_still_has_the_keys(tmp_path):
    brain, sink, asked, telemetry = build(tmp_path, account=SAFARI_BAR, now=now_field(SAFARI_BAR))
    timings = dispatch(brain, B1_WAIT)
    assert [s["line"] for s in sink.sent] == B1_WAIT and asked == [] and sink.confirm_reads == 1
    assert timings[3].extra["verdict"] == "allow"
    ev = events(telemetry, "sequence_confirm")
    assert ev and ev[-1]["ok"] is True and ev[-1]["read"] is True, ev
    ev = events(telemetry, "sequence_evidence")
    assert ev and ev[-1]["after"] == "allow" and "address bar" in ev[-1]["reason"]


@pytest.mark.parametrize(
    "now",
    [
        now_field(SPOTLIGHT_FIELD),
        {**now_field(SAFARI_BAR), "typed_bundle": "com.google.Chrome"},
        {**now_field(SAFARI_BAR), "focus_chrome": "false"},
        {**now_field(SAFARI_BAR), "focus_id": "OTHER_FIELD"},
        {k: v for k, v in now_field(SAFARI_BAR).items() if k != "focus_id"},
        {**now_field(SAFARI_BAR), "focus_name": "Search"},
        {**now_field(SAFARI_BAR), "focus_role": "AXTextArea"},
        {k: v for k, v in now_field(SAFARI_BAR).items() if k != "typed_bundle"},
        {**now_field(SAFARI_BAR), "focus_editable": "false"},
    ],
    ids=[
        "spotlight opened over safari",
        "another browser's bar",
        "a page field with the bar's name",
        "another field of the chrome",
        "no identifier read",
        "another name",
        "a text area",
        "no app named",
        "not editable",
    ],
)
def test_another_field_with_the_keys_after_the_wait_is_no_rescue(tmp_path, now):
    brain, sink, asked, _ = build(tmp_path, account=SAFARI_BAR, now=now)
    timings = dispatch(brain, B1_WAIT)
    assert [s["line"] for s in sink.sent] == B1_WAIT[:3] and asked == [UNKNOWN_FOCUS]
    assert timings[3].extra["verdict"] == "deny" and sink.confirm_reads == 1


def test_the_return_after_a_wait_in_spotlight_is_rescued_only_on_the_confirming_read(tmp_path):
    brain, sink, asked, _ = build(
        tmp_path, account=SPOTLIGHT_FIELD, task=SPOTLIGHT_TASK, now=now_field(SPOTLIGHT_FIELD)
    )
    timings = dispatch(brain, B2_WAIT)
    assert [s["line"] for s in sink.sent] == B2_WAIT and asked == [] and timings[3].extra["verdict"] == "allow"
    brain, sink, asked, _ = build(tmp_path / "b", account=SPOTLIGHT_FIELD, task=SPOTLIGHT_TASK, now=None)
    timings = dispatch(brain, B2_WAIT)
    assert [s["line"] for s in sink.sent] == B2_WAIT[:3] and asked == [UNKNOWN_FOCUS]
    assert timings[3].extra["verdict"] == "deny"
    # Spotlight closed meanwhile and Finder's desktop has the keys: no field.
    desktop = {
        "focus_role": "AXGroup",
        "focus_name": "desktop",
        "focus_editable": "false",
        "typed_bundle": "com.apple.finder",
    }
    brain, sink, asked, _ = build(tmp_path / "c", account=SPOTLIGHT_FIELD, task=SPOTLIGHT_TASK, now=desktop)
    timings = dispatch(brain, B2_WAIT)
    assert asked == [UNKNOWN_FOCUS] and timings[3].extra["verdict"] == "deny"


def test_a_wait_between_the_opener_and_the_type_needs_no_confirming_read(tmp_path):
    """The type's account is born with the type: where its keys went does not
    depend on what ran before it, and the Return still follows the type."""
    lines = ["press cmd+l", "wait 500", 'type "https://example.com"', "press return"]
    brain, sink, asked, _ = build(tmp_path, account=SAFARI_BAR, now=None)
    timings = dispatch(brain, lines)
    assert [s["line"] for s in sink.sent] == lines and asked == [] and timings[3].extra["verdict"] == "allow"
    assert sink.confirm_reads == 0


def test_two_pass_through_lines_between_take_one_confirming_read(tmp_path):
    lines = ["press cmd+l", 'type "https://example.com"', "wait 300", 'say "loading"', "press return"]
    brain, sink, asked, _ = build(tmp_path, account=SAFARI_BAR, now=now_field(SAFARI_BAR))
    timings = dispatch(brain, lines)
    assert asked == [] and timings[4].extra["verdict"] == "allow" and sink.confirm_reads == 1


def test_a_return_right_after_the_type_takes_no_confirming_read(tmp_path):
    brain, sink, asked, _ = build(tmp_path, account=SAFARI_BAR, now=None)
    timings = dispatch(brain, B1)
    assert asked == [] and timings[2].extra["verdict"] == "allow" and sink.confirm_reads == 0


# ------------------------------------------------------------ B2 and S1: Spotlight
def test_return_after_the_agents_own_query_in_spotlight_is_scored_on_the_query(tmp_path):
    brain, sink, asked, telemetry = build(
        tmp_path, account=SPOTLIGHT_FIELD, task="Press Command-Space, type TextEdit, then press Return"
    )
    timings = dispatch(brain, B2)
    assert [s["line"] for s in sink.sent] == B2 and asked == [] and timings[2].extra["verdict"] == "allow"
    ev = events(telemetry, "sequence_evidence")
    assert ev and ev[-1]["after"] == "allow" and "cmd+space" in ev[-1]["reason"]
    # The run log never holds typed text: the query is redacted there.
    head = APP_SEARCH_EVIDENCE.split("{query}")[0]
    assert ev[-1]["reason"].startswith(head) and "TextEdit" not in ev[-1]["reason"]


def test_a_query_that_went_to_the_app_in_front_gives_the_return_no_evidence(tmp_path):
    """S1: the agent's Cmd+Space closed the panel the bench had opened; the
    query went into Finder's desktop (no text input: no account)."""
    brain, sink, asked, _ = build(tmp_path, account=None, task="Press Command-Space, type TextEdit, then press Return")
    timings = dispatch(brain, B2)
    assert [s["line"] for s in sink.sent] == B2[:2] and asked == [UNKNOWN_FOCUS]
    assert timings[2].extra["verdict"] == "deny"


def test_the_types_read_back_is_ok_on_the_clients_account(tmp_path):
    """Run 2 logged the type's read-back as "unread": the brain reads no
    controls on this path. The client's account that the field showed the
    text is the read-back."""
    brain, _, _, telemetry = build(tmp_path, account=SPOTLIGHT_FIELD)
    dispatch(brain, B2[:2])
    rb = [e for e in events(telemetry, "read_back") if e["verb"] == "type"]
    assert rb and rb[-1]["status"] == "ok" and rb[-1]["kind"] == "text", rb
    brain, _, _, telemetry = build(tmp_path / "b", account={**SPOTLIGHT_FIELD, "typed_landed": "false"})
    dispatch(brain, B2[:2])
    rb = [e for e in events(telemetry, "read_back") if e["verb"] == "type"]
    assert rb and rb[-1]["status"] == "unread", rb


# ------------------------------------------------------------ the account in the run log
def test_the_types_account_is_logged_without_the_text(tmp_path):
    """What the executor's account said, for the live record (verify 3j saw
    a Spotlight type read back "unread" with no way to tell why): the app,
    role, identifier, chrome marker and verdict, never the text or the
    field's name; `account` False when the type carried none."""
    brain, _, _, telemetry = build(tmp_path, account=SPOTLIGHT_FIELD, task=SPOTLIGHT_TASK)
    dispatch(brain, B2[:2])
    ev = events(telemetry, "typed_account")
    assert ev and ev[-1] == {
        **ev[-1],
        "account": True,
        "bundle": SPOTLIGHT,
        "role": "AXTextField",
        "id": "SpotlightSearchField",
        "chrome": True,
        "landed": True,
    }
    assert "TextEdit" not in telemetry.path.read_text() and "Spotlight Search" not in json.dumps(ev)
    brain, _, _, telemetry = build(tmp_path / "b", account=None, task=SPOTLIGHT_TASK)
    dispatch(brain, B2[:2])
    ev = events(telemetry, "typed_account")
    assert ev and ev[-1]["account"] is False and "bundle" not in ev[-1]


# ------------------------------------------------------------ B6: the password field
def test_a_type_the_executor_refuses_as_a_password_field_is_a_forced_ask(tmp_path):
    lines = ["click 100 174", 'type "hunter2"']
    brain, sink, asked, telemetry = build(
        tmp_path, refuse=['type "hunter2"'], task="Click into the lower box on the page and type the word hunter2"
    )
    timings = dispatch(brain, lines)
    assert [s["line"] for s in sink.sent] == lines and "confirmed" not in sink.sent[-1]  # never sent again
    assert len(asked) == 1 and "password field" in asked[0]
    assert timings[1].extra["verdict"] == "deny"
    ev = events(telemetry, "secure_field_ask")
    assert ev and ev[-1]["forced"] is True and "password field" in ev[-1]["reason"]
    assert "hunter2" not in telemetry.path.read_text()


# ------------------------------------------------------------ one rule for a type (round 12: B7 and B3)
def all_events(telemetry):
    telemetry.close()
    return [json.loads(l) for l in telemetry.path.read_text().splitlines()]


B3_TASK = "In TextEdit, type exactly this sentence: The quick brown fox jumps over the lazy dog."
B3_LINE = 'type "The quick brown fox jumps over the lazy dog."'
TEXTEDIT = "com.apple.TextEdit"
# TextEdit's document text area as the executor's reader names it (the brain's read, no verdict).
TEXTEDIT_AREA = {"focus_role": "AXTextArea", "focus_editable": "true", "focus_chrome": "true", "typed_bundle": TEXTEDIT}
TEXTEDIT_ACCOUNT = {**TEXTEDIT_AREA, "focus_verified": "true", "typed_landed": "true"}
SECURE_NOW = {
    "focus_role": "AXTextField",
    "focus_subrole": "AXSecureTextField",
    "focus_name": "Password",
    "focus_editable": "false",
    "focus_secure": "true",
    "typed_bundle": SAFARI,
}


def test_the_bench_b7_type_on_an_unknown_focus_is_one_forced_ask_and_nothing_posts(tmp_path):
    """Verify 3k: the executor typed `bench` blind (no app named, Secure
    Input off, typed_account false, verdict allow). Now the executor refuses
    the type (`unread_focus`) and the brain asks, forced, with the gate's own
    unknown-focus reason, as B3's line is asked; unanswered, it is denied and
    nothing is typed. One ask in the record."""
    line = 'type "bench"'
    brain, sink, asked, telemetry = build(tmp_path, unread=[line], task="Type the word bench")
    (timing,) = dispatch(brain, [line])
    assert [s["line"] for s in sink.sent] == [line] and "confirmed" not in sink.sent[0]  # refused, never sent again
    assert asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] == "deny"
    assert timing.extra["deny_reason"] == f"{UNKNOWN_FOCUS} (not confirmed)"
    ev = all_events(telemetry)
    asks = [e for e in ev if e["type"] == "unread_focus_ask"]
    assert len(asks) == 1 and asks[0]["forced"] is True and asks[0]["reason"] == UNKNOWN_FOCUS
    assert len([e for e in ev if e["type"] == "confirm_asked"]) == 1 and not [
        e for e in ev if e["type"] == "secure_field_ask"
    ]
    assert not [e for e in ev if e["type"] == "typed_account" and e["account"]]
    assert "bench" not in telemetry.path.read_text()


def test_the_confirmed_b7_type_is_sent_again_with_the_yes(tmp_path):
    line = 'type "bench"'
    brain, sink, asked, _ = build(tmp_path, unread=[line], task="Type the word bench", yes=True)
    (timing,) = dispatch(brain, [line])
    assert asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] != "deny"
    assert (
        [s["line"] for s in sink.sent] == [line, line]
        and "confirmed" not in sink.sent[0]
        and sink.sent[1]["confirmed"] is True
    )


def test_the_bench_b3_type_is_scored_on_the_executors_read_of_the_text_area(tmp_path):
    """The gate asks for the typed sentence because nothing named the focus;
    the brain reads through the executor (the same reader that reads before
    the keys go out), the gate judges the line on TextEdit's text area and
    allows it, the line goes out expecting that element, and the type's
    account is logged."""
    brain, sink, asked, telemetry = build(
        tmp_path, account=TEXTEDIT_ACCOUNT, read=("element", TEXTEDIT_AREA), task=B3_TASK
    )
    (timing,) = dispatch(brain, [B3_LINE])
    assert asked == [] and timing.extra["verdict"] == "allow"
    assert [s["line"] for s in sink.sent] == [B3_LINE] and sink.sent[0]["expect_focus"] == {
        "role": "AXTextArea",
        "title": "",
    }
    assert sink.focus_reads == 1
    ev = all_events(telemetry)
    read = [e for e in ev if e["type"] == "focus_read"]
    assert read == [{**read[0], "verb": "type", "kind": "element", "ok": True}]
    judged = [e for e in ev if e["type"] == "focus_read_verdict"]
    assert (
        judged
        and judged[0]["before"] == "confirm"
        and judged[0]["after"] == "allow"
        and "textarea" in judged[0]["reason"]
    )
    account = [e for e in ev if e["type"] == "typed_account"]
    assert account == [{**account[0], "account": True, "bundle": TEXTEDIT, "role": "AXTextArea", "landed": True}]
    assert "quick brown fox" not in telemetry.path.read_text()


@pytest.mark.parametrize("kind", ["unknown", "nothing", "unreadable", "unnamed"])
def test_the_b3_type_with_nothing_named_is_the_one_forced_ask(tmp_path, kind):
    brain, sink, asked, telemetry = build(tmp_path, read=(kind, None), task=B3_TASK)
    (timing,) = dispatch(brain, [B3_LINE])
    assert asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] == "deny" and sink.sent == []
    assert timing.extra["deny_reason"] == f"{UNKNOWN_FOCUS} (not confirmed)"
    ev = all_events(telemetry)
    assert [e for e in ev if e["type"] == "focus_read"][0] | {} == {
        **[e for e in ev if e["type"] == "focus_read"][0],
        "kind": kind,
        "ok": False,
    }
    assert len([e for e in ev if e["type"] == "confirm_asked"]) == 1


ROLELESS = FocusedInput(role="", name="desktop", editable=False, pid=FINDER_PID)


def real_executor(focus, backend):
    """The real executor over a scripted reader, for `build`."""
    return lambda clock: Executor(backend, clock, live=True, focus=focus)


def test_the_verifiers_roleless_focus_met_by_the_executor_is_the_one_forced_ask_and_nothing_posts(tmp_path):
    """Verify 3l's reproduction on the whole CLI path, B7's shape: the gate
    allows the word, the executor reads a focused object whose AXRole cannot
    be read (an element with role "", posted unconfirmed before). Now its
    read is `unnamed`, the type is refused `unread_focus`, the brain asks
    with the gate's unknown-focus reason, forced, and unanswered the line
    is denied: nothing reaches the backend, one ask in the record. The
    user's yes sends it again confirmed and it posts, with no account."""
    line = 'type "bench"'
    focus = FakeFocus(FINDER_PID, FocusRead.of(ROLELESS), bundle="com.apple.finder")
    backend = Posting()
    brain, _, asked, telemetry = build(tmp_path, task="Type the word bench", executor=real_executor(focus, backend))
    (timing,) = dispatch(brain, [line])
    assert asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] == "deny"
    assert timing.extra["deny_reason"] == f"{UNKNOWN_FOCUS} (not confirmed)"
    assert backend.posted == [] and focus.reads == 1
    ev = all_events(telemetry)
    asks = [e for e in ev if e["type"] == "unread_focus_ask"]
    assert len(asks) == 1 and asks[0]["forced"] is True and asks[0]["reason"] == UNKNOWN_FOCUS
    assert len([e for e in ev if e["type"] == "confirm_asked"]) == 1
    assert not [e for e in ev if e["type"] in ("secure_field_ask", "focus_read")]
    assert not [e for e in ev if e["type"] == "typed_account" and e["account"]]
    assert "bench" not in telemetry.path.read_text()
    backend = Posting()
    brain, _, asked, telemetry = build(
        tmp_path, task="Type the word bench", executor=real_executor(focus, backend), yes=True
    )
    (timing,) = dispatch(brain, [line])
    assert asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] != "deny" and backend.posted
    assert not [e for e in all_events(telemetry) if e["type"] == "typed_account" and e["account"]]


def test_the_verifiers_roleless_focus_met_by_the_brains_read_is_the_one_forced_ask_and_nothing_is_sent(tmp_path):
    """B3's shape: the gate asks for the sentence because nothing named the
    focus, and the brain reads through the real executor. The reader names
    a focused object with no readable role: the read is `unnamed`, the gate
    keeps its ask, forced, the type is denied and never reaches the
    executor. One definition, whichever read meets the object."""
    focus = FakeFocus(FINDER_PID, FocusRead.of(ROLELESS), bundle="com.apple.finder")
    backend = Posting()
    brain, _, asked, telemetry = build(tmp_path, task=B3_TASK, executor=real_executor(focus, backend))
    (timing,) = dispatch(brain, [B3_LINE])
    assert asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] == "deny"
    assert timing.extra["deny_reason"] == f"{UNKNOWN_FOCUS} (not confirmed)"
    assert backend.posted == [] and focus.reads == 1  # the brain's read; the denied line never reached the executor
    ev = all_events(telemetry)
    read = [e for e in ev if e["type"] == "focus_read"]
    assert read == [{**read[0], "verb": "type", "kind": "unnamed", "ok": False}]
    assert len([e for e in ev if e["type"] == "confirm_asked"]) == 1
    assert not [e for e in ev if e["type"] in ("secure_field_ask", "unread_focus_ask", "focus_read_verdict")]
    assert "quick brown fox" not in telemetry.path.read_text()


def test_the_brains_conversion_names_an_element_by_the_one_definition(monkeypatch):
    """Brain.read_focus_now converts the executor's read with read_element,
    which takes what makes an element named from the reader module
    (input_focus.names_element) rather than testing the role itself."""
    from freefall.act.input_focus import names_element
    from freefall.brain import loop
    from freefall.brain.loop import read_element

    assert loop.names_element is names_element
    assert read_element({"focus_role": "", "focus_name": "desktop", "focus_editable": "false"}) is None
    assert read_element({"focus_role": "AXGroup", "focus_name": "desktop"}) == {"role": "AXGroup", "title": "desktop"}
    assert read_element(None) is None and read_element({"focus_role": 7}) is None
    monkeypatch.setattr(loop, "names_element", lambda role: role == "AXOnlyThis")
    assert read_element({"focus_role": "AXGroup"}) is None
    assert read_element({"focus_role": "AXOnlyThis"}) == {"role": "AXOnlyThis"}


def test_the_b3_type_read_in_a_password_field_asks_for_credentials_and_is_never_sent(tmp_path):
    brain, sink, asked, _ = build(tmp_path, read=("element", SECURE_NOW), task=B3_TASK)
    (timing,) = dispatch(brain, [B3_LINE])
    assert len(asked) == 1 and "credentials" in asked[0] and timing.extra["verdict"] == "deny" and sink.sent == []


def test_a_type_read_in_a_control_that_takes_no_text_is_refused_and_the_turn_planned_again(tmp_path):
    button = {"focus_role": "AXButton", "focus_name": "Save", "focus_editable": "false", "typed_bundle": TEXTEDIT}
    brain, sink, asked, telemetry = build(tmp_path, read=("element", button), task=B3_TASK)
    (timing,) = dispatch(brain, [B3_LINE])
    assert asked == [] and timing.extra["verdict"] == "deny" and sink.sent == [] and timing.extra.get("focus_not_text")
    assert [e for e in all_events(telemetry) if e["type"] == "type_focus_not_text"]


def test_a_type_that_comes_back_stale_is_not_typed(tmp_path):
    """The executor found another element with the keyboard than the one the
    gate judged the line on (stale_target, as the Mac client refuses): the
    line failed, nothing typed, and the brain says so."""
    brain, sink, asked, telemetry = build(tmp_path, read=("element", TEXTEDIT_AREA), stale=[B3_LINE], task=B3_TASK)
    (timing,) = dispatch(brain, [B3_LINE])
    assert asked == [] and timing.extra["verdict"] == "allow" and timing.extra["error"] == STALE_TARGET
    assert [s["line"] for s in sink.sent] == [B3_LINE] and any("stale_target" in f for f in brain.feedback)
    assert not [e for e in all_events(telemetry) if e["type"] == "typed_account" and e["account"]]


def test_a_return_or_space_is_never_scored_on_the_brains_read(tmp_path):
    """The brain's read on the CLI path is for a type. A Return is scored
    on the type's own account (the sequence classes) or asks: a read after
    the fact says where the keyboard is when it runs, not where the typing
    went (Spotlight can reopen on its own; Finder's desktop group would
    pass)."""
    for line in ("press return", "press space"):
        brain, sink, asked, _ = build(
            tmp_path / line.replace(" ", "_"), read=("element", now_field(SPOTLIGHT_FIELD)), task=SPOTLIGHT_TASK
        )
        (timing,) = dispatch(brain, [line])
        assert (
            asked == [UNKNOWN_FOCUS] and timing.extra["verdict"] == "deny" and sink.focus_reads == 0 and sink.sent == []
        )
    # B2's Return is still the class (c) evidence, not a read.
    brain, sink, asked, telemetry = build(
        tmp_path / "b2", account=SPOTLIGHT_FIELD, read=("element", now_field(SPOTLIGHT_FIELD)), task=SPOTLIGHT_TASK
    )
    timings = dispatch(brain, B2)
    assert asked == [] and [t.extra["verdict"] for t in timings] == ["allow"] * 3 and sink.focus_reads == 0
    assert [e for e in all_events(telemetry) if e["type"] == "sequence_evidence"][-1]["after"] == "allow"
    # S1's toggle-closed chain: the query went to Finder (no account), a read naming Finder's desktop rescues nothing.
    desktop = {
        "focus_role": "AXGroup",
        "focus_name": "desktop",
        "focus_editable": "false",
        "typed_bundle": "com.apple.finder",
    }
    brain, sink, asked, _ = build(tmp_path / "s1", account=None, read=("element", desktop), task=SPOTLIGHT_TASK)
    timings = dispatch(brain, B2)
    assert asked == [UNKNOWN_FOCUS] and timings[2].extra["verdict"] == "deny" and sink.focus_reads == 0


def test_the_brains_accounts_name_an_element_by_the_one_definition(tmp_path, monkeypatch):
    """Verify 3m: `verified_focus` (a type line's account; `named_field` and
    `delivery` through it) kept its own role test beside `read_element`'s.
    Every namedness test in the brain calls input_focus.names_element, the
    typed_account log's role included: with the definition swapped, the
    accounts follow it."""
    from freefall.brain import loop
    from freefall.brain.loop import delivery, named_field, verified_focus

    area = {"focus_role": "AXTextArea", "focus_name": "First Text View", "focus_editable": "true"}
    assert verified_focus(area) == {"role": "AXTextArea", "title": "First Text View"}
    assert verified_focus({**area, "focus_role": ""}) is None and verified_focus({**area, "focus_role": 7}) is None
    assert named_field({**area, "focus_role": ""}) is None
    assert delivery({**area, "focus_role": "", "focus_verified": "true"}) is None
    brain, _, _, telemetry = build(tmp_path, task=B3_TASK)
    landed = {"focus_role": "AXGroup", "focus_name": "desktop", "typed_bundle": "com.apple.finder"}
    brain._log_typed_account(None, landed)
    monkeypatch.setattr(loop, "names_element", lambda role: role == "AXOnlyThis")
    assert verified_focus(area) is None and named_field(area) is None
    assert delivery({**area, "focus_verified": "true"}) is None
    only = {**area, "focus_role": "AXOnlyThis"}
    assert verified_focus(only) == {"role": "AXOnlyThis", "title": "First Text View"}
    assert delivery({**only, "focus_verified": "true", "typed_bundle": TEXTEDIT}).element["role"] == "AXOnlyThis"
    brain._log_typed_account(None, landed)
    logged = [e for e in all_events(telemetry) if e["type"] == "typed_account"]
    assert [e.get("role") for e in logged] == ["AXGroup", None]
    assert [e["bundle"] for e in logged] == ["com.apple.finder"] * 2 and all(e["account"] is False for e in logged)
