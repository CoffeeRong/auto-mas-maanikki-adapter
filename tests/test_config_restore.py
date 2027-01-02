"""L2 配置模型与托管级原生配置恢复池单元测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from enum import StrEnum
from pathlib import Path
from unittest import mock

from _fakes import install_auto_mas_core_stub

install_auto_mas_core_stub()

from auto_mas_core import RestoreContext, UiVisibility
from pydantic import ValidationError

from maanikki_adapter.config import DIRECT_MODE, MaaNikkiConfig, MaaNikkiUserConfig
from maanikki_adapter.restore import NATIVE_RESTORE_POOL, resolve_native_config_path


class TestConfigAndRestore(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.install_dir = self.root / "maanikki"
        self.data_dir = self.root / "mas_data"
        self.install_dir.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_user_config_narrows_mode_hides_game_and_computes_tags(self) -> None:
        user = MaaNikkiUserConfig(
            info=MaaNikkiUserConfig.Info(
                mode="直控",
                instance_name="全套日常",
                remained_day=-1,
                notes="主力号",
            )
        )
        self.assertEqual(user.info.mode, DIRECT_MODE)
        self.assertIs(user._hide_game_binding(), UiVisibility.HIDE)
        self.assertIs(user._hide_quick_config(), UiVisibility.HIDE)
        self.assertIs(user._hide_plan_id(), UiVisibility.HIDE)
        self.assertIs(user._hide_config_path(), UiVisibility.HIDE)
        self.assertIs(user._hide_last_proxy_date(), UiVisibility.HIDE)
        self.assertIs(user._hide_proxy_times(), UiVisibility.HIDE)
        self.assertIs(user._script_before_visibility(), UiVisibility.DISABLE)
        self.assertIs(user._script_after_visibility(), UiVisibility.DISABLE)
        user_hooks = MaaNikkiUserConfig(
            info=MaaNikkiUserConfig.Info(
                if_script_before_task=True,
                if_script_after_task=True,
                last_proxy_date="2026-12-26",
                proxy_times=2,
            )
        )
        self.assertIs(user_hooks._script_before_visibility(), UiVisibility.SHOW)
        self.assertIs(user_hooks._script_after_visibility(), UiVisibility.SHOW)
        hook_tags = {tag.text: tag.color for tag in user_hooks.compute_tags()}
        self.assertIn("已跑：2026-12-26（2 次）", hook_tags)
        with self.assertRaises(ValidationError):
            MaaNikkiUserConfig.Info(last_proxy_date="invalid-date")
        tags = {tag.text: tag.color for tag in user.compute_tags()}
        self.assertEqual(tags["实例：全套日常"], "blue")
        self.assertEqual(tags["期限：无限"], "default")
        self.assertEqual(tags["主力号"], "default")

        # 兼容 5.10.0b4+ StrEnum 形态的 UserConfigMode.DIRECT ("native")
        class _CompatMode(StrEnum):
            DIRECT = "native"

        user_from_enum = MaaNikkiUserConfig(
            info=MaaNikkiUserConfig.Info(mode=_CompatMode.DIRECT)
        )
        self.assertEqual(user_from_enum.info.mode, "native")

        with self.assertRaises(ValidationError):
            MaaNikkiUserConfig(info=MaaNikkiUserConfig.Info(mode="shared"))
        with self.assertRaises(ValidationError):
            MaaNikkiUserConfig(info=MaaNikkiUserConfig.Info(mode="脚本"))

        meta = MaaNikkiUserConfig.Info.model_fields["instance_name"].metadata
        select_meta = next((m for m in meta if getattr(m, "option_source", None) == "instances"), None)
        self.assertIsNotNone(select_meta)
        self.assertEqual(dict(getattr(select_meta, "depends_on", ())), {"configUid": "$uid"})

    def test_script_config_hides_game_binding_and_validates_exe_name(self) -> None:
        cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=self.install_dir))
        self.assertEqual(cfg.info.proxy_times_limit, 0)
        self.assertTrue(cfg.info.attach_failure_screenshots)
        self.assertIs(cfg._hide_game_binding(), UiVisibility.HIDE)
        self.assertIs(cfg._inherited_device_visibility(), UiVisibility.HIDE)
        self.assertIs(cfg._failure_replay_visibility(), UiVisibility.HIDE)
        with self.assertRaises(ValidationError):
            MaaNikkiConfig.Info(exe_name="../bad.exe")

    def test_restore_pool_declaration_matches_5_10_0b4(self) -> None:
        self.assertEqual(NATIVE_RESTORE_POOL.key, "native")
        self.assertEqual(NATIVE_RESTORE_POOL.kind, "script")
        self.assertEqual(NATIVE_RESTORE_POOL.editor_scope, "script")
        self.assertEqual(NATIVE_RESTORE_POOL.editor_events, ("enter", "save"))

    async def test_restore_pool_archives_previews_and_atomically_restores(self) -> None:
        (self.install_dir / "interface.json").write_text(
            '// 注释\n{"name": "MaaNikki"}\n',
            encoding="utf-8",
        )
        config_path = self.install_dir / "config" / "mxu-MaaNikki.json"
        config_path.parent.mkdir(parents=True)
        original = {
            "version": "1.0",
            "instances": [{"id": "a", "name": "全套日常"}, {"id": "inst-b"}],
            "settings": {},
        }
        config_path.write_text(json.dumps(original), encoding="utf-8")

        # 构造私有账本文件以确认不会被备份或触碰
        (self.install_dir / "adventure_reports.json").write_text('{"secret":1}', encoding="utf-8")

        script_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=self.install_dir))
        ctx = RestoreContext(
            config=types.SimpleNamespace(data_path=self.data_dir),
            script_config=script_cfg,
            script_id="script-123",
        )

        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(
                resolve_native_config_path(install_dir=self.install_dir),
                config_path,
            )
            assert NATIVE_RESTORE_POOL.files is not None
            assert NATIVE_RESTORE_POOL.backup_root is not None
            assert NATIVE_RESTORE_POOL.preview is not None
            assert NATIVE_RESTORE_POOL.restore is not None

            files = await NATIVE_RESTORE_POOL.files(ctx)
            self.assertEqual(files, {"mxu-MaaNikki.json": config_path})

            backup_root = await NATIVE_RESTORE_POOL.backup_root(ctx)
            assert backup_root is not None
            from auto_mas_core.host.utils_common_config import archive

            saved_dir = archive.archive_files(files, backup_root)
            assert saved_dir is not None
            preview = await NATIVE_RESTORE_POOL.preview(ctx, saved_dir.name)
            self.assertEqual(preview["instance_count"], 2)
            self.assertEqual(preview["config_file"], "mxu-MaaNikki.json")
            self.assertEqual(preview["instance_names"], ["全套日常", "inst-b"])

            # 非 mxu-*.json 文件不得干扰预览
            (saved_dir / "accounts.json").write_text('{"secret":1}', encoding="utf-8")
            preview_filtered = await NATIVE_RESTORE_POOL.preview(ctx, saved_dir.name)
            self.assertEqual(preview_filtered["config_file"], "mxu-MaaNikki.json")

            modified = {"version": "2.0", "instances": [], "settings": {}}
            config_path.write_text(json.dumps(modified), encoding="utf-8")
            await NATIVE_RESTORE_POOL.restore(ctx, saved_dir.name)

            self.assertEqual(json.loads(config_path.read_text(encoding="utf-8")), original)
            self.assertFalse(config_path.with_name(f"{config_path.name}.tmp").exists())

    async def test_restore_pool_raises_loudly_on_corrupt_json(self) -> None:
        (self.install_dir / "interface.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            resolve_native_config_path(install_dir=self.install_dir)

        (self.install_dir / "interface.json").write_text('{"name":"MaaNikki"}', encoding="utf-8")
        config_path = self.install_dir / "config" / "mxu-MaaNikki.json"
        config_path.parent.mkdir(parents=True)
        config_path.write_text("{corrupt", encoding="utf-8")
        script_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=self.install_dir))
        ctx = RestoreContext(
            config=types.SimpleNamespace(data_path=self.data_dir),
            script_config=script_cfg,
            script_id="script-123",
        )
        assert NATIVE_RESTORE_POOL.files is not None
        with mock.patch.object(sys, "platform", "win32"):
            with self.assertRaises(ValueError):
                await NATIVE_RESTORE_POOL.files(ctx)

    async def test_declarative_actions_discover_test_contract_and_reset_proxy(self) -> None:
        from auto_mas_core import PluginError

        from maanikki_adapter.session import discover_installation

        no_iface = self.root / "cand_no_iface"
        no_iface.mkdir()
        (no_iface / "MaaNikki.exe").write_bytes(b"stub")

        with_iface = self.root / "cand_with_iface"
        with_iface.mkdir()
        (with_iface / "MaaNikki.exe").write_bytes(b"stub")
        (with_iface / "interface.json").write_text('{"name":"MaaNikki"}', encoding="utf-8")

        found = discover_installation(search_roots=[no_iface, with_iface])
        self.assertEqual(found, with_iface)

        script_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=with_iface))
        await script_cfg.activate()
        self.assertEqual(script_cfg._disable_last_action_result(), UiVisibility.DISABLE)

        async def fake_list(*, exe_path: Path) -> tuple[str, ...]:
            self.assertEqual(exe_path, with_iface / "MaaNikki.exe")
            return ("全套日常", "周本")

        with mock.patch("maanikki_adapter.config.list_instances", side_effect=fake_list):
            await script_cfg._test_contract()
        self.assertIn("检测到 2 个实例", script_cfg.action.last_action_result)
        self.assertIn("全套日常", script_cfg.action.last_action_result)

        bad_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=self.root / "missing"))
        await bad_cfg.activate()
        with self.assertRaises(PluginError):
            await bad_cfg._test_contract()
        self.assertIn("环境检查失败", bad_cfg.action.last_action_result)

        user_cfg = MaaNikkiUserConfig(
            info=MaaNikkiUserConfig.Info(last_proxy_date="2026-12-26", proxy_times=3)
        )
        await user_cfg.activate()
        await user_cfg._reset_daily_proxy()
        self.assertEqual(user_cfg.info.last_proxy_date, "")
        self.assertEqual(user_cfg.info.proxy_times, 0)

    def test_execution_session_check_and_obs_replay_visibility(self) -> None:
        from auto_mas_core import Plugin

        from maanikki_adapter import PLUGIN
        from maanikki_adapter.plugin import execution_session_check

        self.assertEqual(PLUGIN.wants, ("obs.save_replay",))
        self.assertIs(PLUGIN.decl.execution_session_check, execution_session_check)

        exe_dir = self.root / "exec_ok"
        exe_dir.mkdir()
        (exe_dir / "MaaNikki.exe").write_bytes(b"stub")
        no_exe_dir = self.root / "exec_missing_bin"
        no_exe_dir.mkdir()
        valid_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=exe_dir))
        missing_cfg = MaaNikkiConfig(info=MaaNikkiConfig.Info(install_dir=no_exe_dir))

        ctx_child = types.SimpleNamespace(session=types.SimpleNamespace(kind="child_session"))
        ctx_local = types.SimpleNamespace(session=types.SimpleNamespace(kind="local_user"))
        ctx_main = types.SimpleNamespace(session=types.SimpleNamespace(kind="main"))

        with mock.patch.object(sys, "platform", "win32"):
            probe_ok = execution_session_check(valid_cfg, ctx_child)  # type: ignore[arg-type]
            self.assertTrue(callable(probe_ok))
            assert callable(probe_ok)
            self.assertIsNone(probe_ok())

            probe_local = execution_session_check(valid_cfg, ctx_local)  # type: ignore[arg-type]
            self.assertTrue(callable(probe_local))
            assert callable(probe_local)
            self.assertIsNone(probe_local())

            probe_missing = execution_session_check(missing_cfg, ctx_child)  # type: ignore[arg-type]
            self.assertTrue(callable(probe_missing))
            assert callable(probe_missing)
            self.assertEqual(probe_missing(), "unsupported_config")

            self.assertEqual(
                execution_session_check(valid_cfg, ctx_main),  # type: ignore[arg-type]
                "unsupported_config",
            )

        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(
                execution_session_check(valid_cfg, ctx_child),  # type: ignore[arg-type]
                "unsupported_config",
            )

        with mock.patch.object(Plugin.services, "get", return_value=object()):
            self.assertIs(valid_cfg._failure_replay_visibility(), UiVisibility.SHOW)

    async def test_game_management_discovery_options_and_trigger(self) -> None:
        from uuid import uuid4

        from auto_mas_core import Config, PluginError

        from maanikki_adapter.api import fetch_game_options
        from maanikki_adapter.config import GAME_DISCOVERY_AUTO

        games_root = self.root / "custom_games"
        nikki_dir = games_root / "InfinityNikkiBili Launcher"
        nikki_dir.mkdir(parents=True)
        launcher = nikki_dir / "launcher.exe"
        launcher.write_bytes(b"stub")

        maanikki_dir = games_root / "MaaNikki"
        maanikki_dir.mkdir()
        (maanikki_dir / "MaaNikki.exe").write_bytes(b"stub")
        (maanikki_dir / "interface.json").write_text('{"name":"MaaNikki"}', encoding="utf-8")

        direct_dir = self.root / "direct_mn"
        direct_dir.mkdir()
        direct_exe = direct_dir / "MaaNikki.exe"
        direct_exe.write_bytes(b"stub")

        empty_dir = self.root / "other_game"
        empty_dir.mkdir()
        empty_exe = empty_dir / "other.exe"
        empty_exe.write_bytes(b"stub")

        uid_sibling = uuid4()
        uid_direct = uuid4()
        uid_empty = uuid4()
        fake_games = {
            uid_sibling: types.SimpleNamespace(
                info=types.SimpleNamespace(name="无限暖暖", path=launcher)
            ),
            uid_direct: types.SimpleNamespace(
                info=types.SimpleNamespace(name="MaaNikki 直录", path=direct_exe)
            ),
            uid_empty: types.SimpleNamespace(
                info=types.SimpleNamespace(name="其他游戏", path=empty_exe)
            ),
        }

        out = await fetch_game_options(game_registry=fake_games)
        self.assertEqual(out.data[0].value, GAME_DISCOVERY_AUTO)
        values = [item.value for item in out.data]
        self.assertIn(str(uid_sibling), values)
        self.assertIn(str(uid_direct), values)
        sibling_item = next(i for i in out.data if i.value == str(uid_sibling))
        self.assertIn("无限暖暖", sibling_item.label)

        # 1. Select sibling game entry -> resolves sibling MaaNikki directory
        cfg_sibling = MaaNikkiConfig()
        await cfg_sibling.activate()
        cfg_sibling.action.discover_game_id = str(uid_sibling)
        await cfg_sibling.commit()
        with mock.patch.object(Config, "GameConfig", fake_games):
            await cfg_sibling._discover_install()
        self.assertEqual(cfg_sibling.info.install_dir, maanikki_dir)
        self.assertIn("无限暖暖", cfg_sibling.action.last_action_result)

        # 2. Select direct MaaNikki game entry -> resolves its own parent directory
        cfg_direct = MaaNikkiConfig()
        await cfg_direct.activate()
        cfg_direct.action.discover_game_id = str(uid_direct)
        await cfg_direct.commit()
        with mock.patch.object(Config, "GameConfig", fake_games):
            await cfg_direct._discover_install()
        self.assertEqual(cfg_direct.info.install_dir, direct_dir)
        self.assertIn("MaaNikki 直录", cfg_direct.action.last_action_result)

        # 3. Select unrelated game entry -> raises PluginError loudly
        cfg_empty = MaaNikkiConfig()
        await cfg_empty.activate()
        cfg_empty.action.discover_game_id = str(uid_empty)
        await cfg_empty.commit()
        with mock.patch.object(Config, "GameConfig", fake_games):
            with self.assertRaises(PluginError):
                await cfg_empty._discover_install()
        self.assertIn("其他游戏", cfg_empty.action.last_action_result)

        # 4. Auto mode ("-") picks up MaaNikki via MAS Game Management fallback roots
        cfg_auto = MaaNikkiConfig()
        await cfg_auto.activate()
        with (
            mock.patch.object(Config, "GameConfig", fake_games),
            mock.patch(
                "maanikki_adapter.session._default_discovery_candidates",
                return_value=(),
            ),
        ):
            await cfg_auto._discover_install()
        self.assertEqual(cfg_auto.info.install_dir, maanikki_dir)


if __name__ == "__main__":
    unittest.main()
