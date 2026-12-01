from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context
import time
import re
import json
from utils import logger, timeout_mgr


@AgentServer.custom_action("CloseTeamSelect")
class CloseTeamSelect(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            clicks = 0
            for _ in range(20):
                if context.tasker.stopping or timeout_mgr.check_timeout(argv.node_name):
                    return False
                capture = context.tasker.controller.post_screencap().wait()
                if not capture.status.succeeded:
                    return False
                image = context.tasker.controller.cached_image
                close = context.run_recognition("Global.TeamSelectClose", image)
                if close is None:
                    return False
                if close.hit:
                    if clicks >= 3:
                        break
                    box = list(close.box)
                    result = context.run_action(
                        "UtilsClick", box,
                        pipeline_override={"UtilsClick": {
                            "action": {"param": {"target": box}}
                        }},
                    )
                    if result is None or not result.success:
                        return False
                    clicks += 1
                else:
                    # 关闭动画期间也可能暂时看不到叉号，等底层返回按钮出现。
                    back = context.run_recognition("Global.GoBackToHomePage", image)
                    if back is not None and back.best_result:
                        return True
                time.sleep(0.5)
            logger.warning("选队弹窗未关闭，停止当前流程")
            return False
        finally:
            timeout_mgr.stop_monitoring(argv.node_name)


@AgentServer.custom_action("TeamSelect")
class TeamSelect(CustomAction):
    def __init__(self):
        super().__init__()

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> bool:
        if timeout_mgr.check_timeout(argv.node_name):
            return False
        param = json.loads(argv.custom_action_param)
        logger.info(f"TeamSelect 收到参数: {param}")
        if not param or param <= 0 or param > 15:
            logger.info(f"TeamSelect 缺少参数, 直接使用当前配队")
            timeout_mgr.stop_monitoring(argv.node_name)
            return True
        param = int(param)
        click_box = [0, 0, 100, 45]
        found = False
        max_attempts = 10  # 最多尝试 10 次，防止死循环
        attempt = 0
        
        opened = context.run_task(
            "UtilsOCR",
            pipeline_override={
                "UtilsOCR": {
                    "recognition": {
                        "type": "OCR",
                        "param": {
                            "expected": [
                                "^选择$",
                                "^队伍$"
                            ],
                            # 队伍选择按钮左侧紧邻解散队伍，分别限定识别区域。
                            "roi": [
                                302,
                                0,
                                114,
                                75
                            ]
                        }
                    },
                    "action": {
                        "type": "Click",
                    }
                }
            }
        )
        if opened is None or not opened.status.succeeded:
            timeout_mgr.stop_monitoring(argv.node_name)
            return False

        while attempt < max_attempts:
            attempt += 1
            # 每次循环都重新截屏，获取最新图像
            context.tasker.controller.post_screencap().wait()
            current_image = context.tasker.controller.cached_image
            
            team_list = context.run_recognition(
                "UtilsOCR",
                current_image,
                pipeline_override={
                    "UtilsOCR": {
                        "recognition": {
                            "param": {
                                "roi":[55,195,100,470],
                                "expect": "\\d+"
                            }
                        }
                    }
                }
            )

            for team in team_list.filtered_results:
                logger.info(f"尝试 {attempt}: 找到团队...")
                logger.info(f"团队文本: {team.text}")
                match_num = re.search(r'\d+', team.text)
                logger.info(f"提取的数字: {match_num.group() if match_num else '无'}")
                if match_num and int(match_num.group()) == param:
                    found = True
                    click_box[0] = team.box[0] + 1000
                    click_box[1] = team.box[1] + 15
                    break

            if found and click_box[0] != 0 and click_box[1] != 0:
                logger.info(f"找到目标团队！点击位置: {click_box}")
                selected = context.run_action(
                    "UtilsClick",
                    click_box,
                    pipeline_override={
                        "UtilsClick": {
                            "action": {             
                                "param": {
                                    "target": click_box
                                }
                            }
                        }
                    }
                )
                if selected is None or not selected.success:
                    timeout_mgr.stop_monitoring(argv.node_name)
                    return False
                logger.info(f"已点击目标团队，正在关闭")
                return CloseTeamSelect().run(context, argv)
            
            logger.info(f"第 {attempt} 次滑动寻找下一支队伍...")
            context.run_action(
                "UtilsSwipe",
                box=[55, 195, 100, 470],
            )
        
        logger.info(f"达到最大尝试次数 ({max_attempts})，未找到目标团队")
        timeout_mgr.stop_monitoring(argv.node_name)
        return False
