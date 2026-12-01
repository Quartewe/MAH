"""Replay selection while the dialog is opening and confirm its dismissal."""

import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from maa.define import AndRecognitionResult, Rect
from agent_modules import load_agent_module


def recognized(box=None, text=""):
    result = NS(box=box, text=text) if box else None
    return NS(hit=box is not None, box=Rect(*box) if box else None, best_result=result,
              filtered_results=[result] if result else [])


class TeamScreen:
    def __init__(self, ignored_closes=0, missing_close=False, click_fails=False):
        self.screen = "preparation"
        self.ignored_closes = ignored_closes
        self.missing_close = missing_close
        self.click_fails = click_fails
        self.selected = None
        self.close_clicks = 0
        self.checked_frames = []
        self.controller = NS(post_screencap=self.capture, cached_image=None)
        self.tasker = NS(controller=self.controller, stopping=False)

    def capture(self):
        self.controller.cached_image = self.screen
        # Team labels become readable before the dialog's close button settles.
        if self.screen in ("opening", "selecting"):
            self.screen = "dialog"
        elif self.screen == "closing":
            self.screen = "preparation"
        return NS(wait=lambda: NS(status=NS(succeeded=True)))

    def run_task(self, entry, pipeline_override=None):
        self.screen = "opening"
        return NS(status=NS(succeeded=True))

    def run_recognition(self, entry, image, pipeline_override=None):
        if entry == "UtilsOCR":
            return recognized([64, 327, 54, 19], "Team 2")
        self.checked_frames.append(image)
        if entry == "Global.GoBackToHomePage":
            return recognized([30, 15, 70, 40]) if image == "preparation" else recognized()
        result = (recognized([1193, 31, 55, 55])
                  if image == "dialog" and not self.missing_close else recognized())
        if entry == "Global.TeamSelectClose":
            # Composite recognition reports its click box on RecognitionDetail.
            result.best_result = AndRecognitionResult(sub_results=[])
        return result

    def run_action(self, entry, box=None, pipeline_override=None):
        json.dumps(pipeline_override)
        target = pipeline_override[entry]["action"]["param"]["target"]
        if target[1] > 200:
            self.selected = 2
            self.screen = "selecting"
        else:
            self.close_clicks += 1
            if self.close_clicks > self.ignored_closes and not self.click_fails:
                self.screen = "closing"
        return NS(success=not self.click_fails)


class TeamSelectTests(unittest.TestCase):
    def setUp(self):
        self.module = load_agent_module("agent/custom/action/team_select.py")
        self.argv = NS(node_name="Global.AutoCombat.TeamSelect", custom_action_param="2")

    def select(self, screen):
        with patch.object(self.module.time, "sleep"):
            return self.module.TeamSelect().run(screen, self.argv)

    def test_refreshes_opening_frame_and_waits_for_return_to_preparation(self):
        screen = TeamScreen()
        self.assertTrue(self.select(screen))
        self.assertEqual(screen.selected, 2)
        self.assertEqual(screen.close_clicks, 1)
        self.assertEqual(screen.screen, "preparation")
        self.assertIn("preparation", screen.checked_frames)

    def test_ignored_close_is_retried(self):
        screen = TeamScreen(ignored_closes=1)
        self.assertTrue(self.select(screen))
        self.assertEqual(screen.close_clicks, 2)
        self.assertEqual(screen.screen, "preparation")

    def test_missing_close_button_cannot_report_selection_success(self):
        screen = TeamScreen(missing_close=True)
        self.assertFalse(self.select(screen))
        self.assertEqual(screen.close_clicks, 0)

    def test_unresponsive_close_is_bounded_failure(self):
        screen = TeamScreen(ignored_closes=100)
        self.assertFalse(self.select(screen))
        self.assertGreater(screen.close_clicks, 0)
        self.assertLessEqual(screen.close_clicks, 3)

    def test_failed_team_click_cannot_report_success(self):
        self.assertFalse(self.select(TeamScreen(click_fails=True)))

    def test_failed_open_does_not_select_a_team(self):
        screen = TeamScreen()
        screen.run_task = Mock(return_value=NS(status=NS(succeeded=False)))
        self.assertFalse(self.select(screen))
        self.assertIsNone(screen.selected)

    def test_recovery_uses_the_same_close_confirmation(self):
        screen = TeamScreen(ignored_closes=1)
        screen.screen = "dialog"
        with patch.object(self.module.time, "sleep"):
            self.assertTrue(self.module.CloseTeamSelect().run(screen, self.argv))
        self.assertEqual(screen.screen, "preparation")
        self.assertEqual(screen.close_clicks, 2)

    def test_cancel_during_close_stops_before_another_click(self):
        screen = TeamScreen()
        screen.screen = "dialog"
        with patch.object(self.module.time, "sleep",
                          side_effect=lambda _: setattr(screen.tasker, "stopping", True)):
            self.assertFalse(self.module.CloseTeamSelect().run(screen, self.argv))
        self.assertEqual(screen.close_clicks, 1)
        self.module.timeout_mgr.stop_monitoring.assert_called_once_with(self.argv.node_name)


if __name__ == "__main__":
    unittest.main()
