import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import switcher as s
import transaction_log as log

class TestSwitcher(unittest.TestCase):
    def test_relative_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"config.js").touch()
            self.assertEqual(s.checked_path(root,"config.js"),root/"config.js")
            for path in ("../config.js","/etc/passwd","config.js\nINJECT=x"):
                with self.assertRaises(s.SwitchError):
                    s.checked_path(root,path)

    def test_trusted_symlink_target(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            root=base/"MagicMirror"
            trusted=base/"magicmirror-config"
            root.mkdir()
            trusted.mkdir()
            (trusted/"config.js").touch()
            (root/"config.js").symlink_to(trusted/"config.js")
            with self.assertRaises(s.SwitchError):
                s.checked_path(root,"config.js")
            self.assertEqual(s.checked_path(root,"config.js",[trusted]),trusted/"config.js")
            (base/"other.js").touch()
            (root/"other.js").symlink_to(base/"other.js")
            with self.assertRaises(s.SwitchError):
                s.checked_path(root,"other.js",[trusted])

    def test_dropin_environmentfile_unquoted(self):
        with patch.object(s,"ENV",Path("/home/test/.config/mm-configswitcher/active.env")):
            self.assertEqual(s.dropin_text(),"[Service]\nEnvironmentFile=/home/test/.config/mm-configswitcher/active.env\n")
            self.assertNotEqual(s.dropin_text(),s.legacy_dropin_text())

    def test_running_profile_environment(self):
        p={"config":"config/sm.js","css":"config/sm.css"}
        env={"MM_SWITCHER_PROFILE":"sm","MM_CONFIG_FILE":"config/sm.js","MM_CUSTOMCSS_FILE":"config/sm.css"}
        with patch.object(s,"process_profile_env",return_value=env):
            self.assertTrue(s.profile_environment_matches("123","sm",p))
            self.assertFalse(s.profile_environment_matches("123","dojo",p))
        with patch.object(s,"process_profile_env",return_value={}):
            self.assertFalse(s.profile_environment_matches("123","sm",p))

    def test_environment(self):
        self.assertEqual(s.profile_env("dojo",{"config":"config/config.js","css":None}),
                         "MM_SWITCHER_PROFILE=dojo\nMM_CONFIG_FILE=config/config.js\n")
        self.assertIn("MM_CUSTOMCSS_FILE=config/sm.css",s.profile_env("sm",{"config":"config/sm.js","css":"config/sm.css"}))

    def test_atomic(self):
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/"active.env"
            s.atomic(target,"one")
            s.atomic(target,"two")
            self.assertEqual(target.read_text(),"two")
            self.assertEqual(target.stat().st_mode & 0o777,0o600)

    def test_switch_and_rollback(self):
        profiles={"dojo":{"config":"config/config.js"},"sm":{"config":"config/sm.js"}}
        cfg={"profiles":profiles}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.multiple(s,STATE=root,ENV=root/"active.env",PENDING=root/"pending.json"), \
                 patch.object(s,"settings",return_value=cfg), \
                 patch.object(s,"assert_installed"), \
                 patch.object(s,"validate",side_effect=lambda c,n:profiles[n]), \
                 patch.object(s,"restart",side_effect=[s.SwitchError("test failure"),None]):
                s.atomic(s.ENV,s.profile_env("dojo",profiles["dojo"]))
                with self.assertRaisesRegex(s.SwitchError,"previous profile restored"):
                    s.activate("sm")
                self.assertEqual(s.selected(),"dojo")
                self.assertFalse(s.PENDING.exists())

    def test_successful_switch(self):
        profiles={"dojo":{"config":"config/config.js"},"sm":{"config":"config/sm.js"}}
        cfg={"profiles":profiles}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.multiple(s,STATE=root,ENV=root/"active.env",PENDING=root/"pending.json"), \
                 patch.object(s,"settings",return_value=cfg), \
                 patch.object(s,"assert_installed"), \
                 patch.object(s,"validate",side_effect=lambda c,n:profiles[n]), \
                 patch.object(s,"restart"):
                s.atomic(s.ENV,s.profile_env("dojo",profiles["dojo"]))
                self.assertEqual(s.activate("sm"),"sm")
                self.assertEqual(s.selected(),"sm")
                self.assertFalse(s.PENDING.exists())

    def test_recover_retains_healthy_selected_profile(self):
        profiles={"dojo":{"config":"config/config.js"},"sm":{"config":"config/sm.js"}}
        cfg={"profiles":profiles}
        for name in ("dojo","sm"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                root=Path(d)
                with patch.multiple(s,STATE=root,ENV=root/"active.env",PENDING=root/"pending.json"), \
                     patch.object(s,"validate",side_effect=lambda c,n:profiles[n]), \
                     patch.object(s,"service_state",return_value={"ActiveState":"active"}), \
                     patch.object(s,"wait_ready",return_value=True), patch.object(s,"restart") as restart:
                    s.atomic(s.ENV,s.profile_env(name,profiles[name]))
                    s.put_json(s.PENDING,{"previous":"dojo","target":"sm"})
                    self.assertIn("healthy profile retained",s.recover(cfg))
                    restart.assert_not_called()
                    self.assertEqual(s.selected(),name)
                    self.assertFalse(s.PENDING.exists())

    def test_recover_unhealthy_target_rolls_back(self):
        profiles={"dojo":{"config":"config/config.js"},"sm":{"config":"config/sm.js"}}
        cfg={"profiles":profiles}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.multiple(s,STATE=root,ENV=root/"active.env",PENDING=root/"pending.json"), \
                 patch.object(s,"validate",side_effect=lambda c,n:profiles[n]), \
                 patch.object(s,"service_state",return_value={"ActiveState":"active"}), \
                 patch.object(s,"wait_ready",return_value=False), patch.object(s,"restart") as restart:
                s.atomic(s.ENV,s.profile_env("sm",profiles["sm"]))
                s.put_json(s.PENDING,{"previous":"dojo","target":"sm"})
                self.assertIn("Previous profile restored",s.recover(cfg))
                restart.assert_called_once_with(cfg,profiles["dojo"])
                self.assertFalse(s.PENDING.exists())

    def test_recovery_failure_keeps_pending(self):
        profiles={"dojo":{"config":"config/config.js"},"sm":{"config":"config/sm.js"}}
        cfg={"profiles":profiles}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.multiple(s,STATE=root,ENV=root/"active.env",PENDING=root/"pending.json"), \
                 patch.object(s,"validate",side_effect=lambda c,n:profiles[n]), \
                 patch.object(s,"service_state",return_value={"ActiveState":"failed"}), \
                 patch.object(s,"restart",side_effect=s.SwitchError("test failure")):
                s.atomic(s.ENV,s.profile_env("sm",profiles["sm"]))
                s.put_json(s.PENDING,{"previous":"dojo","target":"sm"})
                with self.assertRaises(s.SwitchError):
                    s.recover(cfg)
                self.assertTrue(s.PENDING.exists())

    def test_activate_reconciles_pending_before_new_switch(self):
        profiles={"dojo":{"config":"config/config.js"},"sm":{"config":"config/sm.js"}}
        cfg={"profiles":profiles}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.multiple(s,STATE=root,ENV=root/"active.env",PENDING=root/"pending.json"), \
                 patch.object(s,"settings",return_value=cfg), patch.object(s,"assert_installed"), \
                 patch.object(s,"validate",side_effect=lambda c,n:profiles[n]), \
                 patch.object(s,"service_state",return_value={"ActiveState":"active"}), \
                 patch.object(s,"wait_ready",return_value=True), patch.object(s,"restart") as restart:
                s.atomic(s.ENV,s.profile_env("dojo",profiles["dojo"]))
                s.put_json(s.PENDING,{"previous":"dojo","target":"sm"})
                self.assertEqual(s.activate("sm"),"sm")
                restart.assert_called_once_with(cfg,profiles["sm"])
                self.assertFalse(s.PENDING.exists())

    def test_journal_rotation_and_history(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.object(log,"LIMIT",250), log.transaction("a"*32):
                for i in range(8):
                    log.emit(root,"test",index=i)
            self.assertTrue((root/"transactions.jsonl.1").exists())
            records=log.history(root,2)
            self.assertEqual([r["index"] for r in records],[6,7])
            self.assertEqual(records[-1]["transaction"],"a"*32)
            for name in ("transactions.jsonl","transactions.jsonl.1"):
                self.assertLessEqual((root/name).stat().st_size,250)
                self.assertEqual((root/name).stat().st_mode & 0o777,0o600)

    def test_journal_failure_is_nonfatal(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"not-a-directory"
            root.touch()
            log.emit(root,"test")

    def test_health_timeout_diagnosis(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(s,"STATE",Path(d)), patch.object(s,"service_state",return_value={"ActiveState":"active","SubState":"running","MainPID":"12","NRestarts":"0"}), patch.object(s,"profile_environment_matches",return_value=False), patch.object(s,"time") as clock:
                clock.monotonic.side_effect=[0,0,0,2,2]
                self.assertFalse(s.wait_ready({"startup_timeout":1},{}))
            records=log.history(Path(d))
            self.assertEqual(records[-1]["event"],"health_timeout")
            self.assertEqual(records[-1]["reason"],"profile_environment_mismatch")

if __name__=="__main__":
    unittest.main()
