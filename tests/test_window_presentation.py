import unittest

from window_presentation import (
    WS_EX_APPWINDOW,
    WS_EX_TOOLWINDOW,
    is_background_launch,
    taskbar_hidden_ex_style,
)


class WindowPresentationTest(unittest.TestCase):

    def test_background_flag_is_exact(self):
        self.assertTrue(is_background_launch(
            ["DeepSeekMonitor.exe", "--background"]))
        self.assertFalse(is_background_launch(
            ["DeepSeekMonitor.exe", "--background-preview"]))

    def test_taskbar_style_uses_toolwindow(self):
        style = taskbar_hidden_ex_style(WS_EX_APPWINDOW)
        self.assertTrue(style & WS_EX_TOOLWINDOW)
        self.assertFalse(style & WS_EX_APPWINDOW)


if __name__ == "__main__":
    unittest.main()
