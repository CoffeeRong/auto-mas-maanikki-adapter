"""L3/L4 任务重试矩阵、History/Notify/LogRecord、API 路由与插件元数据测试。"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import types
import unittest
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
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
from maanikki_adapter.session import HookRunResult, SessionResult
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
    diagnostics_dir: str | None = None,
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
        diagnostics_dir=diagnostics_dir,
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

    async def push_proxy_result(
        self,
        *,
        title: str,
        report: object,
        task_info: object | None = None,
        images: Sequence[object] = (),
    ) -> None:
        self.calls.append(
            {
                "title": title,
                "report": report,
                "task_info": task_info,
                "images": tuple(images),
            }
        )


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
        proxy_times_limit: int = 0,
        attach_failure_screenshots: bool = True,
        available_instances: list[str] | None = None,
        remained_day: int = -1,
        now_fn=None,
        hook_runner=None,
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
                proxy_times_limit=proxy_times_limit,
                attach_failure_screenshots=attach_failure_screenshots,
            )
        )
        await script_cfg.activate()
        user_cfg = MaaNikkiUserConfig(
            info=MaaNikkiUserConfig.Info(
                instance_name="全套日常",
                remained_day=remained_day,
            )
        )
        await user_cfg.activate()
        queue = list(results or [])
        sessions: list[_ScriptedSession] = []

        def session_factory(_cfg, on_logs):
            sess = _ScriptedSession(queue.pop(0), on_logs)
            sessions.append(sess)
            return sess

        instances_json = json.dumps(
            available_instances if available_instances is not None else ["全套日常", "周本"],
            ensure_ascii=False,
        ).encode("utf-8")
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
            now_fn=now_fn or (lambda: FIXED_END),
            clock=clock,
            sleep=clock.sleep,
            temp_root=self.root / "temp",
            process_manager_factory=lambda: FakeProcessManager(
                stdout=instances_json,
                returncode=0,
            ),
            hook_runner=hook_runner,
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
        locale_keys: dict[str, set[str]] = {}
        for locale in ("zh-CN", "en-US", "ja-JP"):
            data = json.loads((pkg_root / "i18n" / f"{locale}.json").read_text(encoding="utf-8"))
            locale_keys[locale] = set(data)
            self.assertIn("plugins.maanikki_adapter.user.config.info.remained_day.unit", data)
            self.assertIn("plugins.maanikki_adapter.user.config.info.remained_day.valueLabels.-1", data)
            self.assertIn("plugins.maanikki_adapter.script.config.info.proxy_times_limit.label", data)
            self.assertIn("plugins.maanikki_adapter.script.config.info.attach_failure_screenshots.label", data)
            self.assertIn("plugins.maanikki_adapter.user.config.info.script_before_task.label", data)
            self.assertIn("plugins.maanikki_adapter.user.config.info.script_after_task.label", data)
        self.assertEqual(locale_keys["zh-CN"], locale_keys["en-US"])
        self.assertEqual(locale_keys["zh-CN"], locale_keys["ja-JP"])

    async def test_remained_day_decrement_and_daily_proxy_limit_rollover(self) -> None:
        cst = timezone(timedelta(hours=8))
        current = [datetime(2026, 12, 26, 10, 0, 0, tzinfo=cst)]
        ok = self._make_result(_make_report(outcome=RunOutcome.SUCCEEDED, exit_code=0))
        expander, user_item, user_cfg, _h, _n, _s = await self._build_fixture(
            proxy_times_limit=2,
            remained_day=3,
            now_fn=lambda: current[0],
            results=[ok, ok, ok],
        )
        self.assertIsNone(await expander.check())
        self.assertTrue(expander.can_run_user(user_cfg))

        # 当日第 1 次成功：remained_day 3 -> 2，proxy_times = 1
        w1 = expander.build_worker(user_item, user_cfg, device=None)
        await w1.main_logic()
        await w1.finish()
        self.assertEqual(user_cfg.info.remained_day, 2)
        self.assertEqual(user_cfg.info.proxy_times, 1)
        self.assertEqual(user_cfg.info.last_proxy_date, "2026-12-26")
        self.assertTrue(expander.can_run_user(user_cfg))

        # 当日第 2 次成功：proxy_times = 2，不重复扣减 remained_day
        w2 = expander.build_worker(user_item, user_cfg, device=None)
        await w2.main_logic()
        await w2.finish()
        self.assertEqual(user_cfg.info.remained_day, 2)
        self.assertEqual(user_cfg.info.proxy_times, 2)
        self.assertFalse(expander.can_run_user(user_cfg))

        # 跨东四区换日（次日 04:00 CST）后重新准入并扣减 remained_day 2 -> 1
        current[0] = datetime(2026, 12, 27, 4, 0, 0, tzinfo=cst)
        self.assertTrue(expander.can_run_user(user_cfg))
        w3 = expander.build_worker(user_item, user_cfg, device=None)
        await w3.main_logic()
        await w3.finish()
        self.assertEqual(user_cfg.info.remained_day, 1)
        self.assertEqual(user_cfg.info.proxy_times, 1)
        self.assertEqual(user_cfg.info.last_proxy_date, "2026-12-27")

    async def test_failure_diagnostic_screenshots_attached_and_gated(self) -> None:
        diag = self.install_dir / "debug" / "on_error"
        diag.mkdir(parents=True)
        shot = diag / "error.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        os.utime(shot, (2000, 2000))

        fail_report = _make_report(
            outcome=RunOutcome.FAILED,
            exit_code=1,
            message="卡住",
            diagnostics_dir="debug/on_error",
        )
        expander, user_item, user_cfg, _h, notifier, _s = await self._build_fixture(
            run_times_limit=1,
            attach_failure_screenshots=True,
            results=[self._make_result(fail_report), self._make_result(fail_report)],
        )
        user_cfg.notify.enabled = True
        self.assertIsNone(await expander.check())
        await expander.prepare()
        worker = expander.build_worker(user_item, user_cfg, device=None)
        await worker.main_logic()
        await worker.finish()
        await expander.finish()

        self.assertEqual(len(notifier.calls[0]["images"]), 1)
        self.assertEqual(
            len(notifier.calls[0]["report"].template_context().get("screenshots", ())),
            1,
        )
        self.assertEqual(len(notifier.user_calls[0]["payload"].images), 1)
        self.assertIn("notify-image://", notifier.user_calls[0]["payload"].html)

        # 关闭开关后不附带任何截图
        exp_off, u_off, c_off, _h2, n_off, _s2 = await self._build_fixture(
            run_times_limit=1,
            attach_failure_screenshots=False,
            results=[self._make_result(fail_report), self._make_result(fail_report)],
        )
        c_off.notify.enabled = True
        await exp_off.check()
        await exp_off.prepare()
        w_off = exp_off.build_worker(u_off, c_off, device=None)
        await w_off.main_logic()
        await w_off.finish()
        await exp_off.finish()
        self.assertEqual(len(n_off.calls[0]["images"]), 0)
        self.assertEqual(len(n_off.user_calls[0]["payload"].images), 0)

        # PARTIAL（退出码 2）带 diagnostics_dir 时同样附带截图
        partial_report = _make_report(
            outcome=RunOutcome.PARTIAL,
            exit_code=2,
            message="部分完成",
            diagnostics_dir="debug/on_error",
        )
        exp_p, u_p, c_p, _hp, n_p, _sp = await self._build_fixture(
            partial_policy=PartialFailurePolicy.WARN_AND_PASS,
            attach_failure_screenshots=True,
            results=[self._make_result(partial_report)],
        )
        c_p.notify.enabled = True
        await exp_p.check()
        await exp_p.prepare()
        w_p = exp_p.build_worker(u_p, c_p, device=None)
        await w_p.main_logic()
        await w_p.finish()
        await exp_p.finish()
        self.assertEqual(len(n_p.calls[0]["images"]), 1)
        self.assertEqual(len(n_p.user_calls[0]["payload"].images), 1)

        # 首次失败但重试成功后不得附带过期诊断截图
        exp_rec, u_rec, c_rec, _h3, n_rec, _s3 = await self._build_fixture(
            run_times_limit=2,
            attach_failure_screenshots=True,
            results=[
                self._make_result(fail_report),
                self._make_result(_make_report(outcome=RunOutcome.SUCCEEDED, exit_code=0)),
            ],
        )
        await exp_rec.check()
        await exp_rec.prepare()
        w_rec = exp_rec.build_worker(u_rec, c_rec, device=None)
        await w_rec.main_logic()
        await w_rec.finish()
        await exp_rec.finish()
        self.assertEqual(len(n_rec.calls[0]["images"]), 0)

    async def test_contract_precheck_legacy_cli_and_unknown_instance(self) -> None:
        exp_old, _u, _c, *_ = await self._build_fixture()
        exp_old._process_factory = lambda: FakeProcessManager(
            stderr=b"unknown option: --list-instances",
            returncode=2,
        )
        err = await exp_old.check()
        self.assertIsNotNone(err)
        self.assertIn("升级", err or "")
        self.assertIn("--list-instances", err or "")

        exp_missing, u2, c2, *_ = await self._build_fixture(
            available_instances=["仅有的实例"],
        )
        self.assertIsNone(await exp_missing.check())
        worker = exp_missing.build_worker(u2, c2, device=None)
        check_err = await worker.check()
        self.assertIsNotNone(check_err)
        self.assertIn("仅有的实例", check_err or "")

    async def test_before_and_after_hooks_log_output_and_run_on_cancel(self) -> None:
        before_path = self.root / "before.py"
        after_path = self.root / "after.py"
        before_path.write_text("print('before')\n", encoding="utf-8")
        after_path.write_text("print('after')\n", encoding="utf-8")
        events: list[str] = []

        async def fake_hook_runner(*, script_path: Path, label: str, **_kwargs) -> HookRunResult:
            events.append(f"{label}:{script_path.name}")
            if label == "任务前脚本":
                return HookRunResult(
                    status="failed",
                    returncode=1,
                    stdout="pre-out",
                    stderr="pre-err",
                    elapsed_seconds=0.5,
                    message="任务前脚本执行失败（返回码 1，用时 0.5s）",
                )
            return HookRunResult(
                status="success",
                returncode=0,
                stdout="post-out",
                stderr="",
                elapsed_seconds=0.3,
                message="任务后脚本执行成功（返回码 0，用时 0.3s）",
            )

        expander, user_item, user_cfg, history, _n, _s = await self._build_fixture(
            hook_runner=fake_hook_runner,
            results=[self._make_result(_make_report(outcome=RunOutcome.SUCCEEDED, exit_code=0))],
        )
        user_cfg.info.if_script_before_task = True
        user_cfg.info.script_before_task = before_path
        user_cfg.info.if_script_after_task = True
        user_cfg.info.script_after_task = after_path
        await user_cfg.commit()
        self.assertIsNone(await expander.check())
        worker = expander.build_worker(user_item, user_cfg, device=None)
        await worker.main_logic()
        await worker.finish()

        self.assertEqual(events, ["任务前脚本:before.py", "任务后脚本:after.py"])
        self.assertEqual(user_item.info.status, "完成")
        self.assertIn("pre-out", history.records[0].logs)
        self.assertIn("[stderr] pre-err", history.records[0].logs)
        self.assertIn("post-out", history.records[0].logs)

        # 任务中途取消时仍保证后置脚本收尾执行一次
        events.clear()
        exp_c, u_c, c_c, h_c, _n_c, _s_c = await self._build_fixture(
            hook_runner=fake_hook_runner,
        )
        c_c.info.if_script_before_task = True
        c_c.info.script_before_task = None
        c_c.info.if_script_after_task = True
        c_c.info.script_after_task = after_path
        await c_c.commit()

        class _CancelRun:
            async def run(self) -> SessionResult:
                raise asyncio.CancelledError

            async def stop(self, *, reason: str = "") -> bool:
                return True

            async def close(self) -> None:
                return None

        exp_c._session_factory = lambda _cfg, _logs: _CancelRun()
        await exp_c.check()
        w_c = exp_c.build_worker(u_c, c_c, device=None)
        with self.assertRaises(asyncio.CancelledError):
            await w_c.main_logic()
        w_c.cancelled = True
        await w_c.finish()
        self.assertEqual(events, ["任务后脚本:after.py"])
        self.assertIn("未配置脚本路径", h_c.records[0].logs)
        self.assertIn("post-out", h_c.records[0].logs)

    async def test_history_structured_data_and_user_notify_noise_filtering(self) -> None:
        # 1. 普通成功 + only_on_failure=True -> 账号通知静默，HistoryWrite.data 结构化字段齐全
        exp1, u1, c1, h1, n1, _s1 = await self._build_fixture(
            results=[
                self._make_result(
                    _make_report(outcome=RunOutcome.SUCCEEDED, exit_code=0, message="全部完成")
                )
            ],
        )
        c1.notify.enabled = True
        c1.notify.only_on_failure = True
        c1.notify.notify_on_giant_meteor = True
        await exp1.check()
        w1 = exp1.build_worker(u1, c1, device=None)
        await w1.main_logic()
        await w1.finish()

        self.assertEqual(len(n1.user_calls), 0)
        self.assertEqual(len(h1.records), 1)
        data1 = h1.records[0].data
        run1 = data1["maanikki_run"]
        run1_val = run1.value if hasattr(run1, "value") else run1["value"]
        self.assertEqual(run1_val["instance_name"], "全套日常")
        self.assertEqual(run1_val["outcome"], "succeeded")
        self.assertEqual(run1_val["exit_code"], 0)
        self.assertEqual(run1_val["attempts"], 1)
        self.assertFalse(run1_val["giant_meteor_found"])

        # 2. 成功但命中巨型陨星 + only_on_failure=True + notify_on_giant_meteor=True -> 强制推送高亮提醒
        exp2, u2, c2, h2, n2, _s2 = await self._build_fixture(
            results=[
                self._make_result(
                    _make_report(
                        outcome=RunOutcome.SUCCEEDED,
                        exit_code=0,
                        message="全部完成",
                        highlights=(HIGHLIGHT_GIANT_METEOR,),
                    )
                )
            ],
        )
        c2.notify.enabled = True
        c2.notify.only_on_failure = True
        c2.notify.notify_on_giant_meteor = True
        await exp2.check()
        w2 = exp2.build_worker(u2, c2, device=None)
        await w2.main_logic()
        await w2.finish()

        self.assertEqual(len(n2.user_calls), 1)
        self.assertIn("巨型陨星提醒", n2.user_calls[0]["payload"].title)
        run2 = h2.records[0].data["maanikki_run"]
        run2_val = run2.value if hasattr(run2, "value") else run2["value"]
        self.assertTrue(run2_val["giant_meteor_found"])
        self.assertEqual(run2_val["highlights"], [HIGHLIGHT_GIANT_METEOR])
        meteor_cnt = h2.records[0].data["giant_meteor_found"]
        self.assertEqual(
            meteor_cnt.value if hasattr(meteor_cnt, "value") else meteor_cnt["value"],
            1,
        )

    async def test_log_analysis_nodes_and_obs_failure_replay_attachment(self) -> None:
        from maanikki_adapter.contract import InstanceRuntimeState, TaskProgressItem
        from maanikki_adapter.reporting import build_log_analysis_nodes

        state = InstanceRuntimeState(
            instance_id="inst-1",
            is_running=True,
            connected=True,
            resource_loaded=True,
            tasker_inited=True,
            progress_signature="sig-1",
            overall_status="Running",
            task_items=(
                TaskProgressItem(task_id="登录签到", status="succeeded", order=1),
                TaskProgressItem(task_id="朝夕心愿", status="running", order=2),
                TaskProgressItem(task_id="美鸭梨挖掘", status="failed", order=3),
            ),
        )
        live_nodes = build_log_analysis_nodes(state, timestamp=FIXED_START.timestamp())
        self.assertEqual(
            [(n.node_id, n.status) for n in live_nodes],
            [
                ("maanikki/登录签到", "success"),
                ("maanikki/朝夕心愿", "running"),
                ("maanikki/美鸭梨挖掘", "failed"),
            ],
        )

        replay_file = self.root / "failure_replay.mp4"
        replay_file.write_bytes(b"mp4-stub")
        replay_calls = 0

        async def fake_save_replay() -> object:
            nonlocal replay_calls
            replay_calls += 1
            return types.SimpleNamespace(path=replay_file, archive_mode="copy")

        fail_report = _make_report(
            outcome=RunOutcome.FAILED,
            exit_code=1,
            message="识别超时",
            failed_tasks=(FailedTask(label="朝夕心愿", detail="超时"),),
        )
        exp_fail, u_fail, c_fail, h_fail, _n_fail, _s_fail = await self._build_fixture(
            run_times_limit=1,
            results=[self._make_result(fail_report), self._make_result(fail_report)],
        )
        exp_fail.script_config.info.failure_replay_enabled = True
        await exp_fail.script_config.commit()
        exp_fail._replay_saver = fake_save_replay
        await exp_fail.check()
        w_fail = exp_fail.build_worker(u_fail, c_fail, device=None)
        await w_fail.main_logic()
        await w_fail.finish()

        self.assertEqual(replay_calls, 1)
        self.assertEqual(len(h_fail.records[0].attachments), 1)
        attachment = h_fail.records[0].attachments[0]
        self.assertEqual(attachment.kind, "video")
        self.assertEqual(attachment.role, "failure_replay")
        self.assertEqual(attachment.path, replay_file)
        if hasattr(u_fail, "log_analysis"):
            self.assertEqual(u_fail.log_analysis.close_reason, "worker_error")
            self.assertTrue(len(u_fail.log_analysis.nodes) >= 1)
        else:
            self.assertEqual(u_fail._published_log_analysis[-1][1], "worker_error")


if __name__ == "__main__":
    unittest.main()
