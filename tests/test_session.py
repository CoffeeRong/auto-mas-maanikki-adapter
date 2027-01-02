"""L1 MaaNikkiSession、实例枚举与安装校验单元测试（零真实睡眠）。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from _fakes import (
    SAMPLE_TOKEN,
    FakeClock,
    FakeProcessManager,
    install_auto_mas_core_stub,
    make_control_json,
    make_http_client,
    make_report_json,
)

install_auto_mas_core_stub()

from auto_mas_core.utils import ProcessResult

from maanikki_adapter.contract import RunOutcome
from maanikki_adapter.session import (
    MaaNikkiSession,
    SessionConfig,
    SessionError,
    build_hook_command,
    check_installation_hints,
    collect_diagnostic_images,
    list_instances,
    run_hook_script,
    validate_installation,
)


class TestSession(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.exe_path = self.root / "MaaNikki.exe"
        self.exe_path.write_bytes(b"stub")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _session_cfg(self, *, elevated: bool = False, stall: float = 10.0) -> SessionConfig:
        return SessionConfig(
            exe_path=self.exe_path,
            instance_name="全套日常",
            control_path=self.root / "run" / "control.json",
            report_path=self.root / "run" / "report.json",
            elevated=elevated,
            kill_on_cancel=True,
            poll_interval_seconds=1.0,
            startup_control_timeout_seconds=10.0,
            run_timeout_seconds=30.0,
            stall_timeout_seconds=stall,
            graceful_stop_timeout_seconds=5.0,
        )

    def test_validate_installation_rejects_missing_and_traversal(self) -> None:
        self.assertEqual(
            validate_installation(install_dir=self.root, exe_name="MaaNikki.exe"),
            self.exe_path,
        )
        with self.assertRaises(SessionError):
            validate_installation(install_dir=self.root, exe_name="../evil.exe")
        with self.assertRaises(SessionError):
            validate_installation(install_dir=self.root / "missing")

    async def test_list_instances_parses_json_array_and_cleans_up(self) -> None:
        manager = FakeProcessManager(stdout='["日常","周本"]'.encode("utf-8"), returncode=0)
        names = await list_instances(
            exe_path=self.exe_path,
            process_manager_factory=lambda: manager,
        )
        self.assertEqual(names, ("日常", "周本"))
        self.assertEqual(manager.opened_calls[0][1], ("--list-instances",))
        self.assertTrue(manager.killed or manager.cleared)

    async def test_list_instances_rejects_nonzero_exit_and_bad_json(self) -> None:
        fail_mgr = FakeProcessManager(stderr=b"boom", returncode=1)
        with self.assertRaises(SessionError):
            await list_instances(
                exe_path=self.exe_path,
                process_manager_factory=lambda: fail_mgr,
            )
        bad_mgr = FakeProcessManager(stdout=b"{corrupt", returncode=0)
        with self.assertRaises(SessionError):
            await list_instances(
                exe_path=self.exe_path,
                process_manager_factory=lambda: bad_mgr,
            )

    async def test_list_instances_gives_upgrade_hint_on_legacy_cli(self) -> None:
        legacy_mgr = FakeProcessManager(
            stderr=b"error: unrecognized arguments: --list-instances",
            returncode=2,
        )
        with self.assertRaises(SessionError) as ctx:
            await list_instances(
                exe_path=self.exe_path,
                process_manager_factory=lambda: legacy_mgr,
            )
        message = str(ctx.exception)
        self.assertIn("--list-instances", message)
        self.assertIn("最新版 MaaNikki", message)
        self.assertIn("升级", message)

    def test_installation_hints_and_diagnostic_image_collection(self) -> None:
        hints = check_installation_hints(install_dir=self.root)
        self.assertEqual(len(hints), 1)
        self.assertIn("interface.json", hints[0])
        (self.root / "interface.json").write_text("{}", encoding="utf-8")
        self.assertEqual(check_installation_hints(install_dir=self.root), ())

        diag = self.root / "debug" / "on_error"
        diag.mkdir(parents=True)
        for idx in range(1, 6):
            shot = diag / f"err_{idx}.png"
            shot.write_bytes(b"pngdata" + str(idx).encode("ascii"))
            os.utime(shot, (1000 + idx, 1000 + idx))
        (diag / "empty.png").write_bytes(b"")
        (diag / "huge.png").write_bytes(b"x" * 200)
        (diag / "note.txt").write_text("ignored", encoding="utf-8")

        images = collect_diagnostic_images(
            diagnostics_dir="debug/on_error",
            install_dir=self.root,
            image_id_prefix="mn-test",
            limit=3,
            max_bytes=100,
        )
        self.assertEqual(len(images), 3)
        self.assertEqual(
            [item.source_path.name for item in images],
            ["err_3.png", "err_4.png", "err_5.png"],
        )
        self.assertTrue(all(item.mime_type == "image/png" for item in images))
        self.assertEqual(len({item.image_id for item in images}), 3)
        self.assertEqual(
            collect_diagnostic_images(
                diagnostics_dir="debug/missing",
                install_dir=self.root,
                image_id_prefix="mn-test",
            ),
            (),
        )

    async def test_hook_command_builder_and_runner(self) -> None:
        py_script = self.root / "hook.py"
        py_script.write_text("print('ok')\n", encoding="utf-8")
        self.assertEqual(build_hook_command(py_script), [sys.executable, str(py_script)])
        bat_script = self.root / "hook.bat"
        bat_script.write_text("@echo off\n", encoding="utf-8")
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(build_hook_command(bat_script), ["cmd.exe", "/c", str(bat_script)])
        with mock.patch.object(sys, "platform", "linux"):
            with self.assertRaises(SessionError):
                build_hook_command(bat_script)
        bad_script = self.root / "hook.xyz"
        bad_script.write_text("?", encoding="utf-8")
        with self.assertRaises(SessionError):
            build_hook_command(bad_script)

        clock = FakeClock()

        async def ok_runner(*_args, **_kwargs) -> ProcessResult:
            clock.value += 2.5
            return ProcessResult(stdout="\x1b[32mhello\x1b[0m", stderr="warn", returncode=0)

        ok = await run_hook_script(
            script_path=py_script,
            label="任务前脚本",
            clock=clock,
            process_runner=ok_runner,
        )
        self.assertEqual(ok.status, "success")
        self.assertEqual(ok.stdout, "hello")
        self.assertEqual(ok.stderr, "warn")
        self.assertAlmostEqual(ok.elapsed_seconds, 2.5)

        async def timeout_runner(*_args, **_kwargs) -> ProcessResult:
            raise TimeoutError

        timed_out = await run_hook_script(
            script_path=py_script,
            label="任务前脚本",
            clock=clock,
            process_runner=timeout_runner,
        )
        self.assertEqual(timed_out.status, "timeout")

        async def cancel_runner(*_args, **_kwargs) -> ProcessResult:
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await run_hook_script(
                script_path=py_script,
                label="任务前脚本",
                clock=clock,
                process_runner=cancel_runner,
            )

        missing = await run_hook_script(
            script_path=self.root / "nope.py",
            label="任务前脚本",
            clock=clock,
            process_runner=ok_runner,
        )
        self.assertEqual(missing.status, "failed")
        self.assertIn("不存在", missing.message)

    async def test_run_polls_state_logs_rebinds_elevated_pid_and_reads_report(self) -> None:
        clock = FakeClock()
        cfg = self._session_cfg(elevated=True)
        seen_logs: list[str] = []
        poll_count = 0

        def on_open(_path: Path, _args: tuple[str, ...]) -> None:
            cfg.control_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.control_path.write_text(make_control_json(pid=7788), encoding="utf-8")

        manager = FakeProcessManager(
            running_sequence=[True, True, False],
            returncode=0,
            on_open=on_open,
            initial_pid=1000,
        )

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal poll_count
            if request.headers.get("X-Stop-Token") != SAMPLE_TOKEN:
                return httpx.Response(403, json={"error": "invalid stop token"})
            if request.url.path == "/api/maa/state":
                poll_count += 1
                return httpx.Response(
                    200,
                    json={
                        "instances": {
                            "inst-1": {
                                "is_running": True,
                                "connected": True,
                                "resource_loaded": True,
                                "tasker_inited": True,
                                "task_run_state": {"step": poll_count},
                            }
                        }
                    },
                )
            if request.url.path == "/api/logs":
                cfg.report_path.write_text(make_report_json(), encoding="utf-8")
                return httpx.Response(
                    200,
                    json={
                        "inst-1": [
                            {
                                "id": "l1",
                                "timestamp": "04:01",
                                "type": "info",
                                "message": "开始日常",
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        async def on_logs(entries) -> None:
            seen_logs.extend(entry.message for entry in entries)

        session = MaaNikkiSession(
            cfg,
            on_logs=on_logs,
            clock=clock,
            sleep=clock.sleep,
            process_manager_factory=lambda: manager,
            http_client_factory=lambda: make_http_client(handler),
        )
        result = await session.run()
        self.assertIsNotNone(result.report)
        assert result.report is not None
        self.assertIs(result.report.outcome, RunOutcome.SUCCEEDED)
        self.assertEqual(seen_logs, ["开始日常"])
        self.assertEqual(manager.main_pid, 7788)
        self.assertFalse(cfg.control_path.exists())
        self.assertTrue(manager.cleared)

    async def test_stall_watchdog_triggers_tokenized_stop(self) -> None:
        clock = FakeClock()
        cfg = self._session_cfg(stall=3.0)
        stop_headers: list[str] = []

        def on_open(_path: Path, _args: tuple[str, ...]) -> None:
            cfg.control_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.control_path.write_text(make_control_json(), encoding="utf-8")

        manager = FakeProcessManager(on_open=on_open)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.headers.get("X-Stop-Token") != SAMPLE_TOKEN:
                return httpx.Response(403, json={"error": "invalid stop token"})
            if request.url.path == "/api/system/stop-and-quit":
                stop_headers.append(request.headers.get("X-Stop-Token", ""))
                cfg.report_path.write_text(
                    make_report_json(outcome="cancelled", exit_code=130, message="停机"),
                    encoding="utf-8",
                )
                manager.mark_exited(returncode=130)
                return httpx.Response(202, json={"ok": True})
            if request.url.path == "/api/maa/state":
                return httpx.Response(
                    200,
                    json={
                        "instances": {
                            "inst-1": {
                                "is_running": True,
                                "connected": True,
                                "resource_loaded": True,
                                "tasker_inited": True,
                                "task_run_state": {"step": 0},
                            }
                        }
                    },
                )
            return httpx.Response(200, json={"inst-1": []})

        session = MaaNikkiSession(
            cfg,
            clock=clock,
            sleep=clock.sleep,
            process_manager_factory=lambda: manager,
            http_client_factory=lambda: make_http_client(handler),
        )
        result = await session.run()
        self.assertEqual(stop_headers, [SAMPLE_TOKEN])
        self.assertTrue(result.stop_requested)
        self.assertEqual(result.failure_kind, "stall")
        self.assertIsNotNone(result.report)

    async def test_missing_or_corrupt_report_fails_loudly_without_guessing(self) -> None:
        clock = FakeClock()
        cfg = self._session_cfg()
        manager = FakeProcessManager(running_sequence=[False], returncode=1)
        session = MaaNikkiSession(
            cfg,
            clock=clock,
            sleep=clock.sleep,
            process_manager_factory=lambda: manager,
            http_client_factory=lambda: make_http_client(lambda _: httpx.Response(404)),
        )
        missing = await session.run()
        self.assertIsNone(missing.report)
        self.assertEqual(missing.failure_kind, "missing_report")
        self.assertIn("--run-report", missing.failure_reason or "")

        def write_corrupt(_path: Path, _args: tuple[str, ...]) -> None:
            cfg.report_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.report_path.write_text("{bad json", encoding="utf-8")

        manager2 = FakeProcessManager(
            running_sequence=[False],
            returncode=0,
            on_open=write_corrupt,
        )
        session2 = MaaNikkiSession(
            cfg,
            clock=clock,
            sleep=clock.sleep,
            process_manager_factory=lambda: manager2,
            http_client_factory=lambda: make_http_client(lambda _: httpx.Response(404)),
        )
        corrupt = await session2.run()
        self.assertIsNone(corrupt.report)
        self.assertEqual(corrupt.failure_kind, "corrupt_report")
        self.assertIn("损坏", corrupt.failure_reason or "")

    async def test_early_exit_with_restart_report_skips_control_timeout(self) -> None:
        clock = FakeClock()
        cfg = self._session_cfg()

        def on_open(_path: Path, _args: tuple[str, ...]) -> None:
            cfg.report_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.report_path.write_text(
                make_report_json(outcome="restart_required", exit_code=10, message="需要重启"),
                encoding="utf-8",
            )

        manager = FakeProcessManager(running_sequence=[False], returncode=10, on_open=on_open)
        session = MaaNikkiSession(
            cfg,
            clock=clock,
            sleep=clock.sleep,
            process_manager_factory=lambda: manager,
            http_client_factory=lambda: make_http_client(lambda _: httpx.Response(404)),
        )
        result = await session.run()
        self.assertIsNotNone(result.report)
        assert result.report is not None
        self.assertIs(result.report.outcome, RunOutcome.RESTART_REQUIRED)
        self.assertEqual(clock.sleeps, [])

    async def test_cancel_stops_session_before_propagating(self) -> None:
        clock = FakeClock()
        cfg = self._session_cfg()
        stop_called = asyncio.Event()
        entered_poll = asyncio.Event()

        def on_open(_path: Path, _args: tuple[str, ...]) -> None:
            cfg.control_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.control_path.write_text(make_control_json(), encoding="utf-8")

        manager = FakeProcessManager(on_open=on_open)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.headers.get("X-Stop-Token") != SAMPLE_TOKEN:
                return httpx.Response(403, json={"error": "invalid stop token"})
            if request.url.path == "/api/system/stop-and-quit":
                stop_called.set()
                manager.mark_exited(returncode=130)
                return httpx.Response(202, json={"ok": True})
            return httpx.Response(200, json={"instances": {}} if "state" in request.url.path else {})

        async def blocking_sleep(_seconds: float) -> None:
            entered_poll.set()
            await asyncio.Event().wait()

        session = MaaNikkiSession(
            cfg,
            clock=clock,
            sleep=blocking_sleep,
            process_manager_factory=lambda: manager,
            http_client_factory=lambda: make_http_client(handler),
        )
        task = asyncio.create_task(session.run())
        await entered_poll.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stop_called.is_set())
        self.assertFalse(cfg.control_path.exists())

    def test_collect_diagnostic_images_auto_compresses_oversized_png_to_jpeg(self) -> None:
        from PIL import Image

        from maanikki_adapter.session import collect_diagnostic_images

        diag_dir = self.root / "debug" / "on_error"
        diag_dir.mkdir(parents=True, exist_ok=True)
        big_png = diag_dir / "uhd_error.png"
        # 生成带渐变的 2560x1440 RGBA PNG，再用较小 max_bytes 触发压缩路径
        img = Image.new("RGBA", (2560, 1440), (40, 80, 120, 255))
        pixels = img.load()
        assert pixels is not None
        for y in range(0, 1440, 4):
            for x in range(0, 2560, 4):
                pixels[x, y] = ((x * 7) % 256, (y * 11) % 256, ((x + y) * 5) % 256, 255)
        img.save(big_png, format="PNG")
        orig_size = big_png.stat().st_size
        self.assertGreater(orig_size, 120_000)

        results = collect_diagnostic_images(
            diagnostics_dir="debug/on_error",
            install_dir=self.root,
            image_id_prefix="mn-uhd",
            max_bytes=120_000,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].mime_type, "image/jpeg")
        self.assertLessEqual(len(results[0].data), 120_000)
        self.assertTrue(results[0].data.startswith(b"\xff\xd8\xff"))


if __name__ == "__main__":
    unittest.main()
