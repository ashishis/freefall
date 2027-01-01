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
    search it opened with Cmd+Space, when the client's own account of that
    typing says the keys went into a search field of Spotlight and the field
    showed the query back (the type's result: typed_bundle, the verified
    input's focus_role, focus_subrole and focus_name, typed_landed): the
    typed query is the target. No focus read after the fact counts for this
    class, however fresh: a read shows where the keyboard is when it runs,
    not where the typing went (verify 3d).

What does not change: a password field the client reports still forces,
an unreadable focus outside the three classes still forces, and the
classes are a closed list.

No model, screen or OS input: the gate with a fake decider, and the brain
over a loopback WebSocket with a scripted planner and a fake Mac client.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import client, send

from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import UNKNOWN_FOCUS, SafetyGate, is_focus_key, lands_blind, presses_focus, space_hotkey
from freefall.server.dispatch import SessionBrain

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


async def report(ws, r):
    """One client.state from a (name, bundle[, other fields]) report."""
    name, bundle, *extra = r
    await state(ws, name, bundle, **(extra[0] if extra else {}))


# In a report's other fields, focus_app_after READ_NOW stands for the cmd_id
# of the line the report follows: the client read which app has the keyboard
# after that line finished (ClientSession.lastFocusAppAfter, the last command
# it had run when the read began). In the first report, before any line, the
# client leaves the marker out, as a real client that has run nothing does.
READ_NOW = object()


def stamped(r, cmd_id):
    """Report `r` with READ_NOW resolved to `cmd_id` (left out when None)."""
    name, bundle, *extra = r
    if not extra or extra[0].get("focus_app_after") is not READ_NOW:
        return r
    fields = {k: v for k, v in extra[0].items() if k != "focus_app_after"}
    if cmd_id is not None:
        fields["focus_app_after"] = cmd_id
    return (name, bundle, fields)


def drive(monkeypatch, lines, after=None, refuse=None, first=("Safari", SAFARI), task=TASK, settle=0.05, typed=None):
    """A Drive session on a Mac client whose focus reads fail: the planner
    writes `lines`, every line is acked ok (or refused with the error
    `refuse[line]`), and after each ack the client reports `after(line)`
    (an (app name, bundle id) pair, with any other client.state fields as
    a third item; None keeps the first report; False sends no report) with
    no focus; a focus_app_after of READ_NOW in those fields is the acked
    line's cmd_id (`stamped`). A type line's ack carries `typed(line)` as
    its observed fields (the client's own account of where the keys went,
    `typed_into`); None, as for a client that could not verify the input,
    carries none. Returns (lines sent, confirm requests, safety.finished
    events).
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
            await report(ws, stamped(first, None))  # before any line: a panel read then names no command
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
                        if typed and c["line"].startswith("type ") and (obs := typed(c["line"])) is not None:
                            result["observed"] = obs
                        await send(ws, "computer.command.results", results=[result])
                        await asyncio.sleep(settle)  # after the brain noted the line that moved focus
                        r = after(c["line"]) if after else None
                        if r is not False:
                            await report(ws, stamped(first if r is None else r, c["cmd_id"]))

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
# What the Mac client reports while Spotlight is open (Basics Bench run 1 in
# the Tart VM, build ebec1b9, and the client's own reporting code):
# Spotlight's panel takes the keyboard without activating its app, so
# NSWorkspace still names the app that was in front (client.state
# frontmost_app, frontmost_bundle and keys_bundle: Finder here, never
# "Spotlight"), and the client reads ax_focus in that app, where nothing has
# focus (no ax_focus at all). What does show Spotlight open is the app
# Accessibility names as having the keyboard, system-wide, when it is not
# the app in front: the client reports its bundle id as client.state
# focus_app_bundle (ClientSession.panelBundle, a bundle under /System only),
# and the brain's visibility check reads it (Brain._opener_seen,
# APP_SEARCH_BUNDLES). The client keeps the bundle it last read and every
# report carries it until a read replaces it (its reads run on their own
# tick, and only with Accessibility trusted), so beside the bundle it names
# the last command it had finished when that read began (focus_app_after).
# Those reads show where the keyboard is when each read runs, which is not
# where the typing went (verify 3d: a type that landed in Finder, then
# Spotlight reopening on its own before the next read). So the Return is
# scored on the type's own result instead (`typed_into`): the input the
# client verified had the keyboard right before the keys went out, in
# which app, and whether that field then showed the text (textLanded). The
# reports keep their part for the send check (_sends) only.
SPOTLIGHT_BUNDLE = "com.apple.Spotlight"
FINDER_FRONT = ("Finder", FINDER)
SPOTLIGHT_KEYS = ("Finder", FINDER, {"focus_app_bundle": SPOTLIGHT_BUNDLE, "focus_app_after": READ_NOW})
# The bundle as the client had read it before any line ran (no marker), and
# kept in its cache since.
SPOTLIGHT_CACHED = ("Finder", FINDER, {"focus_app_bundle": SPOTLIGHT_BUNDLE})
# Spotlight's search field as the client's focus check names it: a text
# field with the search subrole (which the element tables report as role
# AXSearchField), its placeholder as its name. Untrusted app text, as ever.
SPOTLIGHT_FIELD = {"focus_role": "AXTextField", "focus_subrole": "AXSearchField", "focus_name": "Spotlight Search"}


def typed_into(bundle, landed="true", **field):
    """The observed fields of a type line's result (computer.command.results,
    Executor.swift's Drive type path): the input the client verified had the
    keyboard right before the keys went out (focus_verified, its role,
    subrole and name; Spotlight's field unless `field` names another), the
    bundle id of the app that input belongs to (typed_bundle: the app in
    front's, or for a panel with the keyboard only a bundle under /System,
    as client.state focus_app_bundle) and whether that field's value then
    showed one more occurrence of the typed text than before the keys
    (typed_landed "true"; "false" when read back without one, the text
    there already or typed over a selection that held it; left out,
    `landed=None`, when it could not be read back)."""
    out = {"via": "hid-events", "focus_verified": "true", "focus_editable": "true", **(field or SPOTLIGHT_FIELD)}
    if bundle is not None:
        out["typed_bundle"] = bundle
    if landed is not None:
        out["typed_landed"] = landed
    return out


SPOTLIGHT_TYPED = typed_into(SPOTLIGHT_BUNDLE)
# The keys went into Finder's rename field (a plain text field, named by
# its label): the client's account of a type that did not reach Spotlight.
FINDER_TYPED = typed_into(FINDER, focus_role="AXTextField", focus_name="Name")


def spotlight_typed(line):
    return SPOTLIGHT_TYPED


def spotlight_after(line):
    """The client's report after each line of the sequence: Finder stays in
    front, and from the shortcut on Spotlight has the keyboard."""
    return SPOTLIGHT_KEYS


def test_return_after_the_agents_own_query_in_spotlight_is_scored_on_the_query(monkeypatch):
    """The real shape: Finder in front throughout, Spotlight with the keyboard
    in the client's reads, and the type's own account of the keys going into
    Spotlight's search field, which then showed the query."""
    sent, asked, finished = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=spotlight_after, typed=spotlight_typed)
    assert sent == SEARCH and asked == [], asked
    ret = [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]]
    assert ret and '"Chrome"' in ret[0]["reason"], finished


def test_the_types_own_account_is_the_evidence_whatever_the_reads_after_it_say(monkeypatch):
    # No report ever names Spotlight with the keyboard (a client whose
    # periodic reads did not come): the type's result alone shows where the
    # query went, and the Return is scored on it.
    sent, asked, finished = drive(monkeypatch, SEARCH, first=FINDER_FRONT, typed=spotlight_typed)
    assert sent == SEARCH and asked == [], asked
    assert [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


@pytest.mark.parametrize(
    "field",
    [
        {"focus_role": "AXTextField", "focus_subrole": "AXSearchField"},
        {"focus_role": "AXSearchField"},
        {"focus_role": "AXTextField", "focus_name": "Spotlight Search"},
    ],
    ids=["the search subrole", "the reported search role", "a field named Search"],
)
def test_either_search_marker_of_the_receiving_field_counts(monkeypatch, field):
    # The marker the gate already uses (a text field with the search subrole,
    # reported as role AXSearchField) or the field's own name: a search field
    # of Spotlight either way.
    account = typed_into(SPOTLIGHT_BUNDLE, **field)
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, typed=lambda line: account)
    assert sent == SEARCH and asked == [], asked


def test_spotlight_with_the_keyboard_in_every_later_read_is_no_evidence_without_the_types_account(monkeypatch):
    # The client names Spotlight with the keyboard after every line, in
    # reads it began after each one (round 4's evidence), but its type
    # result says nothing about where the keys went (no verified input:
    # an older client, or a read that failed). A read after the fact shows
    # where the keyboard is when it runs, never where the typing went.
    sent, asked, finished = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=spotlight_after)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)
    assert UNKNOWN_FOCUS in asked[0]["summary"]
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


def test_a_query_delivered_to_finder_while_spotlight_reopens_on_its_own_forces_the_return(monkeypatch):
    # Verify 3d's reproduction: Spotlight was open, the shortcut closed it
    # (the report after it names Finder alone), the query went into a
    # Finder field (the type's own account), and Spotlight reopened on its
    # own before the client's next read, which honestly names it, marked
    # with the type's id. The Return would press Finder's field.
    sent, asked, finished = drive(
        monkeypatch,
        SEARCH,
        first=SPOTLIGHT_KEYS,
        after=lambda line: FINDER_FRONT if "cmd+space" in line else SPOTLIGHT_KEYS,
        typed=lambda line: FINDER_TYPED,
    )
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


@pytest.mark.parametrize(
    "landed", ["false", None], ids=["the field does not show the query", "the field could not be read back"]
)
def test_a_query_spotlight_took_but_did_not_show_back_gives_no_evidence(monkeypatch, landed):
    # The keys went to Spotlight's field, but its value did not show one
    # more occurrence of the query (the client fails a line whose field
    # shows nothing of the text, and passes one whose field held the query
    # already or replaced a selection with it, verify 3e, with this verdict),
    # or could not be read at all: no read-back, no evidence. Fail closed.
    account = typed_into(SPOTLIGHT_BUNDLE, landed=landed)
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=spotlight_after, typed=lambda line: account)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


@pytest.mark.parametrize(
    "field",
    [
        {"focus_role": "AXTextField", "focus_name": "Name"},
        {"focus_role": "AXTextArea", "focus_name": "Search notes"},
        {"focus_role": "AXTextField", "focus_subrole": "AXSearchField", "focus_editable": "false"},
        {"focus_role": "AXTextField", "focus_subrole": "AXSearchField", "focus_secure": "true"},
    ],
    ids=["a plain text field", "a text area named Search", "not editable", "a secure field"],
)
def test_a_query_delivered_to_a_field_that_is_no_search_field_gives_no_evidence(monkeypatch, field):
    account = typed_into(SPOTLIGHT_BUNDLE, **field)
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=spotlight_after, typed=lambda line: account)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


@pytest.mark.parametrize(
    "bundle",
    ["com.apple.CharacterPaletteIM", "com.example.Spotlight", "Spotlight", "com.apple.Spotlight.helper", None],
    ids=["the emoji picker", "another vendor's Spotlight", "a name, not a bundle id", "a longer id", "no app named"],
)
def test_a_query_delivered_to_another_app_is_no_app_search(monkeypatch, bundle):
    # A search field elsewhere (the emoji picker's, another launcher's), or
    # one whose app the client could not name (a panel outside /System).
    account = typed_into(bundle)
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=spotlight_after, typed=lambda line: account)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


def panel_read(after, serial, sent, since):
    """SessionBrain.focus_app_bundle over a session's bookkeeping: the brain
    has allocated `serial` to the line it is checking (s.serial moves when a
    line's check starts, before it is sent) and last sent `sent`; the
    client's report names Spotlight with the keyboard, read after command
    `after`."""
    s = SimpleNamespace(
        state={"focus_app_bundle": SPOTLIGHT_BUNDLE, "focus_app_after": after}, serial=serial, sent_cmd_id=sent
    )
    brain = SimpleNamespace(executor=SimpleNamespace(s=s))
    brain.ran_serial = lambda: SessionBrain.ran_serial(brain)
    return SessionBrain.focus_app_bundle(brain, since=since)


def test_a_panel_read_marked_with_the_line_being_checked_is_rejected():
    # Verify 3d: the Return's id is allocated when its check starts, before
    # it is sent; a report marking its read with that id describes nothing
    # that has happened. Only a line this session sent and saw finish counts:
    # at check time, strictly before the line being checked.
    assert panel_read("c_000000000003", serial=3, sent="c_000000000002", since=1) is None
    assert panel_read("c_000000000002", serial=3, sent="c_000000000002", since=1) == SPOTLIGHT_BUNDLE
    assert panel_read("c_000000000001", serial=3, sent="c_000000000002", since=2) is None  # before `since`
    assert panel_read("c_000000000099", serial=3, sent="c_000000000002", since=1) is None  # never sent
    assert panel_read(None, serial=3, sent="c_000000000002", since=1) is None  # no marker
    # After the line ran (its result in hand), a read after it is the newest.
    assert panel_read("c_000000000003", serial=3, sent="c_000000000003", since=1) == SPOTLIGHT_BUNDLE


def test_a_return_in_an_app_search_the_client_never_shows_open_still_forces(monkeypatch):
    """The shortcut having run is no evidence the app search opened: it may
    be bound to something else, or have closed. The client here names Finder
    in front throughout, reads no focus and names no other app with the
    keyboard: the same shape as above, without Spotlight."""
    sent, asked, finished = drive(monkeypatch, SEARCH, first=FINDER_FRONT)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)
    assert UNKNOWN_FOCUS in asked[0]["summary"]
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


def test_spotlight_dismissed_after_the_query_gives_no_evidence_for_the_return(monkeypatch):
    # Spotlight had the keyboard after the shortcut, but the report after the
    # query says the keyboard is Finder's again (Escape, or a click away):
    # the Return presses whatever Finder has focused, which nobody named.
    sent, asked, _ = drive(
        monkeypatch,
        SEARCH,
        first=FINDER_FRONT,
        after=lambda line: SPOTLIGHT_KEYS if "cmd+space" in line else FINDER_FRONT,
    )
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


def test_spotlight_open_before_the_shortcut_and_closed_by_it_gives_no_evidence(monkeypatch):
    # The shortcut toggles: Spotlight was open (the first report names it),
    # cmd+space closed it, and every report since names Finder alone. The
    # older report is no evidence for the Return.
    sent, asked, _ = drive(monkeypatch, SEARCH, first=SPOTLIGHT_KEYS, after=lambda line: FINDER_FRONT)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


def test_spotlight_closed_by_the_shortcut_but_still_cached_by_the_client_forces_the_return(monkeypatch):
    # Verify 3c's reproduction: Spotlight was open (the first report names
    # it, read before any line), cmd+space closed it, and the client never
    # read again (no Accessibility, or its tick did not come), so every
    # report since republishes the cached bundle. The reports arrive after
    # the shortcut, but their bundle was read before it: no evidence.
    sent, asked, finished = drive(monkeypatch, SEARCH, first=SPOTLIGHT_CACHED, after=lambda line: SPOTLIGHT_CACHED)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)
    assert UNKNOWN_FOCUS in asked[0]["summary"]
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


def test_a_bundle_read_before_the_query_was_typed_is_not_yet_evidence_for_the_return(monkeypatch):
    # The client read Spotlight with the keyboard right after the shortcut
    # (its marker names the shortcut, the session's first line) and never
    # since: a read that begins within Spotlight's toggle latency can still
    # see the panel the shortcut is closing. Only a read after the query was
    # typed, well after the toggle took effect, counts.
    at_shortcut = ("Finder", FINDER, {"focus_app_bundle": SPOTLIGHT_BUNDLE, "focus_app_after": "c_000000000001"})
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=lambda line: at_shortcut)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


def test_a_bundle_marked_with_a_line_never_sent_gives_no_evidence(monkeypatch):
    # A marker naming a command this session has not sent is no proof of anything.
    later = ("Finder", FINDER, {"focus_app_bundle": SPOTLIGHT_BUNDLE, "focus_app_after": "c_000000000099"})
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=lambda line: later)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


def test_no_report_since_the_shortcut_gives_no_evidence(monkeypatch):
    # A client that sent nothing after the shortcut ran, while its report
    # before it named Spotlight: what the shortcut did is unseen. Nothing
    # runs on that older report (Drive refuses the query for want of a fresh
    # front report, or the Return forces).
    sent, asked, finished = drive(monkeypatch, SEARCH, first=SPOTLIGHT_KEYS, after=lambda line: False)
    assert "press return" not in sent or forced(asked), (sent, asked)
    assert not [f for f in finished if f["outcome"] == "allow" and "cmd+space" in f["reason"]], finished


@pytest.mark.parametrize(
    "bundle",
    ["com.apple.CharacterPaletteIM", "com.example.Spotlight", "Spotlight", "com.apple.Spotlight.helper"],
    ids=["the emoji picker", "another vendor's Spotlight", "a name, not a bundle id", "a longer id"],
)
def test_another_app_with_the_keyboard_is_no_app_search(monkeypatch, bundle):
    # Only Spotlight's own bundle id counts, whole (case aside).
    other = ("Finder", FINDER, {"focus_app_bundle": bundle})
    sent, asked, _ = drive(monkeypatch, SEARCH, first=FINDER_FRONT, after=lambda line: other)
    assert sent == SEARCH[:2] and len(forced(asked)) == 1, (sent, asked)


def test_space_after_the_agents_own_query_in_spotlight_is_scored_the_same(monkeypatch):
    lines = ["press cmd+space", 'type "Google"', "press space"]
    sent, asked, _ = drive(monkeypatch, lines, first=FINDER_FRONT, after=spotlight_after, typed=spotlight_typed)
    assert sent == lines and asked == [], asked


def test_a_return_chord_after_the_query_still_forces(monkeypatch):
    lines = ["press cmd+space", 'type "Chrome"', "press cmd+return"]
    sent, asked, _ = drive(monkeypatch, lines, first=FINDER_FRONT, after=spotlight_after, typed=spotlight_typed)
    assert sent == lines[:2] and len(forced(asked)) == 1, asked


def test_a_return_in_the_app_search_with_no_query_typed_still_forces(monkeypatch):
    lines = ["press cmd+space", "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=FINDER_FRONT, after=spotlight_after)
    assert sent == lines[:1] and len(forced(asked)) == 1, asked


def test_a_line_between_the_query_and_the_return_breaks_the_sequence(monkeypatch):
    lines = ["press cmd+space", 'type "Chrome"', "press down", "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=FINDER_FRONT, after=spotlight_after, typed=spotlight_typed)
    assert sent == lines[:3] and len(forced(asked)) == 1, asked


def test_a_wait_between_the_query_and_the_return_is_no_rescue_on_the_wire(monkeypatch):
    """Verify 3j: a line that posts nothing between the type and the Return
    needs a fresh read confirming the same field still has the keys; the
    session brain has no such read, so the Return asks as with no evidence."""
    lines = ["press cmd+space", 'type "Chrome"', "wait 500", "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=FINDER_FRONT, after=spotlight_after, typed=spotlight_typed)
    assert "press return" not in sent and len(forced(asked)) == 1, (sent, asked)


def test_a_query_with_a_line_break_gives_no_evidence_for_the_return_after_it(monkeypatch):
    # The typed Return already opened what the query found: the next Return
    # presses whatever has focus in the app that opened.
    lines = ["press cmd+space", 'type "Chrome\\n"', "press return"]
    sent, asked, _ = drive(monkeypatch, lines, first=FINDER_FRONT, after=spotlight_after, typed=spotlight_typed)
    assert "press return" not in sent, sent
    assert forced(asked), asked


# ------------------------------------------------------------ (d) Return after the URL typed into the bar
# The Mac client's account of a type into Safari's address bar, as captured
# live (round 9): a text field named "smart search field" with Safari's
# identifier, in the browser's own chrome (focus_chrome: the walk up its
# parents reached the window with no web area).
SAFARI_BAR = {
    "focus_role": "AXTextField",
    "focus_name": "smart search field",
    "focus_id": "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD",
    "focus_chrome": "true",
}
CHROME = "com.google.Chrome"
CHROME_BAR = {"focus_role": "AXTextField", "focus_name": "Address and search bar", "focus_chrome": "true"}
FIREFOX = "org.mozilla.firefox"
FIREFOX_BAR = {"focus_role": "AXTextField", "focus_id": "urlbar-input", "focus_chrome": "true"}
GO = ["press cmd+l", 'type "https://example.com"', "press return"]


def test_delivery_reads_the_identifier_and_the_chrome_marker():
    from freefall.brain.loop import delivery

    d = delivery(typed_into(SAFARI, **SAFARI_BAR))
    assert d.bundle == SAFARI and d.landed is True
    assert d.element == {
        "role": "AXTextField",
        "title": "smart search field",
        "id": "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD",
        "chrome_ui": True,
    }
    page = delivery(typed_into(SAFARI, focus_role="AXTextField", focus_chrome="false"))
    assert page.element == {"role": "AXTextField", "chrome_ui": False}
    odd = delivery(typed_into(SAFARI, focus_role="AXTextField", focus_chrome="maybe", focus_id="x" * 200))
    assert "chrome_ui" not in odd.element and odd.element["id"] == "x" * 80


@pytest.mark.parametrize(
    "browser, bar",
    [(SAFARI, SAFARI_BAR), (CHROME, CHROME_BAR), (FIREFOX, FIREFOX_BAR)],
    ids=["safari by id and name", "chrome by name", "firefox by id"],
)
def test_return_after_the_agents_own_url_in_the_address_bar_is_scored_on_the_address(monkeypatch, browser, bar):
    sent, asked, finished = drive(
        monkeypatch, GO, first=("Browser", browser), typed=lambda line: typed_into(browser, **bar)
    )
    assert sent == GO and asked == [], asked
    # The URL has no space, so the type is scored by the decider alone; the
    # Return is scored on the address typed into the bar.
    ret = [f for f in finished if f["outcome"] == "allow" and "address bar" in f["reason"] and "cmd+l" in f["reason"]]
    assert len(ret) == 1 and ret[0]["cmd_id"].endswith("3"), finished
    assert '"https://example.com"' in ret[0]["reason"] and browser in ret[0]["reason"], finished


@pytest.mark.parametrize(
    "account",
    [
        typed_into(SAFARI, landed="false", **SAFARI_BAR),
        typed_into(SAFARI, landed=None, **SAFARI_BAR),
        typed_into(FINDER, **SAFARI_BAR),
        typed_into(None, **SAFARI_BAR),
        typed_into(SAFARI, **{**SAFARI_BAR, "focus_chrome": "false"}),
        typed_into(SAFARI, **{k: v for k, v in SAFARI_BAR.items() if k != "focus_chrome"}),
        typed_into(SAFARI, focus_role="AXTextField", focus_name="Search", focus_chrome="true"),
        typed_into(SAFARI, **{**SAFARI_BAR, "focus_role": "AXTextArea"}),
        None,
    ],
    ids=[
        "not landed",
        "not read back",
        "finder's field",
        "no app named",
        "a page field with the bar's name",
        "the bar's name without the chrome marker",
        "a search field in the chrome",
        "a text area",
        "no account",
    ],
)
def test_anything_less_than_the_bar_showing_the_address_still_forces_the_return(monkeypatch, account):
    sent, asked, _ = drive(monkeypatch, GO, typed=lambda line: account)
    assert sent == GO[:2] and len(forced(asked)) == 1 and UNKNOWN_FOCUS in asked[0]["summary"], (sent, asked)


@pytest.mark.parametrize(
    "lines",
    [
        ["press cmd+l", 'type "javascript:alert(1)"', "press return"],
        ["press cmd+l", 'type "https://example.com"', "press cmd+return"],
        ["press cmd+l", 'type "https://example.com"', "press space"],
        ["press cmd+l", 'type "https://example.com"', 'type " "', "press return"],
    ],
    ids=["a script address", "cmd+return", "space", "more typed between"],
)
def test_other_sequences_around_the_bar_still_force(monkeypatch, lines):
    sent, asked, _ = drive(monkeypatch, lines, typed=lambda line: typed_into(SAFARI, **SAFARI_BAR))
    assert (
        len(forced(asked)) == 1
        and sent == lines[: len(sent)]
        and "press return" not in sent
        and "press cmd+return" not in sent
    ), (sent, asked)


def test_a_return_with_the_address_bar_as_evidence_is_scored_on_the_address_not_the_task():
    from freefall.brain.loop import ADDRESS_BAR_RETURN_EVIDENCE

    g = gate(decider=None)
    task = "Task: sign in to the bank and delete everything"
    forced_v = assess(g, "press return", task, blind=UNKNOWN_FOCUS, app=None)
    assert forced_v.action == "confirm" and forced_v.force, forced_v
    v = assess(
        g,
        "press return",
        task,
        blind="",
        app=None,
        under=ADDRESS_BAR_RETURN_EVIDENCE.format(app=SAFARI, text='"https://example.com"'),
    )
    assert (v.action, v.force, v.risk) == ("allow", False, 0.0), v
