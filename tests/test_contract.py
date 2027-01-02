"""L0 契约模型与严格解析单元测试。"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _fakes import (
    SAMPLE_TOKEN,
    install_auto_mas_core_stub,
    make_control_json,
    make_report_json,
)

install_auto_mas_core_stub()

from maanikki_adapter.contract import (
    EXIT_CODE_TO_OUTCOME,
    HIGHLIGHT_GIANT_METEOR,
    OUTCOME_TO_EXIT_CODE,
    ContractError,
    ControlInfo,
    RunOutcome,
    RunReport,
    build_autostart_args,
    build_list_instances_args,
    detect_unsupported_cli_flag,
    effective_daily_proxy_times,
    format_upgrade_hint,
    game_day_string,
    parse_instance_list,
    parse_logs_delta,
    parse_maa_state,
    sanitize_notification_image_id,
    validate_iso_date_or_empty,
)


class TestContractParsing(unittest.TestCase):
    def test_exit_code_mapping_is_bijective(self) -> None:
        self.assertEqual(OUTCOME_TO_EXIT_CODE[RunOutcome.SUCCEEDED], 0)
        self.assertEqual(OUTCOME_TO_EXIT_CODE[RunOutcome.PARTIAL], 2)
        self.assertEqual(OUTCOME_TO_EXIT_CODE[RunOutcome.FAILED], 1)
        self.assertEqual(OUTCOME_TO_EXIT_CODE[RunOutcome.RESTART_REQUIRED], 10)
        self.assertEqual(OUTCOME_TO_EXIT_CODE[RunOutcome.CANCELLED], 130)
        self.assertEqual(len(EXIT_CODE_TO_OUTCOME), 5)

    def test_control_info_parses_valid_and_builds_loopback_urls(self) -> None:
        info = ControlInfo.from_json(make_control_json(port=18900))
        self.assertEqual(info.base_url, "http://127.0.0.1:18900")
        self.assertEqual(info.stop_url, "http://127.0.0.1:18900/api/system/stop-and-quit")
        self.assertEqual(info.stop_headers(), {"X-Stop-Token": SAMPLE_TOKEN})

    def test_control_info_rejects_bad_token_port_and_bool_pid(self) -> None:
        with self.assertRaises(ContractError):
            ControlInfo.from_json(make_control_json(stop_token="short"))
        with self.assertRaises(ContractError):
            ControlInfo.from_json(make_control_json(port=70000))
        with self.assertRaises(ContractError):
            ControlInfo.from_json(
                '{"schema_version":1,"pid":true,"webserver_port":12701,'
                f'"stop_token":"{SAMPLE_TOKEN}","instance_id":"i","instance_name":"n"}}'
            )

    def test_run_report_parses_highlights_and_failed_tasks(self) -> None:
        report = RunReport.from_json(
            make_report_json(
                outcome="partial",
                exit_code=2,
                highlights=[HIGHLIGHT_GIANT_METEOR],
                failed_tasks=[{"label": "美鸭梨挖掘", "detail": "挖掘位冷却中"}],
                diagnostics_dir="debug/on_error/run1",
            )
        )
        self.assertTrue(report.has_giant_meteor)
        self.assertEqual(report.to_history_status(), "error")
        lines = "\n".join(report.to_log_lines())
        self.assertIn("发现巨型陨星", lines)
        self.assertIn("美鸭梨挖掘", lines)
        self.assertIn("debug/on_error/run1", lines)
        details = report.to_notification_details()
        self.assertEqual(
            details,
            (
                "📋 日常完成",
                "🌟 发现巨型陨星",
                "❌ 未完成：美鸭梨挖掘（挖掘位冷却中）",
            ),
        )

    def test_run_report_rejects_mismatched_exit_code_and_nan(self) -> None:
        with self.assertRaises(ContractError):
            RunReport.from_json(make_report_json(outcome="succeeded", exit_code=1))
        with self.assertRaises(ContractError):
            RunReport.from_json('{"schema_version": NaN}')

    def test_parse_instance_list_rejects_duplicates_and_non_strings(self) -> None:
        self.assertEqual(parse_instance_list('["全套日常", "周本"]'), ("全套日常", "周本"))
        with self.assertRaises(ContractError):
            parse_instance_list('["重名", "重名"]')
        with self.assertRaises(ContractError):
            parse_instance_list("[1, 2]")
        with self.assertRaises(ContractError):
            parse_instance_list('{"instances": []}')

    def test_parse_maa_state_and_logs_delta(self) -> None:
        state = parse_maa_state(
            '{"instances":{"inst-1":{"is_running":true,"connected":true,'
            '"resource_loaded":true,"tasker_inited":true,'
            '"task_run_state":{"overall_status":"Running",'
            '"pending_task_ids":[102,101],'
            '"mappings":{"101":"日常收集","102":"登录签到"},'
            '"statuses":{"登录签到":"succeeded","日常收集":"running","额外奖励":"pending"}}}}}',
            instance_id="inst-1",
        )
        self.assertIsNotNone(state)
        assert state is not None
        self.assertTrue(state.is_running)
        self.assertEqual(state.overall_status, "Running")
        self.assertEqual(
            [(item.order, item.task_id, item.status) for item in state.task_items],
            [
                (1, "登录签到", "succeeded"),
                (2, "日常收集", "running"),
                (3, "额外奖励", "pending"),
            ],
        )

        delta1, seen1 = parse_logs_delta(
            '{"inst-1":[{"id":"1","timestamp":"04:01","type":"info","message":"启动"}]}',
            instance_id="inst-1",
            seen_ids=frozenset(),
        )
        self.assertEqual(len(delta1), 1)
        delta2, seen2 = parse_logs_delta(
            '{"inst-1":['
            '{"id":"1","timestamp":"04:01","type":"info","message":"启动"},'
            '{"id":"2","timestamp":"04:02","type":"info","message":"完成"}'
            "]}",
            instance_id="inst-1",
            seen_ids=seen1,
        )
        self.assertEqual([item.entry_id for item in delta2], ["2"])
        self.assertEqual(seen2, frozenset({"1", "2"}))

    def test_cli_arg_builders(self) -> None:
        args = build_autostart_args(
            instance_name="全套日常",
            control_file=Path("C:/tmp/control.json"),
            run_report=Path("C:/tmp/report.json"),
        )
        self.assertEqual(args[0:4], ("--autostart", "--instance", "全套日常", "--quit-after-run"))
        self.assertIn("--control-file", args)
        self.assertIn("--run-report", args)
        self.assertEqual(build_list_instances_args(), ("--list-instances",))

    def test_game_day_rollover_and_proxy_times_helpers(self) -> None:
        cst = timezone(timedelta(hours=8))
        before_reset = datetime(2026, 12, 26, 3, 59, 59, tzinfo=cst)
        at_reset = datetime(2026, 12, 26, 4, 0, 0, tzinfo=cst)
        self.assertEqual(game_day_string(before_reset), "2026-12-25")
        self.assertEqual(game_day_string(at_reset), "2026-12-26")
        self.assertEqual(
            effective_daily_proxy_times(
                last_proxy_date="2026-12-26", proxy_times=2, current_date="2026-12-26"
            ),
            2,
        )
        self.assertEqual(
            effective_daily_proxy_times(
                last_proxy_date="2026-12-25", proxy_times=2, current_date="2026-12-26"
            ),
            0,
        )
        self.assertEqual(validate_iso_date_or_empty("  "), "")
        self.assertEqual(validate_iso_date_or_empty("2026-12-26"), "2026-12-26")
        with self.assertRaises(ValueError):
            validate_iso_date_or_empty("2026/12/26")

    def test_upgrade_hint_and_image_id_sanitization(self) -> None:
        self.assertTrue(
            detect_unsupported_cli_flag(
                "error: unrecognized arguments: --list-instances",
                flag="--list-instances",
            )
        )
        self.assertTrue(
            detect_unsupported_cli_flag("未知参数 --control-file", flag="--control-file")
        )
        self.assertFalse(detect_unsupported_cli_flag("normal crash", flag="--list-instances"))
        hint = format_upgrade_hint(flag="--list-instances", detail="unknown option")
        self.assertIn("--list-instances", hint)
        self.assertIn("最新版 MaaNikki", hint)
        self.assertIn("unknown option", hint)
        self.assertEqual(sanitize_notification_image_id("__bad id/1.png"), "bad-id-1.png")
        self.assertEqual(sanitize_notification_image_id("中文"), "img-diag")
        self.assertEqual(sanitize_notification_image_id("mn-abc-diag-1"), "mn-abc-diag-1")


if __name__ == "__main__":
    unittest.main()
