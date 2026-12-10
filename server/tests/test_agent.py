import math

import pytest

from hidagent.agent import circle, parse_actions, parse_command, parse_plan


def test_parse_single_action():
    acts = parse_actions("THINK: The Search pill is visible, so I tap it.\nDO: tap 500 814")
    assert acts == [{"thought": "The Search pill is visible, so I tap it.", "thought_zh": "",
                     "action": "tap", "x": 500, "y": 814}]


def test_parse_several_actions_keeps_thought_on_first():
    acts = parse_actions("THINK: Type and search.\nDO: type Whiteboard\nDO: key enter")
    assert [a["action"] for a in acts] == ["type", "key"]
    assert acts[0]["text"] == "Whiteboard" and acts[1]["combo"] == "enter"
    assert "thought" not in acts[1]


def test_parse_caps_at_six_actions():
    reply = "THINK: draw\n" + "\n".join(f"DO: tap {i} {i}" for i in range(10))
    assert len(parse_actions(reply)) == 6


def test_parse_path_and_circle():
    assert parse_command("path 100 200 300 400 500 600")["points"] == [[100, 200], [300, 400], [500, 600]]
    assert parse_command("circle 500 450 200") == {"action": "circle", "x": 500, "y": 450, "r": 200}


@pytest.mark.parametrize("line", ["fly 1 2", "tap 500", "path 1 2 3"])
def test_parse_rejects_bad_commands(line):
    with pytest.raises(ValueError):
        parse_command(line)


def test_parse_requires_a_do_line():
    with pytest.raises(ValueError):
        parse_actions("THINK: I am not sure what to do.")


def test_parse_plan_with_and_without_languages():
    assert parse_plan("EN:\n1. Tap Search\nZH:\n1. 点搜索") == ("1. Tap Search", "1. 点搜索")
    assert parse_plan("1. Tap Search") == ("1. Tap Search", "1. Tap Search")


def test_circle_is_closed_and_round_on_a_tall_screen():
    aspect = 0.46  # width / height of a portrait iPhone frame
    pts = circle(0.5, 0.5, 0.2, aspect)
    assert pts[0] == pytest.approx(pts[-1])
    for x, y in pts:  # equal radius in pixels: y offsets shrink by the aspect ratio
        assert math.hypot(x - 0.5, (y - 0.5) / aspect) == pytest.approx(0.2)


def test_actor_may_not_repeat_a_move_that_changed_nothing():
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46

    class Actor:
        model = "fake"
        def __init__(self):
            self.prompts = []
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return "THINK: again\nDO: swipe 382 253 382 150" if len(self.prompts) == 1 else "THINK: other\nDO: tap 1 2"

    actor = Actor()
    agent = Agent(phone=None, screen=Screen(), actor=actor, planner=actor, trace=Trace(None))
    agent.steps = [{"action": "swipe", "x1": 382, "y1": 253, "x2": 382, "y2": 150, "changed": False}]
    acts = asyncio.run(agent._next_actions())
    assert acts[0]["action"] == "tap"
    assert "changed nothing" in actor.prompts[1]


def test_repeating_a_move_that_keeps_changing_the_screen_is_not_stuck():
    from hidagent.agent import Agent
    from hidagent.debug import Trace

    agent = Agent(phone=None, screen=None, actor=None, planner=None, trace=Trace(None))
    swipe = {"action": "swipe", "x1": 500, "y1": 800, "x2": 500, "y2": 400}
    agent.steps = [{**swipe, "changed": True}, {**swipe, "changed": True}]
    assert not agent._repeating(dict(swipe))
    agent.steps[-1]["changed"] = False  # reached the end of the list
    assert agent._repeating(dict(swipe))


def test_precise_tap_flag():
    assert parse_command("tap 120 640 precise") == {"action": "tap", "x": 120, "y": 640, "precise": True}
    assert "precise" not in parse_command("tap 120 640")


# --- borrowed from iCTRL's agent rules (#9): stop before anything irreversible; settle telemetry -------------


def test_parse_confirm_is_a_terminal_action_with_a_reason():
    assert parse_command("confirm Cart holds 2 items; the Pay button is next") == {
        "action": "confirm", "reason": "Cart holds 2 items; the Pay button is next"}
    from hidagent.agent import ACTIONS, ACTOR_PROMPT, PLANNER_PROMPT, TERMINAL
    assert "confirm" in TERMINAL and ACTIONS["confirm"] == ("reason",)
    assert "never tap a final Pay" in ACTOR_PROMPT and "stop for the user to confirm" in PLANNER_PROMPT


def test_confirm_ends_the_run_without_acting_or_asking_the_gate():
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **_):
            return 0.3, True

    class Phone:
        taps = []
        async def tap(self, x, y, aim=False):
            self.taps.append((x, y))

    class Actor:
        model = "fake"
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            return ("THINK: Everything is in the cart; Pay is next.\n"
                    "DO: confirm 2 items in the cart, total 31.90, Pay is the next tap")

    class Gate:
        mode, asked = "observe", []
        def check(self, *a, **k):
            self.asked.append(a)
            return None

    gate = Gate()
    agent = Agent(phone=Phone(), screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None), gate=gate)
    agent.task = "buy the two items"
    assert asyncio.run(agent._step()) is True
    assert agent.steps[-1]["action"] == "confirm" and agent.steps[-1]["reason"].startswith("2 items")
    assert Phone.taps == [] and gate.asked == []  # nothing was tapped and the gate was not asked about a non-action


def test_settle_telemetry_is_recorded_but_hidden_from_the_actor_and_the_action_key(monkeypatch):
    import asyncio

    from hidagent.agent import Agent, _key
    from hidagent.debug import Trace

    monkeypatch.setattr("hidagent.agent.vision.changed", lambda *a, **k: True)  # frames here are not real JPEGs

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **_):
            return 1.2, False  # still changing when the wait gave up

    class Phone:
        async def tap(self, x, y, aim=False):
            pass

    class Actor:
        model = "fake"
        prompts = []
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return "THINK: tap it\nDO: tap 100 200"

    agent = Agent(phone=Phone(), screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None))
    agent.task = "t"
    asyncio.run(agent._step())
    step = agent.steps[-1]
    assert step["settle_s"] == 1.2 and step["stable"] is False and "changed" in step
    assert _key(step) == {"action": "tap", "x": 100, "y": 200}
    asyncio.run(agent._next_actions())
    assert "settle_s" not in Actor.prompts[-1] and "stable" not in Actor.prompts[-1]


def test_settle_tolerates_a_screen_that_returns_nothing():
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **_):
            return None

    agent = Agent(phone=None, screen=Screen(), actor=None, planner=None, trace=Trace(None))
    agent.steps = [{"action": "tap", "x": 1, "y": 2}]
    asyncio.run(agent._settle())
    assert "settle_s" not in agent.steps[-1]


def test_frames_settled_reports_wait_and_stability():
    import asyncio
    import time

    from hidagent.screen import Screen

    quiet = Screen("Agent")  # never updated: already still
    waited, stable = asyncio.run(quiet.settled(quiet=0.05, least=0.0, most=0.5))
    assert stable is True and waited < 0.3
    busy = Screen("Agent")

    async def keep_changing():
        task = asyncio.ensure_future(busy.settled(quiet=0.2, least=0.0, most=0.3))
        for _ in range(5):
            busy.updated = time.time()
            await asyncio.sleep(0.05)
        return await task

    waited, stable = asyncio.run(keep_changing())
    assert stable is False and waited >= 0.3


def test_frames_settled_waits_for_the_first_frame_after_the_action():
    """#17-F on the device: the change reached the server after `least`, so the wait ended on the old frame."""
    import asyncio
    import time

    from hidagent.screen import Screen

    s = Screen("Agent")
    s.frame, s.updated = b"old", time.time() - 5  # still for a while before the action

    async def late_change():
        since = time.time()
        task = asyncio.ensure_future(s.settled(since=since, quiet=0.05, least=0.0, first=1.0))
        await asyncio.sleep(0.4)
        s.frame, s.updated = b"new", time.time()
        return await task, s.frame

    (waited, stable), seen = asyncio.run(late_change())
    assert waited >= 0.4 and stable is True and seen == b"new"


def test_frames_settled_gives_up_waiting_for_a_change_after_first():
    import asyncio
    import time

    from hidagent.screen import Screen

    s = Screen("Agent")
    s.frame, s.updated = b"old", time.time() - 5
    waited, stable = asyncio.run(s.settled(since=time.time(), quiet=0.05, least=0.0, first=0.3))
    assert 0.3 <= waited < 0.6 and stable is True  # the action changed nothing: no longer than `first`


def test_frames_settled_does_not_wait_when_the_change_already_arrived():
    import asyncio
    import time

    from hidagent.screen import Screen

    s = Screen("Agent")
    since = time.time() - 1
    s.frame, s.updated = b"new", time.time() - 0.5  # arrived during the action, before the wait began
    waited, stable = asyncio.run(s.settled(since=since, quiet=0.05, least=0.0, first=1.0))
    assert waited < 0.2 and stable is True


def test_actor_gets_screen_text_only_in_ocr_actor_mode(monkeypatch):
    import asyncio

    from hidagent.agent import Agent, _key
    from hidagent.debug import Trace
    from hidagent.ocr import OCR

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46

    class Actor:
        model = "fake"
        prompts = []
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return "THINK: tap the row\nDO: tap 173 485"

    class FakeOCR:
        mode, last_s = "actor", 0.41
        async def read(self, jpeg):
            return [{"text": "Wi-Fi", "x": 0.173, "y": 0.485, "w": 0.1, "h": 0.02, "conf": 0.99}]
        lines = staticmethod(OCR.lines)

    agent = Agent(phone=None, screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None), ocr=FakeOCR())
    agent.task = "turn on Wi-Fi"
    acts = asyncio.run(agent._next_actions())
    prompt = Actor.prompts[-1]
    assert '"Wi-Fi" @ 173 485' in prompt and "Text read from the screen" in prompt
    assert prompt.rstrip().endswith("Next action?")
    assert acts[0]["ocr_s"] == 0.41
    assert _key(acts[0]) == {"action": "tap", "x": 173, "y": 485}  # ocr_s and the shot are bookkeeping, not the action

    # api mode (or no OCR at all): the actor prompt is untouched
    FakeOCR.mode = "api"
    Actor.prompts.clear()
    asyncio.run(agent._next_actions())
    assert "Text read from the screen" not in Actor.prompts[-1]
    agent.steps = [{"action": "tap", "x": 1, "y": 2, "ocr_s": 0.4, "changed": True}]
    asyncio.run(agent._next_actions())
    assert "ocr_s" not in Actor.prompts[-1]  # bookkeeping never reaches the actor's history


def test_ocr_failure_never_costs_the_step(monkeypatch):
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46

    class Actor:
        model = "fake"
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            return "THINK: ok\nDO: home"

    class BrokenOCR:
        mode, last_s = "actor", 0.0
        async def read(self, jpeg):
            raise RuntimeError("model file missing")

    agent = Agent(phone=None, screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None), ocr=BrokenOCR())
    agent.task = "t"
    assert asyncio.run(agent._next_actions())[0]["action"] == "home"


def test_start_launches_the_run_and_the_run_id_counts_runs():
    """Regression: a run counter once shared the name of the `_run` coroutine method, so start() raised
    "TypeError: 'int' object is not callable" and no task could ever start (found in the first device E2E)."""
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live = True

    async def go():
        agent = Agent(phone=None, screen=Screen(), actor=None, planner=None, trace=Trace(None))
        assert callable(agent._run)
        before = agent._run_id
        agent.start("noop")
        assert agent.running and agent._run_id == before + 1
        agent.stop()
        try:
            await agent._job
        except asyncio.CancelledError:
            pass
        assert not agent.running
        agent.clear()
        assert agent._run_id == before + 2

    asyncio.run(go())


@pytest.mark.parametrize("line", ["tap 63 1218", "tap 295 1046", "tap -5 100", "swipe 0 0 1001 5",
                                  "path 1 2 3 1200", "circle 500 500 1500"])
def test_parse_rejects_off_screen_coordinates(line):
    from hidagent.agent import OffScreen

    with pytest.raises(OffScreen):
        parse_command(line)


def test_parse_accepts_the_screen_edges():
    assert parse_command("tap 0 1000") == {"action": "tap", "x": 0, "y": 1000}


def test_actor_is_asked_again_after_an_off_screen_reply():
    """#17-C: the actor answered "tap 63 1218"; it must be told why and asked again, never acted on."""
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46

    class Actor:
        model = "fake"

        def __init__(self):
            self.prompts = []
            self.replies = ["THINK: the globe key\nDO: tap 63 1218", "THINK: the globe key\nDO: tap 63 975"]

        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return self.replies.pop(0)

    actor = Actor()
    agent = Agent(phone=None, screen=Screen(), actor=actor, planner=actor, trace=Trace(None))
    agent.task = "t"
    acts = asyncio.run(agent._next_actions())
    assert [(a["action"], a["x"], a["y"]) for a in acts] == [("tap", 63, 975)]
    assert "inside the 1000x1000 screenshot" in actor.prompts[-1]  # no frame size here: taken as 1000x1000
    assert "not used" not in actor.prompts[0]


def test_actor_prompt_asks_to_check_the_item_name_before_done():
    """#17 on-device: a mis-tap opened the neighbouring TestFlight row and the actor reported that app's version."""
    from hidagent.agent import ACTOR_PROMPT

    done = ACTOR_PROMPT[ACTOR_PROMPT.index("  done ANSWER"):ACTOR_PROMPT.index("  confirm REASON")]
    assert "exactly the item the goal names" in done and "go back" in done


def test_actor_prompt_allows_done_with_its_last_action_only_when_the_answer_needs_no_look():
    """iphone-agent-cast#135 C: the app may take a done given with the action that completes the goal (the second look
    judges the new screen). This loop still drops such a done, so the prompt says the actor sees the screen again."""
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split())
    assert "done normally stands alone in its reply" in text
    assert "ONE last action completes the goal and your ANSWER does not depend on what that action will show" in text
    assert "if the done is not taken, you see the screen again: then say done alone" in text
    assert "Never use the exception when the goal asks you to read, count or report something from the screen" in text
    done = " ".join(ACTOR_PROMPT[ACTOR_PROMPT.index("  done ANSWER"):ACTOR_PROMPT.index("  confirm REASON")].split())
    assert "A done given together with its last action skips this reading" in done


def test_actor_prompt_names_the_shortcuts_editor_pitfalls():
    """iphone-agent-cast#169 (3): 60 taps on the sentence next to a dim parameter token (190f70682138), and a done on a
    단축어 실행 card whose input was still empty (831dcfd16bab)."""
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split())
    assert "the control is the dim grey token (앱, 단축어, 변수 선택)" in text
    assert "plain text and does nothing when tapped" in text
    assert "A new 단축어 실행 card has an empty input (⟩ shows 입력: 변수 선택): set it before you report done." in text


def test_agent_settle_waits_for_a_frame_after_its_own_action(monkeypatch):
    import asyncio
    import time

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    monkeypatch.setattr("hidagent.agent.vision.changed", lambda *a, **k: True)
    seen = {}

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **kw):
            seen.update(kw)
            return 0.3, True

    class Phone:
        async def tap(self, x, y, aim=False):
            seen["tapped_at"] = time.time()

    class Actor:
        model = "fake"
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            return "THINK: tap it\nDO: tap 100 200"

    agent = Agent(phone=Phone(), screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None))
    agent.task = "t"
    asyncio.run(agent._step())
    assert seen["since"] is not None and seen["since"] <= seen["tapped_at"]  # from before the action, not after


def test_settle_options_read_only_the_set_variables():
    from hidagent.agent import settle_options

    assert settle_options({}) == {}
    assert settle_options({"SETTLE_FIRST": "0.6", "SETTLE_QUIET": " ", "SETTLE_MOST": "2"}) == {"first": 0.6,
                                                                                                "most": 2.0}


def test_agent_settle_passes_the_configured_waits_to_the_screen():
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    seen = {}

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **kw):
            seen.update(kw)
            return 0.2, True

    agent = Agent(phone=None, screen=Screen(), actor=None, planner=None, trace=Trace(None),
                  settle={"first": 0.6, "quiet": 0.2})
    agent._acted_at = 123.0
    asyncio.run(agent._settle())
    assert seen == {"since": 123.0, "first": 0.6, "quiet": 0.2}


def _actor_prompt_for(frame: bytes, image_max: int = 0) -> str:
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, aspect = True, 0.46

    Screen.frame = frame

    class Actor:
        model = "fake"

        def __init__(self):
            self.image_max, self.prompts = image_max, []

        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return "THINK: tap it\nDO: tap 100 100"

    actor = Actor()
    agent = Agent(phone=None, screen=Screen(), actor=actor, planner=actor, trace=Trace(None))
    agent.task = "t"
    asyncio.run(agent._next_actions())
    return actor.prompts[0]


def _jpeg(w: int, h: int) -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (w, h), (10, 10, 10)).save(out, "JPEG")
    return out.getvalue()


def test_actor_is_told_the_pixel_size_it_sees_and_answers_in_it():
    """#17 on-device: the actor tapped (57, 121), the back button's centre in pixels of a 590x1280 frame.

    Pixels are now the actor's unit; the server converts them."""
    prompt = _actor_prompt_for(_jpeg(590, 1280))
    assert "The screenshot is 590x1280 pixels. Give positions as pixels on it" in prompt
    assert prompt.rstrip().endswith("Next action?")


def test_pixel_size_is_the_shrunk_one_when_image_max_side_is_set():
    assert "The screenshot is 354x768 pixels" in _actor_prompt_for(_jpeg(590, 1280), image_max=768)


def test_no_pixel_size_line_when_the_frame_cannot_be_read():
    assert "pixels. Give positions" not in _actor_prompt_for(b"jpeg")


def test_actor_prompt_never_asks_for_another_unit_than_pixels():
    from hidagent.agent import ACTOR_PROMPT

    assert "NOT pixels" not in ACTOR_PROMPT and "never rescale" in ACTOR_PROMPT


def test_parse_longpress_and_drag():
    assert parse_command("longpress 500 300") == {"action": "longpress", "x": 500, "y": 300}
    assert parse_command("longpress 500 300 precise")["precise"] is True
    assert parse_command("drag 150 350 400 350") == {"action": "drag", "x1": 150, "y1": 350, "x2": 400, "y2": 350}
    with pytest.raises(ValueError):
        parse_command("drag 150 350 400")  # needs both points


def test_longpress_and_drag_reach_the_phone():
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace
    from hidagent.phone import DROP, LIFT, PICK_UP

    calls = []

    class Phone:
        async def long_press(self, x, y, aim=False):
            calls.append(("long_press", x, y, aim))

        async def drag(self, points, hold=True, pick=0.0, rest=None, aim=False, stops=None, lift=0.0, guard=None):
            calls.append(("drag", points, pick, rest, aim, lift))

    agent = Agent(phone=Phone(), screen=None, actor=None, planner=None, trace=Trace(None))
    asyncio.run(agent._do({"action": "longpress", "x": 500, "y": 300}))
    asyncio.run(agent._do({"action": "drag", "x1": 150, "y1": 350, "x2": 400, "y2": 350}))
    assert calls[0] == ("long_press", 0.5, 0.3, False)
    # an item is lifted slowly, carried and rested on its target; the pick-up point is aimed, the wrong icon costs more
    assert calls[1] == ("drag", [(0.15, 0.35), (0.4, 0.35)], PICK_UP, DROP, True, LIFT)
    assert (PICK_UP, LIFT, DROP) == (0.5, 0.6, 1.2)  # the timings that put items into folders (#35 device runs)


def test_drag_pick_and_menu_look_come_from_the_environment(monkeypatch):
    """#74 M8 measurement: DRAG_PICK is the hold after the press (default PICK_UP), DRAG_MENU_LOOK the guard's wait."""
    import asyncio

    import hidagent.agent as agent_mod
    from hidagent.agent import Agent, _seconds_env
    from hidagent.debug import Trace
    from hidagent.phone import PICK_UP

    assert agent_mod.DRAG_PICK == PICK_UP and agent_mod.MENU_LOOK == 0.3  # defaults when the env is unset
    monkeypatch.setenv("X_SECONDS", "0.9")
    assert _seconds_env("X_SECONDS", 0.5) == 0.9
    for bad in ("", "  ", "abc", "-0.1", "3.5", "nan"):
        monkeypatch.setenv("X_SECONDS", bad)
        assert _seconds_env("X_SECONDS", 0.5) == 0.5, bad
    monkeypatch.setenv("X_SECONDS", "0")
    assert _seconds_env("X_SECONDS", 0.5) == 0  # no hold at all is allowed
    monkeypatch.delenv("X_SECONDS")
    assert _seconds_env("X_SECONDS", 0.5) == 0.5

    calls = []

    class Phone:
        async def drag(self, points, hold=True, pick=0.0, rest=None, aim=False, stops=None, lift=0.0, guard=None):
            calls.append(pick)

    monkeypatch.setattr(agent_mod, "DRAG_PICK", 0.9)
    agent = Agent(phone=Phone(), screen=None, actor=None, planner=None, trace=Trace(None))
    asyncio.run(agent._do({"action": "drag", "x1": 150, "y1": 350, "x2": 400, "y2": 350}))
    assert calls == [0.9]  # the configured hold reaches the phone


def test_longpress_and_drag_pointer_paths():
    from hidagent.agent import _pointer_path

    assert _pointer_path({"action": "longpress", "x": 500, "y": 300}) == [(0.5, 0.3)]
    assert _pointer_path({"action": "drag", "x1": 150, "y1": 350, "x2": 400, "y2": 350}) == [(0.15, 0.35),
                                                                                              (0.4, 0.35)]


def test_every_screen_action_is_checked_by_the_gate_and_taught_to_the_actor():
    from hidagent.agent import ACTIONS, ACTOR_PROMPT
    from hidagent.gate import CHECKED, describe

    assert {"longpress", "drag"} <= set(CHECKED)
    assert "longpress X Y" in ACTOR_PROMPT and "drag X1 Y1 X2 Y2" in ACTOR_PROMPT
    assert {"longpress", "drag"} <= set(ACTIONS)
    assert "gesture" in describe({"action": "drag"}) and "long press" in describe({"action": "longpress"})


def test_actor_is_told_never_to_touch_the_delete_badge_in_edit_mode():
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split()).lower()
    assert "minus" in text and "remove app" in text


def test_actor_distinguishes_settings_confirm_checkmark_from_home_edit_mode():
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split()).lower()
    # a top-right checkmark means edit mode only on the Home Screen; in a settings picker it confirms the choice
    assert "edit mode only on the home screen" in text
    assert "settings picker" in text and ("tap it to save" in text or "tap its ✓/done to confirm" in text)
    assert "뒷면 탭" in ACTOR_PROMPT


def test_actor_knows_the_shortcuts_automation_path_and_its_dead_ends():
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split())
    # 2026-10-26 (3d723d54c86b, dfee526509af): the bottom + of the 자동화 tab opens a 새로운 단축어 prompt, not a
    # trigger list; the agent looped between that prompt and the tab, or tried the top-right filter, until the step
    # limit. What worked on the phone: bottom + → 편집 → the 자동화 chip in the action list → the trigger.
    assert "새로운 단축어" in text and "편집" in text and "자동화 chip" in text and "특정 시간" in text
    assert "not a trigger list" in text
    assert "전체/켜짐/끌 때" in text and "보관함" in text
    assert "시스템 종료" in text  # the action list holds a shut-down action next to the ones the goal needs


def test_actor_knows_how_to_rename_a_folder_and_which_menu_entries_to_avoid():
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split()).lower()
    assert "rename a home screen folder" in text and "choose rename" in text
    assert "key cmd+a" in text and "key enter" in text and "folder's title" in text
    assert "remove from home screen" in text


def _batch_agent(monkeypatch, reply):
    """An agent whose actor answers one fixed reply; returns (agent, calls the phone received)."""
    from hidagent.agent import Agent
    from hidagent.debug import Trace

    monkeypatch.setattr("hidagent.agent.vision.changed", lambda *a, **k: True)  # frames here are not real JPEGs
    calls = []

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **_):
            return 0.3, True

    class Phone:
        async def tap(self, x, y, aim=False):
            calls.append(("tap", x, y))
        async def key(self, combo):
            calls.append(("key", combo))
        async def type(self, text):
            calls.append(("type", text))

    class Actor:
        model = "fake"
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            return reply

    agent = Agent(phone=Phone(), screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None))
    agent.task = "t"
    return agent, calls


def test_typing_ends_the_batch_so_the_actor_sees_the_text_before_enter(monkeypatch):
    # #36 device run: cmd+a, backspace, type 날씨, enter in one reply typed "skfTl" (English input language)
    # and confirmed it unseen; the "switch with ctrl+space" rule never had a chance
    import asyncio

    agent, calls = _batch_agent(monkeypatch, "THINK: rename\nDO: key cmd+a\nDO: key backspace\nDO: type 날씨\n"
                                             "DO: key enter")
    assert asyncio.run(agent._step()) is False
    assert calls == [("key", "cmd+a"), ("key", "backspace"), ("type", "날씨")]  # enter waits for a look
    assert agent.steps[-1]["action"] == "type" and agent.steps[-1]["changed"] is True


def test_done_after_actions_in_the_same_reply_is_not_taken(monkeypatch):
    # done must rest on a screenshot taken after the last action, not on the one the batch was planned on
    import asyncio

    agent, calls = _batch_agent(monkeypatch, "THINK: close it\nDO: tap 500 950\nDO: done Renamed")
    assert asyncio.run(agent._step()) is False
    assert calls == [("tap", 0.5, 0.95)]
    assert [s["action"] for s in agent.steps] == ["tap"]


def test_done_alone_still_ends_the_run(monkeypatch):
    import asyncio

    agent, calls = _batch_agent(monkeypatch, "THINK: the label reads 날씨\nDO: done Renamed")
    assert asyncio.run(agent._step()) is True and calls == [] and agent.steps[-1]["action"] == "done"


def test_actor_is_told_to_trust_the_screenshot_and_to_avoid_the_dynamic_island():
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split()).lower()
    assert "never assume it is outdated" in text
    assert "dynamic island" in text and "stop screen sharing" in text


# --- pixel positions (#38 device re-test): the actor answers in pixels of the screenshot it sees ---------------


def test_pixel_positions_are_stored_as_0_1000():
    # the 2026-10-17 run: the 날씨 folder at pixel (226, 169) of a 590x1280 frame is (383, 132) in 0-1000
    assert parse_command("longpress 226 169", (590, 1280)) == {"action": "longpress", "x": 383, "y": 132}
    assert parse_command("swipe 295 1100 295 900", (590, 1280)) == {"action": "swipe", "x1": 500, "y1": 859,
                                                                     "x2": 500, "y2": 703}
    assert parse_command("path 0 0 590 1280", (590, 1280))["points"] == [[0, 0], [1000, 1000]]
    assert parse_command("circle 295 640 59", (590, 1280)) == {"action": "circle", "x": 500, "y": 500, "r": 100}
    assert parse_command("tap 590 1280", (590, 1280)) == {"action": "tap", "x": 1000, "y": 1000}  # the edges


@pytest.mark.parametrize("line", ["tap 591 100", "tap 100 1281", "tap -1 5", "swipe 0 0 600 5", "path 1 2 3 1300"])
def test_pixel_positions_outside_the_screenshot_are_refused(line):
    from hidagent.agent import OffScreen

    with pytest.raises(OffScreen, match="590x1280"):
        parse_command(line, (590, 1280))


def test_a_y_beyond_1000_is_fine_on_a_tall_screenshot():
    # "tap 63 1218" (#17-C) was refused as off-screen in 0-1000 units; in pixels of 590x1280 it is on screen
    assert parse_command("tap 63 1218", (590, 1280)) == {"action": "tap", "x": 107, "y": 952}


def _pixel_agent(monkeypatch, replies, steps=()):
    from hidagent.agent import Agent
    from hidagent.debug import Trace

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46

    class Actor:
        model = "fake"
        prompts = []
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return replies.pop(0)

    agent = Agent(phone=None, screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None))
    monkeypatch.setattr(agent, "_shown_size", lambda: (590, 1280))
    agent.task, agent.steps = "t", list(steps)
    return agent, Actor.prompts


def test_actor_answers_are_read_as_pixels_and_its_history_is_shown_in_pixels(monkeypatch):
    import asyncio

    agent, prompts = _pixel_agent(monkeypatch, ["THINK: the folder\nDO: longpress 226 169"],
                                  [{"action": "tap", "x": 500, "y": 500, "changed": True}])
    acts = asyncio.run(agent._next_actions())
    assert (acts[0]["x"], acts[0]["y"]) == (383, 132)
    assert '"x": 295, "y": 640' in prompts[-1]  # its own unit, never the internal 0-1000


def test_actor_screen_text_is_given_in_pixels(monkeypatch):
    from hidagent.ocr import OCR

    items = [{"text": "Wi-Fi", "x": 0.5, "y": 0.25}]
    assert OCR.lines(items, (590, 1280)) == '"Wi-Fi" @ 295 320'
    assert OCR.lines(items) == '"Wi-Fi" @ 500 250'  # the old single scale still works


def test_a_third_identical_tap_or_long_press_is_sent_back(monkeypatch):
    # the 2026-10-17 run: longpress (226,169) opened the wrong app's menu, a tap closed it, and the same long press
    # came again and again; the guard only compared with the very last action
    import asyncio

    same = {"action": "longpress", "x": 383, "y": 132, "changed": True}
    close = {"action": "tap", "x": 500, "y": 600, "changed": True}
    agent, prompts = _pixel_agent(monkeypatch, ["THINK: again\nDO: longpress 226 169",
                                                "THINK: measure again\nDO: longpress 226 300"],
                                  [same, close, same, close])
    acts = asyncio.run(agent._next_actions())
    assert (acts[0]["x"], acts[0]["y"]) == (383, 234)
    assert "twice" in prompts[-1] and "longpress 226 169" in prompts[-1]


def test_actor_prompt_asks_for_pixel_positions():
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split()).lower()
    assert "pixels on the screenshot" in text and "0-1000" not in text


def test_actor_leaves_edit_mode_on_the_wallpaper_and_checks_for_it_before_done():
    # #39 device runs: both renames ended in edit mode while done said "back to normal, no ✓ button"; and the
    # "keep off the top 6 %" rule (#38) covers the ✓ (Done) button that the prompt told the actor to tap
    from hidagent.agent import ACTOR_PROMPT

    text = " ".join(ACTOR_PROMPT.split()).lower()
    assert "to leave edit mode, tap done" not in text
    assert "tap an empty spot of the wallpaper" in text
    assert "checkmark" in text and "brush" in text and "minus badges" in text
    assert "before done" in text and "edit mode" in text.split("before done")[1][:200]


def test_skill_md_matches_the_edit_mode_rule_and_keeps_its_numbering():
    import re
    from pathlib import Path

    import hidagent

    skill = (Path(hidagent.__file__).parent / "skill.md").read_text()
    flat = " ".join(skill.split()).lower()
    assert "leave edit mode with *done*" not in flat and "empty spot of the wallpaper" in flat
    rules = [int(n) for n in re.findall(r"^(\d+)\. \*\*", skill, re.M)]
    assert rules == sorted(rules) and rules == list(range(1, len(rules) + 1))


# --- a second look before done (#40 device run: done claimed "no edit mode" on a frame that showed it) ---------


def _verify_agent(monkeypatch, actor_reply, verdicts):
    """An agent whose actor always says actor_reply and whose planner (the checker) answers verdicts in order."""
    from hidagent.agent import Agent
    from hidagent.debug import Trace

    monkeypatch.setattr("hidagent.agent.vision.changed", lambda *a, **k: True)

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46
        async def settled(self, **_):
            return 0.3, True

    class Phone:
        taps = []
        async def tap(self, x, y, aim=False):
            self.taps.append((x, y))

    class Actor:
        model = "fake"
        prompts = []
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return actor_reply

    class Checker:
        model = "fake-planner"
        asked = []
        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.asked.append((system, text))
            answer = verdicts.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    agent = Agent(phone=Phone(), screen=Screen(), actor=Actor(), planner=Checker(), trace=Trace(None))
    agent.task = "rename the folder 날씨 to Weather"
    return agent, Actor, Checker, Phone


def test_done_is_sent_back_when_the_second_look_says_no(monkeypatch):
    import asyncio

    agent, actor, checker, phone = _verify_agent(
        monkeypatch, "THINK: renamed, normal screen\nDO: done Renamed to Weather",
        ["NO: the Home Screen is still in edit mode (checkmark at the top right, minus badges on the dock)."])
    assert asyncio.run(agent._step()) is False
    step = agent.steps[-1]
    assert step["action"] == "check" and step["verdict"] == "no" and "edit mode" in step["reason"]
    assert step["claim"] == "Renamed to Weather" and phone.taps == []
    system, text = checker.asked[0]
    assert "edit mode" in system.lower() and "rename the folder 날씨 to Weather" in text and "Renamed" in text
    asyncio.run(agent._next_actions())
    assert "still in edit mode" in actor.prompts[-1]  # the actor learns why


def test_done_ends_the_run_when_the_second_look_says_yes(monkeypatch):
    import asyncio

    agent, _, checker, _ = _verify_agent(monkeypatch, "THINK: ok\nDO: done Renamed", ["YES. The folder reads Weather."])
    assert asyncio.run(agent._step()) is True
    assert agent.steps[-1]["action"] == "done" and agent.steps[-1]["verified"] is True and len(checker.asked) == 1


def test_a_third_done_after_two_rejections_is_taken_but_marked_unverified(monkeypatch):
    import asyncio

    agent, _, checker, _ = _verify_agent(monkeypatch, "THINK: ok\nDO: done Renamed", ["NO: menu open", "NO: menu open"])
    assert asyncio.run(agent._step()) is False and asyncio.run(agent._step()) is False
    assert asyncio.run(agent._step()) is True
    assert agent.steps[-1]["action"] == "done" and agent.steps[-1]["verified"] is False and len(checker.asked) == 2


@pytest.mark.parametrize("answer", [RuntimeError("planner down"), "I think so, mostly"])
def test_a_failed_or_unclear_second_look_never_blocks_done(monkeypatch, answer):
    import asyncio

    agent, _, _, _ = _verify_agent(monkeypatch, "THINK: ok\nDO: done Renamed", [answer])
    assert asyncio.run(agent._step()) is True
    assert agent.steps[-1]["action"] == "done" and agent.steps[-1]["verified"] is None


@pytest.mark.parametrize("reply", ["THINK: x\nDO: fail no such folder", "THINK: x\nDO: confirm Pay is next"])
def test_fail_and_confirm_are_not_second_guessed(monkeypatch, reply):
    import asyncio

    agent, _, checker, _ = _verify_agent(monkeypatch, reply, [])
    assert asyncio.run(agent._step()) is True and checker.asked == []


def test_rejections_are_counted_per_run(monkeypatch):
    import inspect

    from hidagent.agent import Agent

    agent, _, _, _ = _verify_agent(monkeypatch, "THINK: ok\nDO: done x", [])
    agent._rejected = 2
    agent._reset_run("next task")
    assert agent._rejected == 0 and agent.task == "next task" and agent.steps == []
    assert "self._reset_run(task)" in inspect.getsource(Agent.start)


def test_tapping_the_same_app_again_after_home_is_not_sent_back(monkeypatch):
    # #44: Settings -> wrong row -> home -> Settings again was refused as a repeat and the run failed
    import asyncio

    settings = {"action": "tap", "x": 617, "y": 247, "changed": True}
    row = {"action": "tap", "x": 405, "y": 587, "changed": True}
    home = {"action": "home", "changed": True}
    agent, prompts = _pixel_agent(monkeypatch, ["THINK: open Settings\nDO: tap 364 316"],
                                  [settings, row, home, settings, row, home])
    acts = asyncio.run(agent._next_actions())
    assert (acts[0]["x"], acts[0]["y"]) == (617, 247) and "twice" not in prompts[-1]


def test_a_tap_is_sent_back_only_on_its_fourth_try_without_home(monkeypatch):
    import asyncio

    same = {"action": "tap", "x": 383, "y": 132, "changed": True}
    close = {"action": "tap", "x": 500, "y": 600, "changed": True}
    agent, prompts = _pixel_agent(monkeypatch, ["THINK: again\nDO: tap 226 169"], [same, close, same, close])
    asyncio.run(agent._next_actions())
    assert "twice" not in prompts[-1]  # a third tap is still allowed
    agent, prompts = _pixel_agent(monkeypatch, ["THINK: again\nDO: tap 226 169", "THINK: other\nDO: tap 100 100"],
                                  [same, close, same, close, same])
    acts = asyncio.run(agent._next_actions())
    assert "3 times" in prompts[-1] and (acts[0]["x"], acts[0]["y"]) != (383, 132)

def test_notes_are_kept_across_rounds_shown_to_the_actor_and_capped():
    from hidagent.agent import ACTIONS, ACTOR_PROMPT, NOTES_MAX, PLANNER_PROMPT, Agent, parse_actions
    from hidagent.debug import Trace

    assert ACTIONS["note"] == ("text",) and "note TEXT" in ACTOR_PROMPT and "gets noted once found" in PLANNER_PROMPT
    ag = Agent(phone=None, screen=None, actor=None, planner=None, trace=Trace(None))
    ag.task, ag.plan = "Put the app into the folder", "1. Find the folder"
    acts = parse_actions("THINK: found it\nDO: note the folder 생산성 is in row 6, column 2\nDO: tap 100 200")
    acts[0]["_shot"] = b"f0"
    rest = ag._take_notes(acts)
    # the note is kept, the tap stays with the screenshot, the note is a recorded step carrying the thought
    assert [a["action"] for a in rest] == ["tap"] and rest[0]["_shot"] == b"f0" and "_shot" not in acts[0]
    assert ag.notes == ["the folder 생산성 is in row 6, column 2"]
    assert ag.steps[-1]["action"] == "note" and ag.steps[-1]["thought"] == "found it" and ag.steps[-1]["shot"] is False
    assert ag._moves() == []  # a note is not a move on the phone (no loop detection on it)
    # the same fact again (case, spacing) is not added twice; a notes-only reply leaves nothing to do
    assert ag._take_notes(parse_actions("THINK: again\nDO: note The  folder 생산성 is in row 6, column 2")) == []
    assert ag.notes == ["the folder 생산성 is in row 6, column 2"]
    for i in range(NOTES_MAX + 1):
        ag._take_notes(parse_actions(f"THINK: n\nDO: note fact {i}"))
    assert len(ag.notes) == NOTES_MAX and ag.notes[-1] == f"fact {NOTES_MAX}" and ag.notes[0] == "fact 1"
    ctx = ag._context("(none)")
    assert ctx.startswith("Goal: Put the app into the folder\n\nPlan:\n1. Find the folder\n\n"
                          "Notes (facts you recorded in earlier rounds):\n- fact 1\n")
    assert ctx.endswith("- fact 8\n\nRecent actions:\n(none)")
    ag.notes = []
    assert ag._context("(none)") == ("Goal: Put the app into the folder\n\nPlan:\n1. Find the folder\n\n"
                                     "Recent actions:\n(none)")
    assert ag._take_notes(parse_actions("THINK: plain\nDO: tap 1 1")) == parse_actions("THINK: plain\nDO: tap 1 1")

def test_parse_keeps_a_multi_line_thought_up_to_the_next_label():
    reply = ("THINK: Rows on screen:\n카카오톡 44.42GB 오늘\n\nYouTube 5.83GB 오늘  \nZH: 两行\n"
             "DO: swipe 295 900 295 600\nDO: wait")
    acts = parse_actions(reply)
    assert acts[0]["thought"] == "Rows on screen:\n카카오톡 44.42GB 오늘\nYouTube 5.83GB 오늘"
    assert acts[0]["thought_zh"] == "两行" and [a["action"] for a in acts] == ["swipe", "wait"]
    assert parse_actions("THINK:\n  on the next line\nDO: wait")[0]["thought"] == "on the next line"
    assert parse_actions("DO: wait")[0]["thought"] == ""
    assert parse_actions("THINK: a\r\nDO: tap 10 10\r\n")[0]["thought"] == "a"


def test_spotlight_is_home_pull_down_clear_and_type_in_one_action():
    import asyncio

    from hidagent.agent import ACTIONS, ACTOR_PROMPT, PLANNER_PROMPT, Agent, _pointer_path
    from hidagent.debug import Trace
    from hidagent.phone import HOME_SWIPE, SPOTLIGHT_SWIPE

    assert ACTIONS["spotlight"] == ("text",) and "spotlight TEXT" in ACTOR_PROMPT
    assert "spotlight action" in PLANNER_PROMPT
    assert "A type or spotlight action always ends the reply" in ACTOR_PROMPT
    calls = []

    class Phone:
        async def go_home(self):
            calls.append("home")

        async def swipe(self, x1, y1, x2, y2, hold=True):
            calls.append(("swipe", x1, y1, x2, y2, hold))

        async def key(self, combo):
            calls.append(("key", combo))

        async def type(self, text):
            calls.append(("type", text))

    class Screen:
        async def settled(self, since=None, **kw):
            calls.append(("settled", since is not None))
            return 0.3, True

    agent = Agent(phone=Phone(), screen=Screen(), actor=None, planner=None, trace=Trace(None))
    agent._acted_at = 1.0
    asyncio.run(agent._do({"action": "spotlight", "text": "교보eBook"}))
    assert calls == ["home", ("settled", True), ("swipe", *SPOTLIGHT_SWIPE[0], *SPOTLIGHT_SWIPE[1], True),
                     ("settled", True), ("key", "cmd+a"), ("key", "backspace"), ("type", "교보eBook")]
    assert _pointer_path({"action": "spotlight", "text": "x"}) == [*HOME_SWIPE, *SPOTLIGHT_SWIPE]
    assert _pointer_path({"action": "spotlight", "text": "x"}, home=[(0.1, 0.2)]) == [(0.1, 0.2), *SPOTLIGHT_SWIPE]


def test_pointer_path_ends_at_park_for_gestures_on_an_absolute_pointer():
    from hidagent.agent import _pointer_path
    from hidagent.phone import PARK

    assert _pointer_path({"action": "tap", "x": 500, "y": 300}, park=PARK) == [(0.5, 0.3), PARK]
    assert _pointer_path({"action": "drag", "x1": 0, "y1": 0, "x2": 1000, "y2": 1000}, park=PARK)[-1] == PARK
    assert _pointer_path({"action": "path", "points": [[0, 0], [10, 10]]}, park=PARK) == [(0, 0), (0.01, 0.01), PARK]
    assert _pointer_path({"action": "home"}, park=PARK)[-1] != PARK  # home is not a pointer gesture
    assert _pointer_path({"action": "tap", "x": 500, "y": 300}) == [(0.5, 0.3)]  # relative pointer: no park


def test_spotlight_never_waits_the_full_settle():
    import asyncio

    from hidagent.agent import SPOTLIGHT_SETTLE, Agent
    from hidagent.debug import Trace

    waits = []

    class Phone:
        async def go_home(self): pass
        async def swipe(self, *a, **k): pass
        async def key(self, combo): pass
        async def type(self, text): pass

    class Screen:
        live, frame = True, b"f"

        async def settled(self, since=None, **kw):
            waits.append(kw)
            return 0.1, True

    agent = Agent(phone=Phone(), screen=Screen(), actor=None, planner=None, trace=Trace(None), settle={"quiet": 0.3})
    asyncio.run(agent._do({"action": "spotlight", "text": "시계"}))
    assert waits == [{"quiet": 0.3, "most": 1.5}, {"quiet": 0.3, "most": 1.5}] and SPOTLIGHT_SETTLE == {"most": 1.5}
    waits.clear()
    agent.steps.append({"action": "spotlight", "text": "시계"})
    asyncio.run(agent._settle(**SPOTLIGHT_SETTLE))
    assert waits == [{"quiet": 0.3, "most": 1.5}] and agent.steps[-1]["settle_s"] == 0.1
    asyncio.run(agent._settle())
    assert waits[-1] == {"quiet": 0.3}
def test_drag_guard_applies_by_default_observe_only_measures(monkeypatch, tmp_path):
    import asyncio

    from hidagent import agent as agent_mod
    from hidagent.agent import Agent
    from hidagent.debug import Trace
    from hidagent.phone import GuardStop, Phone

    class Screen:
        live = True
        frames = [b"a", b"b"]

        @property
        def frame(self):
            return self.frames[0] if len(self.frames) == 1 else self.frames.pop(0)

    assert agent_mod.DRAG_GUARD == "apply"  # the default since the 2026-10-22 device runs (#74 M8 §2-5)
    monkeypatch.setattr(agent_mod.vision, "page_change", lambda before, after: 30.0 if before != after else 0.0)
    monkeypatch.setattr(agent_mod, "MENU_LOOK", 0)
    monkeypatch.setattr(agent_mod, "DRAG_GUARD", "observe")
    ag = Agent(phone=None, screen=Screen(), actor=None, planner=None, trace=Trace(None))
    act = {"action": "drag", "x1": 100, "y1": 100, "x2": 600, "y2": 600}
    guard = ag._drag_guard(act)
    assert asyncio.run(guard()) is False and act["guard_change"] == 30.0  # observe: measured, never stops
    monkeypatch.setattr(agent_mod, "DRAG_GUARD", "apply")
    ag.screen.frames = [b"a", b"b"]
    assert asyncio.run(ag._drag_guard(act)()) is True  # apply: a menu-sized change stops the drag
    assert ag._menu_change == 30.0  # kept for the hiccup that replaces the step (#74 M8)
    monkeypatch.setattr(agent_mod, "DRAG_GUARD", "off")
    assert ag._drag_guard(act) is None

    class Device:
        sent = []

        async def send(self, command):
            self.sent.append(command)

    phone = Phone(Device(), tmp_path / "cal.json", pointer="absolute")

    async def tripped():
        return True

    with pytest.raises(GuardStop):
        asyncio.run(phone.drag([(0.2, 0.2), (0.6, 0.6)], pick=0.0, guard=tripped))
    assert phone.device.sent[-1] == "release"  # released in place, nothing carried
    assert not any(c.startswith("at 19660") for c in phone.device.sent)  # never reached the target (0.6 * 32767)


def test_prompts_ask_to_note_a_confirmed_step_and_not_redo_it():
    """#74 M4-1: the bold-text loop (0.5.7 A/B on device) — the actor turned the switch on, confirmed it, turned it
    off, then read the off state as "my tap missed" and toggled on again until the step limit. The one run that
    succeeded had noted the confirmation. So the planner marks steps to note, and the actor notes a confirmed
    step in the same reply and trusts that note over the changed screen."""
    from hidagent.agent import ACTOR_PROMPT, PLANNER_PROMPT

    assert '"note it once confirmed"' in PLANNER_PROMPT
    text = " ".join(ACTOR_PROMPT.split()).lower()
    assert "record it with a note in the same reply as the action that follows" in text
    assert "a step they say is done is done" in text and "instead of repeating that one" in text


def test_prompts_name_the_resting_pointer_so_nobody_treats_it_as_a_touch():
    """#74 M4-2: on device (0.5.8) the parked pointer (PARK, far left, halfway down) sat on a settings row; the checker
    called it a pressed switch and the actor spent 6 steps trying to make the marker go away."""
    from hidagent.agent import ACTOR_PROMPT, CHECK_PROMPT
    from hidagent.phone import PARK

    assert PARK == (0.015, 0.5)  # the wording below describes this spot
    for prompt in (ACTOR_PROMPT, CHECK_PROMPT):
        text = " ".join(prompt.split()).lower()
        assert "far left edge, halfway down the screen" in text and "resting after a gesture" in text
    assert "never tap, wait or swipe to make it go away" in ACTOR_PROMPT
    assert "never count it as something pressed, open or wrong" in CHECK_PROMPT


def test_spotlight_korean_mistyped_is_typed_again_at_the_next_rounds_ocr_read():
    """#74 M5-2, shared with the round: a Korean spotlight leaves what to look for; the next actor round's OCR read
    (actor mode) is checked — "tlrP" somewhere and 시계 nowhere -> clear, switch, type again, `retyped` on the
    spotlight's step, the screen settles and is read once more for the prompt. Otherwise the round's one read and
    nothing more; without OCR for the actor there is no check at all."""
    import asyncio

    from hidagent.agent import META, RETYPE_PROBE, Agent, _key
    from hidagent.debug import Trace
    from hidagent.ocr import OCR

    calls = []

    class Phone:
        async def go_home(self):
            calls.append("home")

        async def swipe(self, x1, y1, x2, y2, hold=True):
            calls.append("swipe")

        async def key(self, combo):
            calls.append(("key", combo))

        async def type(self, text):
            calls.append(("type", text))

    class Screen:
        live, frame, aspect = True, b"jpeg", 0.46

        async def settled(self, since=None, **kw):
            calls.append(("settled", kw.get("most")))
            return 0.3, True

    class Actor:
        model = "fake"
        prompts: list = []

        async def chat(self, system, text, image=None, max_tokens=600, temperature=0):
            self.prompts.append(text)
            return "THINK: t\nDO: tap 10 20"

    class FakeOCR:
        mode, last_s = "actor", 0.2
        reads: list = []

        async def read(self, jpeg):
            calls.append("ocr")
            return self.reads.pop(0) if self.reads else []

        lines = staticmethod(OCR.lines)

    def run(text, reads, mode="actor"):
        calls.clear()
        Actor.prompts.clear()
        FakeOCR.mode, FakeOCR.reads = mode, list(reads)
        agent = Agent(phone=Phone(), screen=Screen(), actor=Actor(), planner=Actor(), trace=Trace(None), ocr=FakeOCR())
        agent.task, agent._acted_at = "Open 시계", 1.0
        act = {"action": "spotlight", "text": text}
        asyncio.run(agent._do(act))
        agent.steps.append(dict(act, changed=True))  # as _step records it before the next round
        asyncio.run(agent._next_actions())
        return agent

    line = lambda text, y: {"text": text, "x": 0.5, "y": y, "w": 0.3, "h": 0.03, "conf": 0.9}  # noqa: E731
    typed = ["home", ("settled", 1.5), "swipe", ("settled", 1.5), ("key", "cmd+a"), ("key", "backspace"),
             ("type", "시계")]

    agent = run("시계", [[line("Siri 제안", 0.3), line("tlrP", 0.92)], [line("시계", 0.92)]])  # field at the bottom
    assert calls == [*typed, "ocr", ("key", "cmd+a"), ("key", "backspace"), ("key", "capslock"), ("type", "시계"),
                     ("settled", 1.5), "ocr"]
    assert agent.steps[-1]["retyped"] is True and "retyped" in META and agent._retype is None
    assert _key(agent.steps[-1]) == {"action": "spotlight", "text": "시계"}
    assert '"시계" @' in Actor.prompts[-1] and "tlrP" not in Actor.prompts[-1]  # the prompt carries the fresh read

    agent = run("시계", [[line("시계", 0.92)]])  # Korean came out right: the round's one read, nothing more
    assert calls[len(typed):] == ["ocr"] and "retyped" not in agent.steps[-1] and agent._retype is None
    assert "retyped" not in run("시계", [[line("시계", 0.3), line("tlrP", 0.92)]]).steps[-1]  # the Korean is on screen
    assert "retyped" not in run("시계", [[]]).steps[-1]  # nothing read: unsure, leave it to the actor
    assert "retyped" not in run("시계", [[line("abc", 0.92)]]).steps[-1]  # other letters: not this mistake
    agent = run("아", [[line("dk", 0.92)]])  # 2 keys: too short to look for
    assert RETYPE_PROBE == 3 and "retyped" not in agent.steps[-1] and agent._retype is None
    assert "retyped" not in run("Settings", [[line("Settings", 0.92)]]).steps[-1]  # no Korean typed
    agent = run("시계", [[line("tlrP", 0.92)]], mode="api")  # OCR not for the actor: no read, no check
    assert calls[len(typed):] == [] and "retyped" not in agent.steps[-1] and agent._retype is None
    assert run("앱들", [[line("doqemf", 0.92)], []]).steps[-1]["retyped"] is True  # 6 keys: typed again
    # M5-3, the other direction: English typed while the phone was in Korean shows the keys' Hangul
    agent = run("Safari", [[line("Siri 제안", 0.3), line("ㄴㅁㄹㅁ갸", 0.92)], [line("Safari", 0.92)]])
    assert agent.steps[-1]["retyped"] is True and agent._retype is None
    assert calls[-6:] == [("key", "cmd+a"), ("key", "backspace"), ("key", "capslock"), ("type", "Safari"),
                          ("settled", 1.5), "ocr"]
    assert "retyped" not in run("Safari", [[line("safari", 0.92)]]).steps[-1]  # the English is on screen (any case)
    assert "retyped" not in run("Go", [[line("해", 0.92)]]).steps[-1]  # one syllable: too short to look for
    assert "retyped" not in run("123", [[line("123", 0.92)]]).steps[-1]  # no letters: nothing to check


def test_a_guard_stop_hiccup_carries_the_menu_change(monkeypatch):
    """#74 M8: the drag the guard stopped is recorded as a hiccup; its guard_change rides on that record (device
    2026-10-22: apply stopped 4 drags and no number survived). Any other hiccup carries no guard_change."""
    import asyncio

    from hidagent.agent import Agent
    from hidagent.debug import Trace
    from hidagent.phone import GuardStop

    class Screen:
        live = True
        frame = b"f"

        async def settled(self, *a, **k):
            return None

    ag = Agent(phone=None, screen=Screen(), actor=None, planner=None, trace=Trace(None))
    ag._reset_run("move the app")
    ag.max_steps, ag.max_failures = 2, 9
    errors = [GuardStop("a menu opened under the press: released in place, nothing moved"), RuntimeError("bad reply")]

    async def replan(stuck=False):
        return None

    async def step():
        ag._menu_change = 20.0 if isinstance(errors[0], GuardStop) else ag._menu_change
        raise errors.pop(0)

    monkeypatch.setattr(ag, "_replan", replan)
    monkeypatch.setattr(ag, "_step", step)
    asyncio.run(ag._run())
    hiccups = [s for s in ag.steps if s["action"] == "hiccup"]
    assert [h.get("guard_change") for h in hiccups] == [20.0, None]
    assert hiccups[0]["reason"].startswith("a menu opened under the press")
    assert ag._menu_change is None and ag.steps[-1]["action"] == "fail"


def test_a_page_turn_swipe_is_a_page_slide_other_swipes_rest_before_the_release():
    """A long, flat swipe is a page turn: sent by Phone.flick (the press rests before and after the move, #74) at the
    actor's height from 0.92 to 0.08 of the width (or back); vertical or short swipes keep the plain swipe."""
    import asyncio

    from hidagent.agent import (
        PAGE_TURN_MARGIN,
        PAGE_TURN_MAX_DY,
        PAGE_TURN_MIN_DX,
        PAGE_TURN_SPAN,
        Agent,
        page_turn,
        page_turn_stroke,
    )
    from hidagent.debug import Trace

    assert (PAGE_TURN_MIN_DX, PAGE_TURN_MAX_DY) == (0.35, 0.15)
    assert (PAGE_TURN_SPAN, PAGE_TURN_MARGIN) == (0.84, 0.08)
    assert page_turn(0.9, 0.5, 0.1, 0.5) and page_turn(0.2, 0.4, 0.6, 0.5) and not page_turn(0.5, 0.8, 0.5, 0.3)
    assert not page_turn(0.3, 0.5, 0.6, 0.5) and not page_turn(0.1, 0.2, 0.9, 0.6)  # too short / too steep
    for stroke, sent in (((0.7, 0.5, 0.3, 0.5), (0.92, 0.5, 0.08, 0.5)),  # leftward: the next page
                         ((0.5, 0.5, 0.1, 0.52), (0.92, 0.51, 0.08, 0.51)),  # one height
                         ((0.98, 0.5, 0.02, 0.5), (0.92, 0.5, 0.08, 0.5)),  # kept off the edges
                         ((0.2, 0.5, 0.6, 0.5), (0.08, 0.5, 0.92, 0.5)),  # rightward: the previous page
                         ((0.6, 0.5, 0.95, 0.5), (0.08, 0.5, 0.92, 0.5))):
        assert page_turn_stroke(*stroke) == sent, stroke

    calls = []

    class Phone:
        async def swipe(self, x1, y1, x2, y2, hold=True, step=None):
            calls.append(("swipe", (x1, y1, x2, y2), hold, step))

        async def flick(self, x1, y1, x2, y2):
            calls.append(("flick", (x1, y1, x2, y2)))

    ag = Agent(phone=Phone(), screen=None, actor=None, planner=None, trace=Trace(None))
    asyncio.run(ag._do({"action": "swipe", "x1": 700, "y1": 500, "x2": 300, "y2": 500}))  # page turn
    asyncio.run(ag._do({"action": "swipe", "x1": 500, "y1": 800, "x2": 500, "y2": 300}))  # a list: rest, then lift
    assert calls == [("flick", (0.92, 0.5, 0.08, 0.5)), ("swipe", (0.5, 0.8, 0.5, 0.3), True, None)]


def test_the_actor_knows_the_home_screen_pages_and_where_a_page_turn_starts():
    """Device 2026-10-23 (run d1e1dd611c5b, #74): the board's stroke turned page 1 to the widget page, but a turn
    started on an icon picked it up (edit mode), and the run mistook the widget page for page 1. The actor is told
    the order of the pages, which way the finger turns them, to start on an empty row and to note the page."""
    from hidagent.agent import ACTOR_PROMPT

    for phrase in ("widget page (Today View", "App Library", "Past either end nothing turns", "page dots",
                   "from right to left shows the next page", "never\nstart it on an icon",
                   "note which page is on screen"):
        assert phrase in ACTOR_PROMPT, phrase
