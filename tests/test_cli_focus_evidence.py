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
from freefall.act.input_focus import SECURE_DETAIL, SECURE_FIELD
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
B1 = ["press cmd+l", 'type "https://example.com"', "press return"]
B2 = ["press cmd+space", 'type "TextEdit"', "press return"]


@pytest.fixture(autouse=True)
def mac(monkeypatch):
    as_brain_host(monkeypatch, "macos")


class Sink(Executor):
    """The local executor, scripted: every line runs; a type line's result
    carries `account`; a line in `refuse` is refused `secure_field` until it
    comes back confirmed (as the executor's focus check refuses); `now` (a
    dict in the account's shape without focus_verified and typed_landed, or
    a callable giving one) is what a fresh read names as the field with the
    keyboard, for the brain's confirming read (field_with_keys); None names
    nothing."""

    def __init__(self, clock, account=None, refuse=(), now=None):
        super().__init__(DryRunBackend(), clock, live=True)
        self.account = account
        self.refuse = set(refuse)
        self.now = now
        self.sent: list[dict] = []
        self.confirm_reads = 0

    def field_with_keys(self):
        self.confirm_reads += 1
        return self.now() if callable(self.now) else (dict(self.now) if self.now else None)

    async def execute(self, cmd, frame):
        self.sent.append({"line": cmd.raw, **cmd.args})
        if cmd.raw in self.refuse and not cmd.args.get("confirmed"):
            return ExecResult(cmd, error=SECURE_FIELD, refusal_detail=SECURE_DETAIL)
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
):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    asked: list[str] = []

    async def no_terminal(cmd, verdict):  # the bench: no terminal to answer in
        asked.append(verdict.reason)
        return False

    gate = SafetyGate(decider, platform="macos", live=True, confirm=no_terminal, confirmations=True)
    sink = Sink(clock, account, refuse, now)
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
