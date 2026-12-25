"""r13：任务出错自动重试策略（单任务流水线与批量任务共用）。

与「崩溃重启」（看门狗只处理进程异常退出）不同：任务内部抛出的普通异常（网络抖动、接口
限流/超时、临时文件占用等）不会杀死进程，但此前会直接把任务标成失败。r13 起改为：

  * 第一次失败后自动重试，最多 ``MAX_TASK_RETRIES``（3）次；总尝试次数 = 1 + 3 = 4。
  * 每次重试前等待 ``TASK_RETRY_DELAY_SECONDS``（1 秒，给瞬时故障恢复/释放句柄留时间）。
  * 重试期间任务仍是进行中状态：任务日志保持 running；界面显示重试进度。
  * 重试成功按正常完成处理；3 次重试都失败才最终标为失败并展示最后一次错误。
  * 用户主动取消/正常退出不会触发重试。
  * 恢复（从上次中断的阶段继续）的任务同样享有 3 次重试预算，并且重试时从失败的那个
    阶段继续（不再从第一阶段重跑）。
"""

from __future__ import annotations

MAX_TASK_RETRIES = 3
TASK_RETRY_DELAY_SECONDS = 1.0


def retry_message(attempt: int, error: str = "", max_retries: int = MAX_TASK_RETRIES) -> str:
    """人类可读的重试提示（attempt 是第几次重试，从 1 开始）。"""
    text = f"出错，{TASK_RETRY_DELAY_SECONDS:g} 秒后自动重试（第 {attempt}/{max_retries} 次）"
    if error:
        text += f"：{error}"
    return text
