"""Focus evidence for common sequences (fork fix #3).

The gate scores a line whose target nobody could name as a forced ask (a
failed read could hide a password field), and a forced ask never
auto-approves: unattended, the run dies. Three sequences the brain can
vouch for are scored on their evidence instead:

(a) `type` right after a verified Cmd+L in a browser, where the client's
    report after the Cmd+L names that same browser: address-bar typing.
(b) Exactly Cmd+Space (Spotlight) is a system hotkey that types into no
    field: its own line, like Cmd+Tab, never a Space pressing an unknown
    focus. Every other Space chord, a key held by an earlier line included,
    still counts as a press of the focus.
(c) A plain Return or Space right after the agent's own typing into the app
    search it opened with Cmd+Space, while the brain can see that search
    is open (Spotlight in front, or a search field with focus): the typed
    query is the target.

What does not change: a password field the client reports still forces,
an unreadable focus outside the three classes still forces, and the
classes are a closed list.

No model, screen or OS input: the gate with a fake decider, and the brain
over a loopback WebSocket with a scripted planner and a fake Mac client.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import client, send

from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import UNKNOWN_FOCUS, SafetyGate, is_focus_key, lands_blind, presses_focus, space_hotkey

SAFARI = "com.apple.Safari"
FINDER = "com.apple.finder"
NOTES = "com.apple.Notes"
TASK = "open example.com in Safari"


@pytest.fixture(autouse=True)
def mac_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")


# ------------------------------------------------------------ (b) the gate
def gate(decider=FakeDecider, **kw):
    return SafetyGate(decider({"risk": 0}) if decider is not None else None, platform="macos", **kw)


def assess(g, line, context="Task: open Chrome", **plan):
    cmd = parse_line(line)
    v = asyncio.run(g.assess(cmd, None, context, **plan))
    return g.ordered_verdict(cmd, v)


def test_cmd_space_is_a_hotkey_not_a_focus_press():
    cmd = parse_line("press cmd+space")
    assert not is_focus_key(cmd) and not presses_focus(cmd) and not lands_blind(cmd)
    assert space_hotkey(["rightcmd", "space"]) and space_hotkey(["space", "cmd"])


# A key an earlier line holds (`hold option`, then `press cmd+space`) is part
# of the chord: Option+Cmd+Space, Control+Cmd+Space and the rest are no
# system hotkey the gate can vouch for, so they press whatever has focus.
HELD = [["control"], ["option"], ["shift"], ["option", "shift"], ["delete"]]


@pytest.mark.parametrize("held", HELD, ids="+".join)
def test_cmd_space_with_another_key_held_is_a_press_of_the_focus(held):
    cmd = parse_line("press cmd+space")
    assert is_focus_key(cmd, held) and presses_focus(cmd, held) and lands_blind(cmd, held)
    assert not space_hotkey(["cmd", "space", *held])


@pytest.mark.parametrize("held", HELD, ids="+".join)
def test_cmd_space_with_another_key_held_and_unknown_focus_still_forces(held):
    v = assess(gate(), "press cmd+space", blind=UNKNOWN_FOCUS, app=None, held=held)
    assert v.action == "confirm" and v.force, v
    # Nobody named the focus. A held Delete asks by the delete rule first, forced the same.
    assert UNKNOWN_FOCUS in v.reason or v.reason.startswith("deletes:"), v


@pytest.mark.parametrize("held", [[], ["cmd"], ["mouse"]], ids=["nothing held", "cmd held", "mouse button held"])
def test_exactly_cmd_space_with_no_other_key_held_is_the_hotkey(held):
    """The keys down are exactly Cmd and Space: nothing held, or Cmd itself
    held by the line before. The mouse button is no key of the chord (the
    gate's chords never count it, SafetyGate.held_keys)."""
    cmd = parse_line("press cmd+space")
    assert not is_focus_key(cmd, held) and not presses_focus(cmd, held) and not lands_blind(cmd, held)
    v = assess(gate(), "press cmd+space", blind=UNKNOWN_FOCUS, app=None, held=held)
    assert v.action == "allow" and not v.force, v


@pytest.mark.parametrize(
    "line",
    [
        "press space",
        "press shift+space",
        "press option+space",  # a non-breaking space into the field
        "press control+space",  # fail closed: an app may bind it
        "press cmd+option+space",
        "press cmd+shift+space",
        "press cmd+return",
    ],
)
def test_every_other_space_chord_and_return_chords_still_press_the_focus(line):
    cmd = parse_line(line)
    assert is_focus_key(cmd) and presses_focus(cmd) and lands_blind(cmd)


@pytest.mark.parametrize("line", ["press cmd+space", "press cmd+tab"])
@pytest.mark.parametrize("blind", [UNKNOWN_FOCUS, ""])
def test_a_global_hotkey_with_unknown_focus_is_its_own_line_not_a_forced_ask(line, blind):
    g = gate()
    v = assess(g, line, blind=blind, app=None)
    assert v.action == "allow" and not v.force, v
    assert g.decider.calls == []  # a safe combo, like Cmd+Tab: no risk question


def test_a_plain_space_with_unknown_focus_still_forces():
    v = assess(gate(), "press space", blind=UNKNOWN_FOCUS, app=None)
    assert v.action == "confirm" and v.force and UNKNOWN_FOCUS in v.reason, v


# ------------------------------------------------------ (c) the gate scores
def test_a_return_with_the_app_search_as_evidence_is_scored_on_the_query_not_the_task():
    """The offline check scores a Return by the task's words when nothing
    names what it presses ("sign in" scored a Spotlight Return 1.00). With
    the brain's evidence, the query decides: Chrome is nothing, "delete
    everything" asks by its own words, and neither ask is forced."""
    from freefall.brain.loop import APP_SEARCH_EVIDENCE

    g = gate(decider=None)  # no decider: the offline check scores
    task = "Task: open Chrome and sign in to Gmail"
    forced = assess(g, "press return", task, blind=UNKNOWN_FOCUS, app=None)
    assert forced.action == "confirm" and forced.force, forced
    chrome = assess(g, "press return", task, blind="", app=None, under=APP_SEARCH_EVIDENCE.format(query='"Chrome"'))
    assert (chrome.action, chrome.force, chrome.risk) == ("allow", False, 0.0), chrome
    risky = assess(
        g, "press return", task, blind="", app=None, under=APP_SEARCH_EVIDENCE.format(query='"delete everything"')
    )
    assert (risky.action, risky.force, risky.risk) == ("confirm", False, 1.0), risky  # the query's own words


# --------------------------------------------------------- the brain (wire)
async def state(ws, app="Safari", bundle=SAFARI, **extra):
    """The Mac client's report with the focus it could not read (no
    ax_focus): the app in front and the app keys go to."""
    await send(ws, "client.state", held=[], frontmost_app=app, frontmost_bundle=bundle, keys_bundle=bundle, **extra)


def drive(monkeypatch, lines, after=None, refuse=None, first=("Safari", SAFARI), task=TASK, settle=0.05):
    """A Drive session on a Mac client whose focus reads fail: the planner
    writes `lines`, every line is acked ok (or refused with the error
    `refuse[line]`), and after each ack the client reports `after(line)`
    (an (app name, bundle id) pair; None keeps the first report) with no
    focus. Returns (lines sent, confirm requests, safety.finished events).
    Unattended: a confirm request the client may auto-approve is answered
    yes; a forced one (auto_confirm_allowed False) nobody can answer, so it
    is answered no and ends the run."""
    planner(monkeypatch, [lines, ['done "x"']], [])
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: decider)
    sent, asked, finished = [], [], []

    async def go():
        caps = ["ax.elements"]  # the Mac client reads element tables (Drive: by capability)
        async with client("drive", platform="macos", drive_consent=True, capabilities=caps) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await state(ws, *first)
            # With a table for the frame, a key line with no named focus is a
            # blind read, which asks whatever the confirmations setting.
            text = dict(n=1, role="AXStaticText", title="Welcome", x=4, y=10, w=40, h=6)
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=[text])
            await send(ws, "input.text.append", text=task)
            refused = False  # the last line acked was refused: its ask (if any) is still to come
            async with asyncio.timeout(8):
                while len(sent) < len(lines) or refused:
                    event = json.loads(await ws.recv())
                    kind, d = event["type"], event["data"]
                    if kind == "task.updated" and d.get("state") not in (None, "active"):
                        return  # the run ended (a refused line, a stop)
                    if kind == "computer.safety.finished":
                        finished.append(d)
                    elif kind == "confirm.request":
                        asked.append(d)
                        yes = d["auto_confirm_allowed"] is True
                        await send(ws, "confirm.reply", confirm_id=d["confirm_id"], approved=yes)
                        if not yes:
                            return
                        refused = False
                    elif kind == "computer.commands":
                        c = d["cmds"][0]
                        sent.append(c["line"])
                        error = (refuse or {}).get(c["line"])
                        refused = error is not None
                        result = dict(cmd_id=c["cmd_id"], at=1, ok=error is None, error=error or "")
                        await send(ws, "computer.command.results", results=[result])
                        await asyncio.sleep(settle)  # after the brain noted the line that moved focus
                        report = after(c["line"]) if after else None
                        await state(ws, *(report or first))

    asyncio.run(go())
    return sent, asked, finished


def forced(asked):
    return [q for q in asked if q["auto_confirm_allowed"] is False]


# (a) address-bar typing after Cmd+L
def test_a_type_after_cmd_l_in_safari_is_scored_as_address_bar_typing(monkeypatch):
    sent, asked, finished = drive(monkeypatch, ["press cmd+l", 'type "weather tomorrow"'])
    assert sent == ["press cmd+l", 'type "weather tomorrow"'] and asked == [], asked
    typed = [f for f in finished if f["outcome"] == "allow" and "cmd+l" in f["reason"]]
    assert typed and "address bar" in typed[0]["reason"] and SAFARI in typed[0]["reason"], finished


def test_a_url_typed_after_cmd_l_with_the_table_unread_is_scored_the_same(monkeypatch):
    """The table-blind reason (no element table for the frame, as while the
    browser redraws after Cmd+L) is the other way a type with no named focus
    forces; the evidence answers it too."""
    from freefall.brain.loop import TABLE_UNREAD

    monkeypatch.setattr("freefall.brain.loop.Brain._table_blind", lambda self: TABLE_UNREAD)
    sent, asked, _ = drive(monkeypatch, ["press cmd+l", 'type "https://example.com"'])
    assert sent == ["press cmd+l", 'type "https://example.com"'] and asked == [], asked


def test_the_same_type_without_cmd_l_before_it_still_forces(monkeypatch):
    sent, asked, _ = drive(monkeypatch, ["press cmd+f", 'type "weather tomorrow"'])
    assert sent == ["press cmd+f"] and len(forced(asked)) == 1, asked
    assert UNKNOWN_FOCUS in asked[0]["summary"]


def test_cmd_l_in_an_app_that_is_no_browser_gives_no_evidence(monkeypatch):
    # Finder's Cmd+L makes an alias; the type after it lands who knows where.
    sent, asked, _ = drive(monkeypatch, ["press cmd+l", 'type "weather tomorrow"'], first=("Finder", FINDER))
    assert sent == ["press cmd+l"] and len(forced(asked)) == 1, asked


def test_a_report_naming_another_app_after_cmd_l_gives_no_evidence(monkeypatch):
    # Notes came forward right after the Cmd+L: the keys would go to Notes.
    # The type is refused as a stale target there (Drive keys follow the
    # task's app) or asks; it never runs on the address-bar evidence.
    sent, asked, finished = drive(
        monkeypatch, ["press cmd+l", 'type "weather tomorrow"'], after=lambda line: ("Notes", NOTES)
    )
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+l" in f["reason"]], finished
    assert 'type "weather tomorrow"' not in sent or forced(asked), (sent, asked)


def test_a_client_secure_field_report_after_cmd_l_still_forces(monkeypatch):
    """The client refuses to type into a field that is or may be a password
    field: that ask stays forced, whatever ran before."""
    sent, asked, _ = drive(
        monkeypatch, ["press cmd+l", 'type "weather tomorrow"'], refuse={'type "weather tomorrow"': "secure_field"}
    )
    assert sent == ["press cmd+l", 'type "weather tomorrow"'] and len(forced(asked)) == 1, asked
    assert "always asks: credentials" in asked[0]["summary"]


def test_a_type_with_a_tab_after_cmd_l_still_forces(monkeypatch):
    # The Tab moves focus out of the address bar; the rest lands in a field
    # nobody named (the gate's own rule, unchanged by the evidence).
    sent, asked, _ = drive(monkeypatch, ["press cmd+l", 'type "weather\\tmore"'])
    assert sent == ["press cmd+l"] and len(forced(asked)) == 1, asked


def test_cmd_space_with_option_held_by_the_line_before_still_forces(monkeypatch):
    # Option+Cmd+Space is no hotkey the brain can vouch for: it presses
    # whatever has focus, which nobody could read.
    lines = ["hold option", "press cmd+space", "release all"]
    sent, asked, _ = drive(monkeypatch, lines)
    assert sent == lines[:1] and len(forced(asked)) == 1, (sent, asked)
    assert UNKNOWN_FOCUS in asked[0]["summary"]


# (b) + (c) the app search
SEARCH = ["press cmd+space", 'type "Chrome"', "press return"]
# The Mac client names the app in front as NSWorkspace does: Spotlight, while
# it is open. The brain's own visibility check (Brain._opener_seen) reads it.
SPOTLIGHT = ("Spotlight", "com.apple.Spotlight")


def test_return_after_the_agents_own_query_in_the_app_search_is_scored_on_the_query(monkeypatch):
    sent, asked, finished = drive(monkeypatch, SEARCH, first=SPOTLIGHT)
    assert sent == SEARCH and asked == [], asked
    ret = [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]]
    assert ret and '"Chrome"' in ret[0]["reason"], finished


def test_a_return_in_an_app_search_the_client_never_shows_open_still_forces(monkeypatch):
    """The shortcut having run is no evidence the app search opened: it may
    be bound to something else, or have closed. Only the brain's visibility
    check (Spotlight in front, or a search field with focus) lets the
    typed query stand for the Return's target; the client here names
    Finder in front throughout and reads no focus."""
    sent, asked, finished = drive(monkeypatch, SEARCH, first=("Finder", FINDER))
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)
    assert UNKNOWN_FOCUS in asked[0]["summary"]
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


def test_space_after_the_agents_own_query_in_the_app_search_is_scored_the_same(monkeypatch):
    lines = ["press cmd+space", 'type "Google"', "press space"]
    sent, asked, _ = drive(monkeypatch, lines, first=SPOTLIGHT)
    assert sent == lines and asked == [], asked


def test_a_return_chord_after_the_query_still_forces(monkeypatch):
    lines = ["press cmd+space", 'type "Chrome"', "press cmd+return"]
    sent, asked, _ = drive(monkeypatch, lines, first=SPOTLIGHT)
    assert sent == lines[:2] and len(forced(asked)) == 1, asked


def test_a_return_in_the_app_search_with_no_query_typed_still_forces(monkeypatch):
    lines = ["press cmd+space", "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=SPOTLIGHT)
    assert sent == lines[:1] and len(forced(asked)) == 1, asked


def test_a_line_between_the_query_and_the_return_breaks_the_sequence(monkeypatch):
    lines = ["press cmd+space", 'type "Chrome"', "press down", "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=SPOTLIGHT)
    assert sent == lines[:3] and len(forced(asked)) == 1, asked


def test_a_query_with_a_line_break_gives_no_evidence_for_the_return_after_it(monkeypatch):
    # The typed Return already opened what the query found: the next Return
    # presses whatever has focus in the app that opened.
    lines = ["press cmd+space", 'type "Chrome\\n"', "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=SPOTLIGHT)
    assert "press return" not in sent, sent
    assert forced(asked), asked
