import unittest
from unittest import mock

import app_lifecycle


class InstanceSelectionTest(unittest.TestCase):

    def test_own_process_and_launcher_are_skipped(self):
        entries = [
            (100, 99, "DeepSeekMonitor-1.0.7.exe"),
            (99, 50, "DeepSeekMonitor-1.0.7.exe"),
            (77, 76, "DeepSeekMonitor-1.0.6.exe"),
            (76, 50, "DeepSeekMonitor-1.0.6.exe"),
        ]
        self.assertEqual(
            app_lifecycle.select_instances(entries, 100),
            [(77, "DeepSeekMonitor-1.0.6.exe")])

    def test_launcher_without_child_is_reported(self):
        entries = [(80, 50, "DeepSeekMonitor-1.0.6.exe")]
        self.assertEqual(
            app_lifecycle.select_instances(entries, 100),
            [(80, "DeepSeekMonitor-1.0.6.exe")])

    def test_unrelated_images_are_ignored(self):
        entries = [
            (10, 1, "msedgewebview2.exe"),
            (11, 1, "python.exe"),
        ]
        self.assertEqual(app_lifecycle.select_instances(entries, 100), [])

    def test_pid_case_insensitive_name_match(self):
        entries = [(90, 50, "deepseekmonitor.exe")]
        self.assertEqual(
            app_lifecycle.select_instances(entries, 100),
            [(90, "deepseekmonitor.exe")])


class VersionCompareTest(unittest.TestCase):

    def test_version_key_reads_the_file_name(self):
        self.assertEqual(
            app_lifecycle.version_key(r"D:\dist\DeepSeekMonitor-1.0.7.exe"),
            (1, 0, 7))
        self.assertEqual(
            app_lifecycle.version_key("DeepSeekMonitor.exe"), ())

    def test_new_build_replaces_older_one(self):
        self.assertTrue(app_lifecycle.should_replace(
            "DeepSeekMonitor-1.0.6.exe", "DeepSeekMonitor-1.0.7.exe"))

    def test_older_build_keeps_newer_running(self):
        self.assertFalse(app_lifecycle.should_replace(
            "DeepSeekMonitor-1.0.8.exe", "DeepSeekMonitor-1.0.7.exe"))

    def test_same_or_unknown_version_takes_over(self):
        self.assertTrue(app_lifecycle.should_replace(
            "DeepSeekMonitor-1.0.7.exe", "DeepSeekMonitor-1.0.7.exe"))
        self.assertTrue(app_lifecycle.should_replace(
            "DeepSeekMonitor.exe", "DeepSeekMonitor-1.0.7.exe"))


class TakeOverTest(unittest.TestCase):

    def _take_over(self, running, own_exe="DeepSeekMonitor-1.0.7.exe"):
        terminate = mock.patch.object(
            app_lifecycle, "terminate_process", return_value=True)
        with mock.patch.object(app_lifecycle, "other_instances",
                               return_value=running), terminate as stopper:
            result = app_lifecycle.take_over(own_exe=own_exe)
        return result, stopper

    def test_closes_running_older_build(self):
        running = [(111, "DeepSeekMonitor-1.0.6.exe"),
                   (222, "DeepSeekMonitor-1.0.6.exe")]
        result, stopper = self._take_over(running)
        self.assertTrue(result)
        self.assertEqual(
            [call.args[0] for call in stopper.call_args_list], [111, 222])

    def test_keeps_running_newer_build(self):
        result, stopper = self._take_over(
            [(333, "DeepSeekMonitor-1.0.8.exe")])
        self.assertFalse(result)
        stopper.assert_not_called()

    def test_no_other_instance_takes_session(self):
        result, stopper = self._take_over([])
        self.assertTrue(result)
        stopper.assert_not_called()


if __name__ == "__main__":
    unittest.main()
