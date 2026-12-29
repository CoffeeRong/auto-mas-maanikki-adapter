"""L3/L4 任务重试矩阵、History/Notify/LogRecord、API 路由与插件元数据测试。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from _fakes import (
    FIXED_END,
    FIXED_START,
    FakeClock,
    FakeProcessManager,
    install_auto_mas_core_stub,
)

install_auto_mas_core_stub()

from auto_mas_core import History, TaskMode, TaskScriptItem, TaskUserItem
from auto_mas_core.host.models_task import TaskItem

from maanikki_adapter import PLUGIN
from maanikki_adapter.api import fetch_instance_options
from maanikki_adapter.config import MaaNikkiConfig, MaaNikkiUserConfig
from maanikki_adapter.contract import (
    HIGHLIGHT_GIANT_METEOR,
    FailedTask,
    PartialFailurePolicy,
    RunOutcome,
    RunReport,
    RuntimeLogEntry,
)
from maanikki_adapter.session import SessionResult
from maanikki_adapter.tasks import (
    MaaNikkiAutoProxyWorker,
    MaaNikkiExpander,
    MaaNikkiScriptConfigWorker,
    MaaNikkiScriptViewWorker,
)


def _make_report(
    *,
    outcome: RunOutcome,
    exit_code: int,
    message: str = "说明",
    highlights: tuple[str, ...] = (),
    failed_tasks: tuple[FailedTask, ...] = (),
) -> RunReport:
    return RunReport(
        schema_version=1,
        outcome=outcome,
        exit_code=exit_code,
        instance_name="全套日常",
        started_at=FIXED_START,
        finished_at=FIXED_END,
        message=message,
        summary_lines=("朝夕心愿 500/500",),
        highlights=highlights,
        failed_tasks=failed_tasks,
        diagnostics_dir=None,
    )


class _ScriptedSession:
    def __init__(self, result: SessionResult, on_logs) -> None:
        self._result = result
        self._on_logs = on_logs
        self.closed = False
        self.stopped = False

    async def run(self) -> SessionResult:
        await self._on_logs(
            (RuntimeLogEntry(entry_id="e1", timestamp="04:01", level="info", message="步骤完成"),)
        )
        return self._result

    async def stop(self, *, reason: str = "") -> bool:
        self.stopped = True
        return True

    async def close(self) -> None:
        self.closed = True


class _FakeNotifier:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.user_calls: list[dict[str, object]] = []

    def user_target(self, user_config: object) -> dict[str, object]:
        return {"scope": "user", "user_config": user_config}

    async def dispatch_task_notification(
        self,
        payload: object,
        targets: list[object],
        *,
        task_info: object | None = None,
    ) -> None:
        self.user_calls.append(
            {"payload": payload, "targets": targets, "task_info": task_info}
        )

    async def push_proxy_result(self, *, title: str, report: object, task_info: object | None = None) -> None:
        self.calls.append({"title": title, "report": report, "task_info": task_info})


class _FakeHistory:
    def __init__(self) -> None:
        self.records: list[object] = []

    async def record(self, record: object) -> object:
        self.records.append(record)
        return record


class _FakeRequest:
    def __init__(self, params: dict[str, str]) -> None:
        self._params = params

    @property
    def query_params(self) -> dict[str, str]:
        return self._params


class TestTasksAndPlugin(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.install_dir = self.root / "maanikki"
        self.install_dir.mkdir(parents=True)
        (self.install_dir / "MaaNikki.exe").write_bytes(b"stub")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def _build_fixture(
        self,
        *,
        mode: TaskMode = TaskMode.AUTO_PROXY,
        partial_policy: PartialFailurePolicy = PartialFailurePolicy.WARN_AND_PASS,
        run_times_limit: int = 2,
        results: list[SessionResult] | None = None,
    ):
        task_item = TaskItem(info={"name": "测试任务", "mode": mode})
        await task_item.activate()
        script_uid = task_item.scripts.add(
            TaskScriptItem,
            payload={"info": {"name": "MaaNikki 托管"}},
        )
        await task_item.scripts.commit()
        script_item = task_item.scripts[script_uid]
        user_uid = script_item.users.add(
            TaskUserItem,
            payload={"info": {"user_id": "u1", "name": "主账号"}},
        )
        await script_item.users.commit()
        user_item = script_item.users[user_uid]
        script_cfg = MaaNikkiConfig(
            info=MaaNikkiConfig.Info(
                install_dir=self.install_dir,
                partial_failure_policy=partial_policy,
                run_times_limit=run_times_limit,
            )
        )
        await script_cfg.activate()
        user_cfg = MaaNikkiUserConfig(
            info=MaaNikkiUserConfig.Info(instance_name="全套日常", remained_day=-1)
        )
        await user_cfg.activate()
        queue = list(results or [])
        sessions: list[_ScriptedSession] = []

        def session_factory(_cfg, on_logs):
            sess = _ScriptedSession(queue.pop(0), on_logs)
            sessions.append(sess)
            return sess

        history = _FakeHistory()
        notifier = _FakeNotifier()
        clock = FakeClock()
        expander = MaaNikkiExpander(
            script_item,
            script_cfg,
            device=None,
            session_factory=session_factory,
            history_writer=history,
            notifier=notifier,
            now_fn=lambda: FIXED_END,
            clock=clock,
            sleep=clock.sleep,
            temp_root=self.root / "temp",
        )
        return expander, user_item, user_cfg, history, notifier, sessions

    def _make_result(self, report: RunReport | None, *, failure_kind: str | None = None, reason: str | None = None) -> SessionResult:
        return SessionResult(
            report=report,
            return_code=report.exit_code if report else 1,
            control_info=None,
            failure_kind=failure_kind,
            failure_reason=reason,
            stop_requested=False,
            logs_seen=1,
        )

    async def test_restart_required_retries_once_without_consuming_budget(self) -> None:
        expander, user_item, user_cfg, history, notifier, sessions = await self._build_fixture(
            run_times_limit=1,
            results=[
                self._make_result(_make_report(outcome=RunOutcome.RESTART_REQUIRED, exit_code=10, message="待重启")),
                self._make_result(
                    _make_report(
                        outcome=RunOutcome.SUCCEEDED,
                        exit_code=0,
                        message="完成",
                        highlights=(HIGHLIGHT_GIANT_METEOR,),
                    )
                ),
            ],
        )
        self.assertIsNone(await expander.check())
        await expander.prepare()
        worker = expander.build_worker(user_item, user_cfg, device=None)
        self.assertIsInstance(worker, MaaNikkiAutoProxyWorker)
        self.assertIsNone(await worker.check())
        await worker.main_logic()
        await worker.finish()
        await expander.finish()

        self.assertEqual(len(sessions), 2)
        self.assertEqual(user_item.info.status, "完成")
        self.assertIn("发现巨型陨星", user_cfg.info.last_result)
        self.assertEqual(len(user_item.logs), 2)
        self.assertEqual(len(history.records), 1)
        self.assertEqual(len(notifier.calls), 1)
        self.assertEqual(len(notifier.user_calls), 0)
        self.assertEqual(notifier.calls[0]["report"].completed_count, 1)
        self.assertEqual(notifier.calls[0]["report"].uncompleted_count, 0)
        self.assertIn("发现巨型陨星", notifier.calls[0]["report"].result)
        self.assertIn("📋 朝夕心愿 500/500", notifier.calls[0]["report"].result)
        self.assertIn("🌟 发现巨型陨星", notifier.calls[0]["report"].result)
        self.assertEqual(
            user_item._completion_details,
            ("📋 朝夕心愿 500/500", "🌟 发现巨型陨星"),
        )

    async def test_manual_cancel_still_records_history_and_pushes_notification(self) -> None:
        expander, user_item, user_cfg, history, notifier, _sessions = await self._build_fixture(
            run_times_limit=2,
            results=[],
        )

        class _CancellingSession:
            def __init__(self, cfg, _on_logs) -> None:
                self._report_path = cfg.report_path

            async def run(self) -> SessionResult:
                self._report_path.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "outcome": "cancelled",
                            "exit_code": 130,
                            "instance_name": "全套日常",
                            "started_at": FIXED_START.isoformat(),
                            "finished_at": FIXED_END.isoformat(),
                            "message": "收到外部 stop-and-quit 停止请求",
                            "summary_lines": [],
                            "highlights": [],
                            "failed_tasks": [],
                            "diagnostics_dir": None,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                raise asyncio.CancelledError

            async def stop(self, *, reason: str = "") -> bool:
                return True

            async def close(self) -> None:
                return None

        user_cfg.notify.enabled = True
        expander._session_factory = _CancellingSession
        self.assertIsNone(await expander.check())
        await expander.prepare()
        worker = expander.build_worker(user_item, user_cfg, device=None)
        with self.assertRaises(asyncio.CancelledError):
            await worker.main_logic()
        worker.cancelled = True
        await worker.finish()
        await user_item.set_state(status="已取消")
        expander.cancelled = True
        await expander.finish()

        self.assertEqual(user_cfg.info.proxy_status, "已取消")
        self.assertEqual(user_cfg.info.last_result, "任务已被用户手动中止")
        self.assertEqual(len(history.records), 1)
        self.assertEqual(history.records[0].status, "cancelled")
        self.assertIn("stop-and-quit", history.records[0].logs)
        self.assertEqual(len(notifier.calls), 1)
        pushed = notifier.calls[0]
        self.assertIn("自动代理任务报告", pushed["title"])
        self.assertEqual(pushed["report"].completed_count, 0)
        self.assertEqual(pushed["report"].uncompleted_count, 1)
        self.assertIn("已取消", pushed["report"].result)
        self.assertIn("任务已被用户手动中止", pushed["report"].result)
        self.assertNotIn("stop-and-quit", pushed["report"].result)
        self.assertEqual(len(notifier.user_calls), 1)
        user_payload = notifier.user_calls[0]["payload"]
        self.assertIn("主账号", user_payload.title)
        self.assertIn("任务已被用户手动中止", user_payload.text)

    async def test_failed_same_reason_stops_immediately(self) -> None:
        same_fail = _make_report(
            outcome=RunOutcome.FAILED,
            exit_code=1,
            message="实例不存在",
            failed_tasks=(FailedTask(label="启动", detail="未找到"),),
        )
        expander, user_item, user_cfg, _history, _notifier, sessions = await self._build_fixture(
            run_times_limit=5,
            results=[self._make_result(same_fail), self._make_result(same_fail)],
        )
        await expander.check()
        worker = expander.build_worker(user_item, user_cfg, device=None)
        await worker.main_logic()
        await worker.finish()
        self.assertEqual(len(sessions), 2)
        self.assertEqual(user_item.info.status, "异常")
        self.assertIn("相同失败原因", user_cfg.info.last_result)

    async def test_failed_different_reason_retries_and_cancelled_stops(self) -> None:
        exp_diff, u_diff, c_diff, _h1, _n1, sess_diff = await self._build_fixture(
            run_times_limit=2,
            results=[
                self._make_result(_make_report(outcome=RunOutcome.FAILED, exit_code=1, message="网络波动")),
                self._make_result(_make_report(outcome=RunOutcome.SUCCEEDED, exit_code=0, message="恢复成功")),
            ],
        )
        await exp_diff.check()
        w_diff = exp_diff.build_worker(u_diff, c_diff, device=None)
        await w_diff.main_logic()
        await w_diff.finish()
        self.assertEqual(len(sess_diff), 2)
        self.assertEqual(u_diff.info.status, "完成")

        exp_cancel, u_cancel, c_cancel, h_cancel, _n2, sess_cancel = await self._build_fixture(
            run_times_limit=3,
            results=[
                self._make_result(_make_report(outcome=RunOutcome.CANCELLED, exit_code=130, message="主动停机")),
            ],
        )
        await exp_cancel.check()
        w_cancel = exp_cancel.build_worker(u_cancel, c_cancel, device=None)
        await w_cancel.main_logic()
        await w_cancel.finish()
        self.assertEqual(len(sess_cancel), 1)
        self.assertEqual(u_cancel.info.status, "已取消")
        self.assertEqual(h_cancel.records[0].status, "cancelled")

    async def test_partial_policy_warn_and_pass_vs_retry_once(self) -> None:
        partial = _make_report(outcome=RunOutcome.PARTIAL, exit_code=2, message="挖掘跳过")
        exp1, u1, c1, *_rest1 = await self._build_fixture(
            partial_policy=PartialFailurePolicy.WARN_AND_PASS,
            results=[self._make_result(partial)],
        )
        await exp1.check()
        w1 = exp1.build_worker(u1, c1, device=None)
        await w1.main_logic()
        await w1.finish()
        self.assertEqual(u1.info.status, "完成")

        exp2, u2, c2, _h2, _n2, sess2 = await self._build_fixture(
            partial_policy=PartialFailurePolicy.RETRY_ONCE,
            run_times_limit=3,
            results=[self._make_result(partial), self._make_result(partial)],
        )
        await exp2.check()
        w2 = exp2.build_worker(u2, c2, device=None)
        await w2.main_logic()
        await w2.finish()
        self.assertEqual(len(sess2), 2)
        self.assertEqual(u2.info.status, "异常")

    async def test_gui_workers_and_remained_day_admission(self) -> None:
        exp_cfg, u_cfg, c_cfg, *_ = await self._build_fixture(mode=TaskMode.SCRIPT_CONFIG)
        c_zero = MaaNikkiUserConfig(info=MaaNikkiUserConfig.Info(remained_day=0, enabled=True))
        exp_auto, *_ = await self._build_fixture(mode=TaskMode.AUTO_PROXY)
        self.assertFalse(exp_auto.can_run_user(c_zero))

        launched = FakeProcessManager(running_sequence=[True, False])

        async def launcher(**_kwargs):
            return launched

        exp_cfg._gui_launcher = launcher
        exp_cfg.task_info._native_config_action = "save"
        await exp_cfg.check()
        w_cfg = exp_cfg.build_worker(u_cfg, c_cfg, device=None)
        self.assertIsInstance(w_cfg, MaaNikkiScriptConfigWorker)
        await w_cfg.main_logic()
        await w_cfg.finish()
        self.assertEqual(u_cfg.info.status, "完成")

        exp_view, u_view, c_view, *_ = await self._build_fixture(mode=TaskMode.SCRIPT_VIEW)
        exp_view._gui_launcher = launcher
        await exp_view.check()
        w_view = exp_view.build_worker(u_view, c_view, device=None)
        self.assertIsInstance(w_view, MaaNikkiScriptViewWorker)

    async def test_options_instances_route_and_plugin_decl_assets(self) -> None:
        uid = uuid4()
        script_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=self.install_dir))
        await script_cfg.activate()
        user_uid = script_cfg.users.add(
            MaaNikkiUserConfig,
            payload={"info": {"name": "账号一"}},
        )
        await script_cfg.users.commit()
        registry = {uid: script_cfg}

        async def fake_lister(*, exe_path: Path) -> tuple[str, ...]:
            self.assertEqual(exe_path, self.install_dir / "MaaNikki.exe")
            return ("全套日常", "周本")

        ok_by_user = await fetch_instance_options(
            _FakeRequest({"configUid": str(user_uid)}),
            script_registry=registry,
            lister=fake_lister,
        )
        self.assertEqual(ok_by_user.code, 200)
        self.assertEqual([item.value for item in ok_by_user.data], ["全套日常", "周本"])

        ok_by_script = await fetch_instance_options(
            _FakeRequest({"script_id": str(uid)}),
            script_registry=registry,
            lister=fake_lister,
        )
        self.assertEqual(ok_by_script.code, 200)
        self.assertEqual([item.value for item in ok_by_script.data], ["全套日常", "周本"])

        bad = await fetch_instance_options(
            _FakeRequest({"configUid": "not-a-uuid"}),
            script_registry=registry,
            lister=fake_lister,
        )
        self.assertEqual(bad.code, 400)

        plugin = PLUGIN()
        self.assertEqual(plugin.script_type_key, "MaaNikki")
        self.assertIsNotNone(History)

        pkg_root = Path(__file__).resolve().parents[1] / "src" / "maanikki_adapter"
        issue_report = json.loads((pkg_root / "issue-report.json").read_text(encoding="utf-8"))
        self.assertEqual(issue_report["version"], 1)
        self.assertEqual(issue_report["reports"][0]["configType"], "MaaNikkiConfig")
        for locale in ("zh-CN", "en-US", "ja-JP"):
            data = json.loads((pkg_root / "i18n" / f"{locale}.json").read_text(encoding="utf-8"))
            self.assertIn("plugins.maanikki_adapter.user.config.info.remained_day.unit", data)
            self.assertIn("plugins.maanikki_adapter.user.config.info.remained_day.valueLabels.-1", data)


if __name__ == "__main__":
    unittest.main()
