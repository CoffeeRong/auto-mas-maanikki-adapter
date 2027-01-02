"""分组 A（托管自动更新）与分组 B（RunReport v2 公开统计）测试（零真实睡眠与网络）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _fakes import (
    FIXED_END,
    FIXED_START,
    FakeProcessManager,
    install_auto_mas_core_stub,
)

install_auto_mas_core_stub()

from auto_mas_core import TaskMode, TaskScriptItem, TaskUserItem
from auto_mas_core.host.models_task import TaskItem

from maanikki_adapter.config import MaaNikkiConfig, MaaNikkiUserConfig
from maanikki_adapter.contract import (
    HIGHLIGHT_GIANT_METEOR,
    ContractError,
    RunReport,
    RunTaskStatus,
    UpdateApplyResult,
    UpdateApplyStatus,
    UpdateChannel,
    UpdateCheckResult,
    UpdateCheckStatus,
    UpdateMode,
    UpdateSource,
    build_apply_update_args,
    build_autostart_args,
    build_check_update_args,
    format_duration_cn,
    validate_proxy_url_or_empty,
)
from maanikki_adapter.reporting import build_history_data, build_proxy_result_report
from maanikki_adapter.session import SessionError, SessionResult
from maanikki_adapter.tasks import MaaNikkiExpander
from maanikki_adapter.updater import (
    ENV_GITHUB_PAT,
    ENV_MIRRORCHYAN_CDK,
    ENV_UPDATE_PROXY,
    UpdateContractError,
    apply_update,
    build_update_env,
    check_update,
    prepare_managed_update,
    try_apply_update_for_restart,
)

CST = timezone(timedelta(hours=8))


def _make_check_json(
    *,
    has_update: bool = True,
    current_version: str = "0.10.2",
    latest_version: str = "0.10.3",
) -> bytes:
    payload = {
        "schema_version": 1,
        "status": "update_available" if has_update else "up_to_date",
        "current_version": current_version,
        "latest_version": latest_version if has_update else current_version,
        "has_update": has_update,
        "source": "github" if has_update else None,
        "channel": "stable",
        "update_type": "incremental" if has_update else None,
        "asset_name": "MaaNikki-v0.10.3-from-v0.10.2.patch.zip" if has_update else None,
        "asset_size": 1024 if has_update else None,
        "sha256": "a" * 64 if has_update else None,
        "download_url": (
            "https://github.com/architect9331/MaaNikki/releases/download/v0.10.3/p.zip"
            if has_update
            else None
        ),
        "release_note": "notes",
    }
    return json.dumps(payload).encode("utf-8")


def _make_apply_json(
    *,
    status: str = "updated",
    restart_required: bool = True,
    previous_version: str = "0.10.2",
    current_version: str = "0.10.3",
    message: str = "更新已安装完成",
) -> bytes:
    payload = {
        "schema_version": 1,
        "status": status,
        "current_version": current_version,
        "previous_version": previous_version,
        "target_version": current_version if status != "up_to_date" else None,
        "source": "github",
        "channel": "stable",
        "update_type": "incremental" if status == "updated" else None,
        "restart_required": restart_required,
        "message": message,
    }
    return json.dumps(payload).encode("utf-8")


def _make_v2_report_json(
    *,
    outcome: str = "succeeded",
    exit_code: int = 0,
    highlights: list[str] | None = None,
    energy_spent: int = 240,
    energy_remaining: int | None = 80,
    zhaoxi_score: int | None = 500,
    xinghai_score: int | None = 500,
    bling_gained: int = 120000,
) -> bytes:
    payload = {
        "schema_version": 2,
        "outcome": outcome,
        "exit_code": exit_code,
        "instance_name": "全套日常",
        "started_at": FIXED_START.isoformat(),
        "finished_at": FIXED_END.isoformat(),
        "duration_secs": 1092.0,
        "message": "任务执行完成",
        "summary_lines": ["朝夕心愿 500/500"],
        "highlights": highlights or [],
        "failed_tasks": [],
        "diagnostics_dir": None,
        "metrics": {
            "is_day_summary": False,
            "entry_count": 3,
            "energy_spent": energy_spent,
            "energy_remaining": energy_remaining,
            "zhaoxi_score": zhaoxi_score,
            "xinghai_score": xinghai_score,
            "realm_runs": 6,
            "combat_runs": 2,
            "bling_gained": bling_gained,
            "starlight_crystals_gained": 40,
            "particles_gained": 18,
            "realm_materials_gained": 12,
            "combat_materials_gained": 5,
            "open_world_pickups": 30,
        },
        "tasks": [
            {"label": "朝夕心愿", "status": "succeeded", "duration_secs": 42.5},
            {
                "label": "星海拾光",
                "status": "failed",
                "duration_secs": 10.0,
                "detail": "超时",
            },
        ],
    }
    return json.dumps(payload).encode("utf-8")


class _ScriptedSession:
    def __init__(self, results: list[SessionResult]) -> None:
        self._results = list(results)
        self.calls = 0

    async def run(self) -> SessionResult:
        item = self._results[self.calls]
        self.calls += 1
        return item

    async def stop(self, *, reason: str = "") -> bool:
        return True

    async def close(self) -> None:
        return None


class _FakeHistory:
    def __init__(self) -> None:
        self.records: list[object] = []

    async def record(self, record: object) -> object:
        self.records.append(record)
        return record


class _FakeNotifier:
    def __init__(self) -> None:
        self.proxy_calls: list[dict[str, object]] = []
        self.user_calls: list[dict[str, object]] = []

    def user_target(self, user_config: object) -> dict[str, object]:
        return {"user_config": user_config}

    async def dispatch_task_notification(
        self, payload: object, targets: list[object], *, task_info: object | None = None
    ) -> None:
        self.user_calls.append({"payload": payload, "targets": targets})

    async def push_proxy_result(
        self,
        *,
        title: str,
        report: object,
        task_info: object | None = None,
        images: object = (),
    ) -> None:
        self.proxy_calls.append({"title": title, "report": report, "images": images})


class TestManagedUpdate(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.exe_path = self.root / "MaaNikki.exe"
        self.exe_path.write_bytes(b"stub")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_update_contract_arg_builders_and_proxy_validation(self) -> None:
        self.assertEqual(
            build_check_update_args(source=UpdateSource.GITHUB, channel=UpdateChannel.BETA),
            ("--check-update", "--update-source", "github", "--update-channel", "beta"),
        )
        self.assertEqual(
            build_apply_update_args(
                source=UpdateSource.MIRRORCHYAN, channel=UpdateChannel.STABLE
            ),
            (
                "--apply-update",
                "--update-source",
                "mirrorchyan",
                "--update-channel",
                "stable",
            ),
        )
        self.assertEqual(validate_proxy_url_or_empty("  "), "")
        self.assertEqual(
            validate_proxy_url_or_empty("http://127.0.0.1:7890"),
            "http://127.0.0.1:7890",
        )
        with self.assertRaises(ValueError):
            validate_proxy_url_or_empty("ftp://bad.host")
        with self.assertRaises(ValueError):
            validate_proxy_url_or_empty("http://bad host:7890")

        env = build_update_env(
            mirror_chyan_cdk="secret-cdk",
            github_pat="ghp_secret",
            proxy_url="socks5://127.0.0.1:1080",
            base_env={"PATH": "C:\\Windows", ENV_MIRRORCHYAN_CDK: "stale"},
        )
        self.assertEqual(env[ENV_MIRRORCHYAN_CDK], "secret-cdk")
        self.assertEqual(env[ENV_GITHUB_PAT], "ghp_secret")
        self.assertEqual(env[ENV_UPDATE_PROXY], "socks5://127.0.0.1:1080")

        with self.assertRaises(ContractError):
            UpdateCheckResult.from_json(
                json.dumps(
                    {
                        "schema_version": 1,
                        "status": "up_to_date",
                        "current_version": "0.10.2",
                        "latest_version": "0.10.3",
                        "has_update": True,
                        "source": None,
                        "channel": "stable",
                        "update_type": None,
                        "asset_name": None,
                        "asset_size": None,
                        "sha256": None,
                        "download_url": None,
                        "release_note": "",
                    }
                )
            )
        with self.assertRaises(ContractError):
            UpdateApplyResult.from_json("{corrupt")

    async def test_check_and_apply_update_via_process_manager(self) -> None:
        check_mgr = FakeProcessManager(stdout=_make_check_json(), returncode=0)
        res = await check_update(
            exe_path=self.exe_path,
            source=UpdateSource.AUTO,
            channel=UpdateChannel.STABLE,
            env={ENV_MIRRORCHYAN_CDK: "secret"},
            process_manager_factory=lambda: check_mgr,
        )
        self.assertTrue(res.has_update)
        self.assertEqual(res.status, UpdateCheckStatus.UPDATE_AVAILABLE)
        # Secrets must only travel via env, never argv.
        self.assertNotIn("secret", " ".join(check_mgr.opened_calls[0][1]))
        self.assertEqual(check_mgr.opened_calls[0][2]["env"][ENV_MIRRORCHYAN_CDK], "secret")

        bad_mgr = FakeProcessManager(stdout=b"{broken", returncode=0)
        with self.assertRaises(UpdateContractError) as ctx:
            await check_update(
                exe_path=self.exe_path,
                process_manager_factory=lambda: bad_mgr,
            )
        self.assertIn("契约损坏", str(ctx.exception))

        apply_mgr = FakeProcessManager(stdout=_make_apply_json(), returncode=10)
        applied = await apply_update(
            exe_path=self.exe_path,
            process_manager_factory=lambda: apply_mgr,
        )
        self.assertEqual(applied.status, UpdateApplyStatus.UPDATED)
        self.assertTrue(applied.restart_required)

        mismatch_mgr = FakeProcessManager(stdout=_make_apply_json(), returncode=0)
        with self.assertRaises(UpdateContractError) as ctx:
            await apply_update(
                exe_path=self.exe_path,
                process_manager_factory=lambda: mismatch_mgr,
            )
        self.assertIn("不一致", str(ctx.exception))

        legacy_apply_mgr = FakeProcessManager(
            stdout=b"",
            stderr=b"error: unrecognized arguments: --apply-update",
            returncode=1,
        )
        with self.assertRaises(SessionError) as ctx:
            await apply_update(
                exe_path=self.exe_path,
                process_manager_factory=lambda: legacy_apply_mgr,
            )
        self.assertIn("升级", str(ctx.exception))

    async def test_prepare_managed_update_and_restart_loop(self) -> None:
        check_res = UpdateCheckResult.from_json(_make_check_json(has_update=True))
        apply_res = UpdateApplyResult.from_json(_make_apply_json())
        apply_calls = 0

        async def _check(**kwargs: object) -> UpdateCheckResult:
            return check_res

        async def _apply(**kwargs: object) -> UpdateApplyResult:
            nonlocal apply_calls
            apply_calls += 1
            return apply_res

        check_only = await prepare_managed_update(
            exe_path=self.exe_path,
            mode=UpdateMode.CHECK_ONLY,
            source=UpdateSource.AUTO,
            channel=UpdateChannel.STABLE,
            check_fn=_check,
            apply_fn=_apply,
        )
        self.assertEqual(check_only.status, "update_available")
        self.assertEqual(apply_calls, 0)

        auto_apply = await prepare_managed_update(
            exe_path=self.exe_path,
            mode=UpdateMode.AUTO_APPLY,
            source=UpdateSource.AUTO,
            channel=UpdateChannel.STABLE,
            check_fn=_check,
            apply_fn=_apply,
        )
        self.assertEqual(auto_apply.status, "updated")
        self.assertTrue(auto_apply.applied)
        self.assertEqual(apply_calls, 1)

        restart_note = await try_apply_update_for_restart(
            exe_path=self.exe_path,
            mode=UpdateMode.AUTO_APPLY,
            source=UpdateSource.AUTO,
            channel=UpdateChannel.STABLE,
            apply_fn=_apply,
        )
        self.assertIsNotNone(restart_note)
        assert restart_note is not None
        self.assertIn("0.10.3", restart_note)
        self.assertEqual(apply_calls, 2)

        async def _corrupt_check(**kwargs: object) -> UpdateCheckResult:
            raise UpdateContractError("--check-update 输出契约损坏或版本不兼容")

        blocked = await prepare_managed_update(
            exe_path=self.exe_path,
            mode=UpdateMode.AUTO_APPLY,
            source=UpdateSource.AUTO,
            channel=UpdateChannel.STABLE,
            check_fn=_corrupt_check,
        )
        self.assertEqual(blocked.status, "failed")
        self.assertIsNotNone(blocked.blocking_error)

    async def test_expander_prepare_and_restart_required_closed_loop(self) -> None:
        config = MaaNikkiConfig(
            info={
                "name": "MaaNikki",
                "install_dir": self.root,
                "run_times_limit": 1,
            },
            updates={
                "mode": UpdateMode.AUTO_APPLY,
                "source": UpdateSource.GITHUB,
                "channel": UpdateChannel.STABLE,
            },
        )
        await config.activate()
        user_cfg = MaaNikkiUserConfig(
            info={"name": "主号", "instance_name": "全套日常"}
        )
        await user_cfg.activate()
        task_item = TaskItem(info={"name": "日常", "mode": TaskMode.AUTO_PROXY})
        await task_item.activate()
        script_uid = task_item.scripts.add(
            TaskScriptItem, payload={"info": {"name": "MaaNikki"}}
        )
        await task_item.scripts.commit()
        script_item = task_item.scripts[script_uid]
        user_uid = script_item.users.add(
            TaskUserItem, payload={"info": {"name": "主号"}}
        )
        await script_item.users.commit()
        user_item = script_item.users[user_uid]

        restart_report = RunReport.from_json(
            _make_v2_report_json(outcome="restart_required", exit_code=10)
        )
        ok_report = RunReport.from_json(
            _make_v2_report_json(
                outcome="succeeded",
                exit_code=0,
                highlights=[HIGHLIGHT_GIANT_METEOR],
            )
        )
        scripted = _ScriptedSession(
            [
                SessionResult(
                    report=restart_report,
                    return_code=10,
                    control_info=None,
                    failure_kind=None,
                    failure_reason=None,
                    stop_requested=False,
                    logs_seen=0,
                ),
                SessionResult(
                    report=ok_report,
                    return_code=0,
                    control_info=None,
                    failure_kind=None,
                    failure_reason=None,
                    stop_requested=False,
                    logs_seen=1,
                ),
            ]
        )
        apply_calls = 0

        async def _check(**kwargs: object) -> UpdateCheckResult:
            return UpdateCheckResult.from_json(_make_check_json(has_update=False))

        async def _apply(**kwargs: object) -> UpdateApplyResult:
            nonlocal apply_calls
            apply_calls += 1
            return UpdateApplyResult.from_json(_make_apply_json())

        history = _FakeHistory()
        notifier = _FakeNotifier()
        expander = MaaNikkiExpander(
            script_item,
            config,
            session_factory=lambda cfg, on_logs: scripted,
            history_writer=history,
            notifier=notifier,
            now_fn=lambda: datetime(2026, 12, 26, 8, 30, 0, tzinfo=CST),
            temp_root=self.root / "tmp",
            update_checker=_check,
            update_applier=_apply,
            verify_contract=False,
        )
        self.assertIsNone(await expander.check())
        await expander.prepare()
        worker = expander.build_worker(user_item, user_cfg)
        self.assertIsNone(await worker.check())
        await worker.main_logic()
        await expander.finish()

        self.assertEqual(apply_calls, 1)
        self.assertEqual(scripted.calls, 2)
        self.assertEqual(user_item.info.status, "完成")
        self.assertEqual(len(history.records), 1)
        history_data = history.records[0].data
        dump = lambda v: v.model_dump() if hasattr(v, "model_dump") else v  # noqa: E731
        self.assertEqual(dump(history_data["energy_spent"]), {"kind": "counter", "value": 240})
        self.assertEqual(dump(history_data["energy_remaining"]), {"kind": "snapshot", "value": 80})
        self.assertEqual(dump(history_data["zhaoxi_score"]), {"kind": "snapshot", "value": 500})
        self.assertEqual(dump(history_data["report_schema_version"]), {"kind": "snapshot", "value": 2})
        self.assertEqual(
            dump(history_data["task_counts"]),
            {
                "kind": "counter",
                "value": {"succeeded": 1, "failed": 1, "skipped": 0, "cancelled": 0},
            },
        )
        self.assertEqual(len(notifier.proxy_calls), 1)
        proxy_report = notifier.proxy_calls[0]["report"]
        self.assertIn("本轮汇总", proxy_report.result)
        self.assertIn("耗体 240", proxy_report.result)
        self.assertIn("巨型陨星 1 次", proxy_report.result)


class TestRunReportV2(unittest.TestCase):
    def test_autostart_args_requests_v2_and_allows_v1(self) -> None:
        v2_args = build_autostart_args(
            instance_name="日常",
            control_file=Path("c.json"),
            run_report=Path("r.json"),
        )
        self.assertIn("--run-report-version", v2_args)
        self.assertIn("2", v2_args)
        v1_args = build_autostart_args(
            instance_name="日常",
            control_file=Path("c.json"),
            run_report=Path("r.json"),
            report_version=1,
        )
        self.assertNotIn("--run-report-version", v1_args)

    def test_run_report_v2_parsing_formatting_and_strict_validation(self) -> None:
        report = RunReport.from_json(
            _make_v2_report_json(highlights=[HIGHLIGHT_GIANT_METEOR])
        )
        self.assertEqual(report.schema_version, 2)
        self.assertEqual(report.duration_secs, 1092.0)
        assert report.metrics is not None
        self.assertEqual(report.metrics.energy_spent, 240)
        self.assertEqual(report.metrics.energy_remaining, 80)
        self.assertEqual(report.tasks[0].status, RunTaskStatus.SUCCEEDED)
        self.assertEqual(format_duration_cn(1092.0), "18分12秒")

        details = "\n".join(report.to_notification_details())
        self.assertIn("朝夕心愿 500/500", details)
        self.assertIn("剩余 80", details)
        self.assertIn("噗灵 +120,000", details)
        self.assertIn("18分12秒", details)
        self.assertIn("完成 1 / 失败 1", details)

        merged = build_history_data(
            instance_name="全套日常",
            final_status="完成",
            report=report,
            started_at=FIXED_START,
            finished_at=FIXED_END,
            attempts=1,
            screenshots_count=0,
        )
        self.assertIn("maanikki_run", merged)
        self.assertEqual(merged["bling_gained"], {"kind": "counter", "value": 120000})
        self.assertEqual(merged["xinghai_score"], {"kind": "snapshot", "value": 500})

        bad_payload = json.loads(_make_v2_report_json().decode("utf-8"))
        bad_payload["metrics"]["energy_spent"] = True
        with self.assertRaises(ContractError):
            RunReport.from_json(json.dumps(bad_payload))

        missing_tasks = json.loads(_make_v2_report_json().decode("utf-8"))
        del missing_tasks["tasks"]
        with self.assertRaises(ContractError):
            RunReport.from_json(json.dumps(missing_tasks))

        neg_duration = json.loads(_make_v2_report_json().decode("utf-8"))
        neg_duration["duration_secs"] = -5
        with self.assertRaises(ContractError):
            RunReport.from_json(json.dumps(neg_duration))

    def test_cross_account_aggregation_header(self) -> None:
        r1 = RunReport.from_json(
            _make_v2_report_json(energy_spent=200, bling_gained=100000)
        )
        r2 = RunReport.from_json(
            _make_v2_report_json(
                energy_spent=160,
                bling_gained=80000,
                highlights=[HIGHLIGHT_GIANT_METEOR],
            )
        )
        u1 = TaskUserItem(info={"name": "大号", "status": "完成"})
        u2 = TaskUserItem(info={"name": "小号", "status": "完成"})
        _title, result_text, task_report, _imgs = build_proxy_result_report(
            script_name="MaaNikki",
            started_at=FIXED_START,
            finished_at=FIXED_END,
            users=(u1, u2),
            cancelled=False,
            user_summaries={u1.uid: "完成", u2.uid: "完成"},
            user_details={},
            user_screenshots={},
            user_reports={u1.uid: r1, u2.uid: r2},
            update_summary="已更新至 0.10.3",
        )
        self.assertIn("已更新至 0.10.3", result_text)
        self.assertIn("耗体 360", result_text)
        self.assertIn("噗灵 +180,000", result_text)
        self.assertIn("巨型陨星 1 次", result_text)
        self.assertIsNotNone(task_report.summary_title)


if __name__ == "__main__":
    unittest.main()
