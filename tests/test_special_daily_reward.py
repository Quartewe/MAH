"""Replay daily-event discovery, one battle and ordinary claiming in Maa."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile
import threading
import traceback
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np
from maa.context import Context
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import OCRResult
from maa.resource import Resource
from maa.tasker import Tasker

from agent_modules import load_agent_module


ROOT = Path(__file__).resolve().parents[1]
PREFIX = "Reward.SpecialDaily"
ACTIVE_DAY = datetime(2026, 11, 17, tzinfo=timezone.utc)


class Screen(CustomController):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def connect(self):
        return True

    def request_uuid(self):
        return "special-daily-replay"

    def screencap(self):
        return np.full((720, 1280, 3), 10 + self.state["page"] * 25, dtype=np.uint8)

    def click(self, x, y):
        self.state["actions"].append("UtilsClick")
        self.state["quest_target"] = [x, y]
        self.state["screen"] = "stamina" if self.state["no_stamina"] else "support"
        return True

    def touch_down(self, contact, x, y, pressure):
        return self.click(x, y)

    def touch_up(self, contact):
        return True


class Recognize(CustomRecognition):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def analyze(self, context, argv):
        state = self.state
        name = argv.node_name
        if name == PREFIX + ".Search":
            if state["screen"] == "quests" and state["page"] == state["quest_page"]:
                if any(re.search(p, state["title"]) for p in state["patterns"]):
                    return [700, 310, 360, 55]
            return None
        screens = {
            "Activity.Go": "home",
            PREFIX + ".NoStamina": "stamina",
            PREFIX + ".SupportTab": "support",
            PREFIX + ".SupportSelect": "support",
            "Global.AutoCombat.Start": "team",
            "Global.AutoCombat": "battle",
            "Global.AutoCombat.FirstClear": "first_clear",
            "Global.AutoCombat.BacktoEntry": "bonus",
            "Global.AutoCombat.Back1": "results",
            "Reward.Click": "home",
            "Reward.WeeklySelected": "missions",
            "Reward.Get": "missions",
            "Reward.Get1": "reward_dialog",
            "Reward.Back": "missions",
            "Reward.Gift": "home",
        }
        if screens.get(name) == state["screen"]:
            if name == "Activity.Go" and state["entry_missing"]:
                return None
            return [50, 200, 60, 30]
        return None


class Act(CustomAction):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def run(self, context, argv):
        state = self.state
        name = argv.node_name
        state["actions"].append(name)
        if name == "Global.Entry":
            if state["return_fails"] and state["battles"]:
                return False
            state["screen"] = "home"
        elif name == "Activity.Go":
            state["screen"] = "quests"
        elif name == PREFIX + ".ScrollTop":
            state["page"] = max(0, state["page"] - 1)
        elif name == PREFIX + ".ScrollDown":
            state["page"] = min(3, state["page"] + 1)
            if state["cancel_scan"]:
                context.tasker.post_stop()
        elif name == PREFIX + ".SupportSelect":
            state["screen"] = "team"
        elif name == "Global.AutoCombat.SelectSupport":
            state["support_attempts"].append(json.loads(argv.custom_action_param))
            state["support_fast"].append(state["shared"].select_support_fast)
            if state["screen"] != "support" or state["support_fails"]:
                return False
            state["screen"] = "team"
        elif name == "Global.AutoCombat.TeamSelect":
            team = json.loads(argv.custom_action_param)
            state["team_attempts"].append(team)
            if state["screen"] != "team" or state["team_fails"]:
                return False
            state["selected_team"] = team
        elif name == "Global.AutoCombat.Start":
            state["screen"] = "battle"
        elif name == "Global.AutoCombat":
            state["battles"] += 1
            state["combat_scripts"].append(json.loads(argv.custom_action_param))
            if state["battle_fails"]:
                return False
            state["screen"] = "first_clear" if state["first_clear"] else "results"
        elif name == "Global.AutoCombat.FirstClear":
            state["screen"] = "bonus"
        elif name in ("Global.AutoCombat.BacktoEntry", "Global.AutoCombat.Back1"):
            state["screen"] = "quests"
        elif name == "Reward.Click":
            # A reward action is the first consumer of the parent context after
            # the special battle. Its farming routes must still be intact.
            state["parent_combat"] = context.get_node_data("Global.AutoCombat")
            state["parent_return"] = context.get_node_data("Global.AutoCombat.BacktoEntry")
            state["parent_team"] = context.get_node_data("Global.AutoCombat.TeamSelect")
            state["parent_support"] = context.get_node_data("Global.AutoCombat.SelectSupport")
            state["screen"] = "missions"
        elif name == "Reward.Get":
            state["screen"] = "reward_dialog"
        elif name == "Reward.Get1":
            state["screen"] = "missions"
        elif name == "Reward.Back":
            state["screen"] = "home"
        elif name == "Reward.Gift":
            state["gift"] = True
        return True


class SpecialDailyRewardTests(unittest.TestCase):
    def input_override(self, option, values):
        replacements = {}
        for field in option["inputs"]:
            value = values.get(field["name"], field["default"])
            if value != "":
                self.assertIsNotNone(re.fullmatch(field["verify"], str(value)))
                if field["pipeline_type"] == "int":
                    value = int(value)
            replacements["{" + field["name"] + "}"] = value

        def resolve(value):
            if isinstance(value, dict):
                return {key: resolve(item) for key, item in value.items()}
            if isinstance(value, list):
                return [resolve(item) for item in value]
            return replacements.get(value, value) if isinstance(value, str) else value

        return resolve(option["pipeline_override"])

    def profile_overrides(self, interface, profiles):
        children = next(c for c in interface["option"]["check_special_daily"]["cases"]
                        if c["name"] == "Yes")["option"]
        overrides = []
        for kind in ("experience", "coin"):
            name = f"special_daily_{kind}_config"
            self.assertIn(name, children)
            option = interface["option"][name]
            profile = profiles.get(kind, {})
            overrides.append(self.input_override(option, profile))
            if "support" not in profile:
                continue  # Saved configurations from before the support options.
            name = f"special_daily_{kind}_select_support"
            self.assertIn(name, children)
            selector = interface["option"][name]
            support = profile["support"]
            if isinstance(support, str):
                choice = next(c for c in selector["cases"] if c["name"] == "从选择的json文件中自动获取")
                option = interface["option"][choice["option"][0]]
                overrides.append(self.input_override(option, {option["inputs"][0]["name"]: support}))
            else:
                choice = next(c for c in selector["cases"] if c["name"] == "自定义选择组合")
                basic, filters = [interface["option"][key] for key in choice["option"]]
                overrides.append(self.input_override(basic, support))
                filter_name = profile.get("support_filter", "数值筛选")
                choice = next(c for c in filters["cases"] if c["name"] == filter_name)
                option = interface["option"][choice["option"][0]]
                overrides.append(self.input_override(option, support))
            name = f"special_daily_{kind}_select_support_fast"
            self.assertIn(name, children)
            option = interface["option"][name]
            case = ("Yes" if profile["support_fast"] else "No") if "support_fast" in profile else option["default_case"]
            overrides.append(next(c for c in option["cases"] if c["name"] == case)["pipeline_override"])
        return overrides

    def replay(self, title="10周年記念黄金洞窟", now=ACTIVE_DAY,
               quest_page=0, initial_page=0, enabled=True, use_potion=False,
               profiles=None, **options):
        state = dict(screen="home", page=initial_page, quest_page=quest_page,
                     title=title, actions=[], battles=0, gift=False, first_clear=False,
                     no_stamina=False, entry_missing=False, battle_fails=False,
                     cancel_scan=False, return_fails=False, available_potions=(),
                     potion_attempts=[], used_potions=[], potion_ack_fails=False,
                     team_attempts=[], selected_team=None, combat_scripts=[], team_fails=False,
                     support_attempts=[], support_fast=[], support_fails=False,
                     prior_potions=dict(All=0, Half=0, Mini=0, Ranpoil=0))
        state.update(options)
        pipeline = {}
        for filename in ("reward.json", "reward_special_daily.json", "global.json", "startup.json",
                         "Utils.json", "combat/activity.json", "combat/global_combat.json"):
            path = ROOT / "assets/resource/base/pipeline" / filename
            pipeline.update(json.loads(path.read_text(encoding="utf-8")))
        state["patterns"] = pipeline[PREFIX + ".Search"]["recognition"]["param"]["expected"]
        # Device/OCR/battle boundaries are simulated; the production discovery
        # action, cloning, next/on_error and settlement routes run unchanged.
        for name, node in pipeline.items():
            if "recognition" in node:
                node["recognition"] = {"type": "Custom", "param": {"custom_recognition": "Screen"}}
            if "action" in node and name not in (PREFIX + ".Entry", PREFIX + ".Drink", "UtilsClick"):
                node["action"] = {"type": "Custom", "param": {"custom_action": "Act"}}
            node.update(pre_delay=0, post_delay=0, pre_wait_freezes=0,
                        post_wait_freezes=0, timeout=30, rate_limit=1)
        pipeline["Global.Entry"] = {"action": {"type": "Custom", "param": {"custom_action": "Act"}}}
        pipeline["Reward.Gift"]["next"] = []
        pipeline["Global.AutoCombat"]["action"]["param"]["custom_action_param"] = "existing-farming-script"
        pipeline["Global.AutoCombat.BacktoEntry"]["next"] = ["Activity.Select"]
        pipeline["Global.AutoCombat.TeamSelect"]["action"]["param"]["custom_action_param"] = 12
        pipeline["Global.AutoCombat.SelectSupport"]["action"]["param"]["custom_action_param"] = "farming-support.json"
        interface = json.loads((ROOT / "assets/interface.json").read_text(encoding="utf-8"))
        if not enabled:
            choice = next(c for c in interface["option"]["check_special_daily"]["cases"] if c["name"] == "No")
            pipeline["Reward.Entry"].update(choice["pipeline_override"]["Reward.Entry"])
        if use_potion:
            children = next(c for c in interface["option"]["check_special_daily"]["cases"] if c["name"] == "Yes")["option"]
            self.assertIn("special_daily_use_AP_potion", children)
            choice = next(c for c in interface["option"]["special_daily_use_AP_potion"]["cases"]
                          if c["name"] == "Yes")
            for node, override in choice["pipeline_override"].items():
                pipeline[node].update(override)
        shared = NS(combat_set=True, auto_combat_mode=True, leader_pos=[10, 20],
                    IGNORE_LIST=[], drink_times=state["prior_potions"].copy(), select_support_fast=True)
        state["shared"] = shared
        module = load_agent_module("agent/custom/action/special_daily_reward.py", info_share=shared)
        module.logger.exception.side_effect = lambda *args: state.update(error=traceback.format_exc())
        drink_module = load_agent_module(
            "agent/custom/action/combat_drink.py", info_share=shared,
            proj_path=NS(AUTO_COMBAT_DIR="unused"), act_mgr=Mock(detect_lang=Mock(return_value="cn")),
        )
        drink_action = drink_module.CombatDrink()

        def use_item(context, item, limits, markers):
            state["potion_attempts"].append(item)
            if item not in state["available_potions"] or limits.get(item, 0) <= drink_action.drink_times[item]:
                return False
            drink_action._record_use(item)
            state["used_potions"].append(item)
            if state["potion_ack_fails"]:
                return False
            state["screen"] = "support"
            return True

        # Only the item-confirmation boundary is simulated. The real drink
        # action chooses the priority, allowance and single-consumption stop.
        drink_action.drink = Mock(side_effect=use_item)
        run_recognition = Context.run_recognition

        def recognize_text(context, entry, *args, **kwargs):
            result = run_recognition(context, entry, *args, **kwargs)
            if entry == PREFIX + ".Search" and result is not None and result.hit:
                # Match the production OCR payload while keeping CI independent
                # of OCR models. Discovery and title selection run unchanged.
                result.best_result = OCRResult(box=result.box, score=1.0, text=state["title"])
            return result

        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory)
            (bundle / "pipeline").mkdir()
            (bundle / "pipeline/replay.json").write_text(json.dumps(pipeline), encoding="utf-8")
            resource = Resource()
            resource.register_custom_recognition("Screen", Recognize(state))
            resource.register_custom_action("Act", Act(state))
            resource.register_custom_action("SpecialDailyReward", module.SpecialDailyReward())
            resource.register_custom_action("CombatDrink", drink_action)
            self.assertTrue(resource.post_bundle(bundle).wait().status.succeeded)
            if profiles is not None:
                for override in self.profile_overrides(interface, profiles):
                    self.assertTrue(resource.override_pipeline(override))
            controller = Screen(state)
            self.assertTrue(controller.post_connection().wait().status.succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            expired = threading.Event()

            def stop():
                expired.set()
                tasker.post_stop()

            timer = threading.Timer(10, stop)
            timer.start()
            try:
                with patch.object(module, "datetime") as clock, \
                     patch.object(Context, "run_recognition", recognize_text):
                    clock.now.return_value = now
                    clock.fromisoformat.side_effect = datetime.fromisoformat
                    success = tasker.post_task("Reward.Entry").wait().status.succeeded
            finally:
                timer.cancel()
            self.assertFalse(expired.is_set(), state["actions"])
        state["logs"] = "\n".join(str(call) for call in module.logger.method_calls)
        return state, success

    def test_each_daily_quest_runs_once_then_claims_missions_and_gifts(self):
        for title in ("10周年記念黄金洞窟", "10周年記念特別授業"):
            with self.subTest(title=title):
                state, success = self.replay(title)
                self.assertTrue(success, state)
                self.assertEqual(state["battles"], 1)
                self.assertTrue(state["gift"])
                self.assertTrue(700 <= state["quest_target"][0] < 1060)
                self.assertTrue(310 <= state["quest_target"][1] < 365)
                self.assertLess(state["actions"].index("Global.AutoCombat"), state["actions"].index("Reward.Click"))
                self.assertNotIn("Global.AutoCombat.Replay", state["actions"])
                self.assertIn("已完成并结算", state["logs"])

    def test_scrolls_in_both_directions_to_find_the_daily_entry(self):
        for initial_page, quest_page in ((0, 3), (3, 0)):
            with self.subTest(initial_page=initial_page):
                state, success = self.replay(initial_page=initial_page, quest_page=quest_page)
                self.assertTrue(success, state)
                self.assertEqual(state["battles"], 1)
                self.assertTrue(state["gift"])

    def test_absent_daily_and_other_anniversary_quests_only_claim_rewards(self):
        for title in ("", "黄金洞窟", "10周年の挙式場", "等级经验值的登龙门"):
            with self.subTest(title=title):
                state, success = self.replay(title)
                self.assertTrue(success, state)
                self.assertEqual(state["battles"], 0)
                self.assertTrue(state["gift"])
                self.assertIn("未发现", state["logs"])
                self.assertNotIn("已完成并结算", state["logs"])

    def test_first_clear_settles_without_selecting_another_quest(self):
        state, success = self.replay(first_clear=True)
        self.assertTrue(success, state)
        self.assertEqual(state["battles"], 1)
        self.assertTrue(state["gift"])
        self.assertIn("Global.AutoCombat.FirstClear", state["actions"])
        self.assertIn("Global.AutoCombat.BacktoEntry", state["actions"])
        self.assertNotIn("Activity.Select", state["actions"])

    def test_insufficient_stamina_and_unavailable_event_continue_claiming(self):
        for option in ("no_stamina", "entry_missing"):
            with self.subTest(option=option):
                state, success = self.replay(**{option: True})
                self.assertTrue(success, state)
                self.assertEqual(state["battles"], 0)
                self.assertTrue(state["gift"])
                self.assertNotIn("已完成并结算", state["logs"])
                self.assertNotIn("Global.AutoCombat.PreDrink", state["actions"])

    def test_event_window_uses_japan_time_and_excludes_the_end(self):
        cases = (
            ("2026-11-13T14:59:59+00:00", 0),
            ("2026-11-13T15:00:00+00:00", 1),
            ("2026-12-03T14:59:59+00:00", 1),
            ("2026-12-03T15:00:00+00:00", 0),
        )
        for timestamp, count in cases:
            with self.subTest(timestamp=timestamp):
                state, success = self.replay(now=datetime.fromisoformat(timestamp))
                self.assertTrue(success, state)
                self.assertEqual(state["battles"], count)
                self.assertTrue(state["gift"])
                if not count:
                    self.assertNotIn("Activity.Go", state["actions"])

    def test_disabled_check_claims_rewards_directly(self):
        state, success = self.replay(enabled=False, use_potion=True, no_stamina=True,
                                     available_potions=("Mini",))
        self.assertTrue(success, state)
        self.assertTrue(state["gift"])
        self.assertNotIn("Activity.Go", state["actions"])
        self.assertEqual(state["used_potions"], [])

    def test_potion_option_uses_small_then_medium_then_large(self):
        for available, attempts in (
            (("Mini", "Half", "All"), ["Mini"]),
            (("Half", "All"), ["Mini", "Half"]),
            (("All",), ["Mini", "Half", "All"]),
        ):
            with self.subTest(available=available):
                state, success = self.replay(no_stamina=True, use_potion=True, available_potions=available)
                self.assertTrue(success, state)
                self.assertEqual(state["potion_attempts"], attempts)
                self.assertEqual(state["used_potions"], [attempts[-1]])
                self.assertEqual(state["battles"], 1)
                self.assertTrue(state["gift"])
                self.assertIn("已完成并结算", state["logs"])
                self.assertNotIn("本次未补足体力", state["logs"])

    def test_potion_option_does_not_consume_when_stamina_is_sufficient_or_disabled(self):
        for no_stamina, use_potion in ((False, True), (True, False)):
            with self.subTest(no_stamina=no_stamina):
                state, success = self.replay(no_stamina=no_stamina, use_potion=use_potion,
                                             available_potions=("Mini", "Half", "All"))
                self.assertTrue(success, state)
                self.assertEqual(state["used_potions"], [])
                self.assertEqual(state["battles"], 0 if no_stamina else 1)
                self.assertTrue(state["gift"])

    def test_no_available_potion_continues_claiming(self):
        state, success = self.replay(no_stamina=True, use_potion=True)
        self.assertTrue(success, state)
        self.assertEqual(state["potion_attempts"], ["Mini", "Half", "All"])
        self.assertEqual(state["used_potions"], [])
        self.assertEqual(state["battles"], 0)
        self.assertTrue(state["gift"])

    def test_previous_farming_consumption_does_not_exhaust_anniversary_allowance(self):
        state, success = self.replay(no_stamina=True, use_potion=True, available_potions=("Mini",),
                                     prior_potions=dict(All=2, Half=3, Mini=4, Ranpoil=0))
        self.assertTrue(success, state)
        self.assertEqual(state["used_potions"], ["Mini"])
        self.assertEqual(state["battles"], 1)
        self.assertTrue(state["gift"])

    def test_unconfirmed_potion_consumption_does_not_try_larger_potions(self):
        state, success = self.replay(no_stamina=True, use_potion=True, potion_ack_fails=True,
                                     available_potions=("Mini", "Half", "All"))
        self.assertTrue(success, state)
        self.assertEqual(state["potion_attempts"], ["Mini"])
        self.assertEqual(state["used_potions"], ["Mini"])
        self.assertEqual(state["battles"], 0)
        self.assertTrue(state["gift"])

    def test_farming_script_and_return_route_survive_scoped_battle(self):
        state, success = self.replay(profiles={"coin": {"team": "2", "combat": "coin.json",
                                                      "support": "coin-support.json"}})
        self.assertTrue(success, state)
        combat = state["parent_combat"]
        self.assertEqual(combat["action"]["param"]["custom_action_param"], "existing-farming-script")
        self.assertEqual([node["name"] for node in combat["next"]], ["Global.AutoCombat.Count"])
        self.assertEqual([node["name"] for node in state["parent_return"]["next"]], ["Activity.Select"])
        self.assertEqual(state["parent_team"]["action"]["param"]["custom_action_param"], 12)
        self.assertEqual([node["name"] for node in state["parent_team"]["next"]],
                         ["Global.AutoCombat.Formation"])
        support = state["parent_support"]
        self.assertEqual(support["action"]["param"]["custom_action_param"], "farming-support.json")
        self.assertEqual([node["name"] for node in support["next"]], ["Global.AutoCombat.TeamSelect"])
        self.assertEqual([node["name"] for node in support["on_error"]], ["Global.GoBackToHomePage"])
        self.assertEqual(state["support_fast"], [False])
        self.assertTrue(state["shared"].select_support_fast)

    def test_each_title_uses_its_own_team_and_combat_json(self):
        profiles = {"experience": {"team": "7", "combat": "exp.json",
                                   "support": "exp-support.json", "support_fast": True},
                    "coin": {"team": "2", "combat": "coin.json", "support": "coin-support.json"}}
        for title, team, combat in (("10周年記念黄金洞窟", 2, "coin.json"),
                                    ("10周年記念特別授業", 7, "exp.json")):
            with self.subTest(title=title):
                state, success = self.replay(title, profiles=profiles)
                self.assertTrue(success, state)
                self.assertEqual(state["team_attempts"], [team])
                self.assertEqual(state["selected_team"], team)
                self.assertEqual(state["combat_scripts"], [combat])
                self.assertEqual(state["support_attempts"], [combat.replace(".json", "-support.json")])
                self.assertEqual(state["support_fast"], [team == 7])
                self.assertTrue(state["gift"])
                self.assertNotIn(PREFIX + ".SupportSelect", state["actions"])
                self.assertLess(state["actions"].index("Global.AutoCombat.SelectSupport"),
                                state["actions"].index("Global.AutoCombat.TeamSelect"))
                self.assertLess(state["actions"].index("Global.AutoCombat.TeamSelect"),
                                state["actions"].index("Global.AutoCombat.Start"))
                self.assertNotIn("Global.AutoCombat.Formation", state["actions"])
                self.assertIn(combat, state["logs"])

    def test_translated_titles_and_ocr_spaces_select_the_matching_profile(self):
        profiles = {"experience": {"combat": "exp.json"}, "coin": {"combat": "coin.json"}}
        for title, combat in (("10 周年 纪念 黄金 洞窟", "coin.json"),
                              ("10週年紀念黃金洞窟", "coin.json"),
                              ("10th Anniversary Golden Cavern", "coin.json"),
                              ("10周年纪念特别授业", "exp.json"),
                              ("10週年紀念特別課程", "exp.json"),
                              ("10th Anniversary Special Lesson", "exp.json")):
            with self.subTest(title=title):
                state, success = self.replay(title, profiles=profiles)
                self.assertTrue(success, state)
                self.assertEqual(state["combat_scripts"], [combat])
                self.assertEqual(state["team_attempts"], [])

    def test_blank_fields_keep_current_team_and_native_auto(self):
        for profiles in (None, {}, {"experience": {"team": "7", "combat": "exp.json"}}):
            with self.subTest(profiles=profiles):
                state, success = self.replay(profiles=profiles)
                self.assertTrue(success, state)
                self.assertEqual(state["team_attempts"], [])
                self.assertEqual(state["combat_scripts"], [""])
                self.assertEqual(state["support_attempts"], [])
                self.assertIn(PREFIX + ".SupportSelect", state["actions"])
                self.assertTrue(state["gift"])

    def test_custom_support_merges_basic_info_with_numeric_or_seed_filters(self):
        numeric = dict(name="kyouma", id=2, AR="ar-test", Level=80, Skill=100, ATK=9000, HP=12000)
        numeric["S.A.Lv"] = 100
        seeds = dict(name="fuxi", id=3, AR="", SLevel=10, SSkill=5, SATK=1000, SHP=1000)
        seeds["S.A.Lv"] = 80
        profiles = {"experience": {"support": numeric, "support_fast": True},
                    "coin": {"support": seeds, "support_filter": "种子筛选"}}
        for title, expected in (("10周年記念特別授業", numeric), ("10周年記念黄金洞窟", seeds)):
            with self.subTest(title=title):
                state, success = self.replay(title, profiles=profiles)
                self.assertTrue(success, state)
                self.assertEqual(state["support_attempts"], [expected])
                self.assertEqual(state["team_attempts"], [])
                self.assertEqual(state["combat_scripts"], [""])
                self.assertNotIn(PREFIX + ".SupportSelect", state["actions"])
                self.assertTrue(state["gift"])

    def test_support_json_can_be_used_without_team_or_combat_settings(self):
        state, success = self.replay(profiles={"coin": {"support": "support.json"}})
        self.assertTrue(success, state)
        self.assertEqual(state["support_attempts"], ["support.json"])
        self.assertEqual(state["team_attempts"], [])
        self.assertEqual(state["combat_scripts"], [""])
        self.assertTrue(state["gift"])

    def test_failed_support_selection_skips_battle_and_restores_fast_setting(self):
        state, success = self.replay(support_fails=True,
                                     profiles={"coin": {"support": "coin-support.json", "team": "2"}})
        self.assertTrue(success, state)
        self.assertEqual(state["support_attempts"], ["coin-support.json"])
        self.assertEqual(state["support_fast"], [False])
        self.assertTrue(state["shared"].select_support_fast)
        self.assertEqual(state["team_attempts"], [])
        self.assertEqual(state["battles"], 0)
        self.assertNotIn(PREFIX + ".SupportSelect", state["actions"])
        self.assertNotIn("Global.AutoCombat.Start", state["actions"])
        self.assertTrue(state["gift"])

    def test_team_can_be_selected_without_a_combat_json(self):
        state, success = self.replay(profiles={"coin": {"team": "15"}})
        self.assertTrue(success, state)
        self.assertEqual(state["selected_team"], 15)
        self.assertEqual(state["combat_scripts"], [""])
        self.assertTrue(state["gift"])

    def test_profile_is_applied_after_stamina_recovery(self):
        state, success = self.replay("10周年記念特別授業", no_stamina=True, use_potion=True,
                                     available_potions=("Mini",),
                                     profiles={"experience": {"team": "7", "combat": "exp.json",
                                                              "support": "exp-support.json"}})
        self.assertTrue(success, state)
        self.assertEqual(state["used_potions"], ["Mini"])
        self.assertEqual(state["selected_team"], 7)
        self.assertEqual(state["combat_scripts"], ["exp.json"])
        self.assertEqual(state["support_attempts"], ["exp-support.json"])
        self.assertTrue(state["gift"])

    def test_failed_team_selection_does_not_start_with_another_team(self):
        state, success = self.replay(team_fails=True,
                                     profiles={"coin": {"team": "2", "combat": "coin.json"}})
        self.assertTrue(success, state)
        self.assertEqual(state["team_attempts"], [2])
        self.assertEqual(state["battles"], 0)
        self.assertNotIn("Global.AutoCombat.Start", state["actions"])
        self.assertTrue(state["gift"])

    def test_failed_battle_is_not_reported_as_completed(self):
        state, success = self.replay(battle_fails=True)
        self.assertFalse(success, state)
        self.assertEqual(state["battles"], 1)
        self.assertFalse(state["gift"])
        self.assertNotIn("已完成并结算", state["logs"])
        self.assertNotIn("Global.AutoCombat.Replay", state["actions"])

    def test_cancel_during_search_does_not_start_combat_or_claim(self):
        state, success = self.replay(title="", cancel_scan=True)
        self.assertFalse(success, state)
        self.assertEqual(state["battles"], 0)
        self.assertFalse(state["gift"])

    def test_unfinished_return_is_not_reported_as_completed(self):
        state, success = self.replay(return_fails=True)
        self.assertFalse(success, state)
        self.assertEqual(state["battles"], 1)
        self.assertFalse(state["gift"])
        self.assertNotIn("已完成并结算", state["logs"])


if __name__ == "__main__":
    unittest.main()
