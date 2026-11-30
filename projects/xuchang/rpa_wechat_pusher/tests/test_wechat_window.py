from __future__ import annotations

import unittest

from wechat_window import (
    WindowInfo,
    find_and_restore_personal_wechat_main,
    is_personal_wechat_main,
    select_personal_wechat_main,
)


def make_window(
    hwnd: int,
    *,
    process: str = "Weixin.exe",
    title: str = "微信",
    class_name: str = "Qt51514QWindowIcon",
    visible: bool = True,
    iconic: bool = False,
    rect=(0, 0, 1100, 700),
) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        pid=1000 + hwnd,
        process_name=process,
        title=title,
        class_name=class_name,
        visible=visible,
        iconic=iconic,
        rect=rect,
    )


class FakeWindowApi:
    def __init__(
        self,
        windows: list[WindowInfo],
        restore_works: bool = True,
        work_area=(0, 0, 1920, 1040),
        resize_works: bool = True,
    ):
        self.windows = {window.hwnd: window for window in windows}
        self.restore_works = restore_works
        self.work_area_rect = work_area
        self.resize_works = resize_works
        self.restored: list[int] = []
        self.resized: list[tuple[int, int, int, int, int]] = []

    def list_windows(self) -> list[WindowInfo]:
        return list(self.windows.values())

    def work_area(self):
        return self.work_area_rect

    def resize_window(self, hwnd: int, left: int, top: int, width: int, height: int):
        self.resized.append((hwnd, left, top, width, height))
        if not self.resize_works:
            return False
        old = self.windows[hwnd]
        self.windows[hwnd] = WindowInfo(
            hwnd=old.hwnd,
            pid=old.pid,
            process_name=old.process_name,
            title=old.title,
            class_name=old.class_name,
            visible=True,
            iconic=False,
            rect=(left, top, left + width, top + height),
        )
        return True

    def restore_window(self, hwnd: int) -> None:
        self.restored.append(hwnd)
        if not self.restore_works:
            return
        old = self.windows[hwnd]
        self.windows[hwnd] = WindowInfo(
            hwnd=old.hwnd,
            pid=old.pid,
            process_name=old.process_name,
            title=old.title,
            class_name=old.class_name,
            visible=True,
            iconic=False,
            rect=(0, 0, 1100, 700) if old.iconic else old.rect,
        )


class WindowIdentityTests(unittest.TestCase):
    def test_personal_wechat_main_accepted(self):
        self.assertTrue(is_personal_wechat_main(make_window(1)))

    def test_wecom_excluded_by_process_even_though_title_contains_wechat(self):
        enterprise = make_window(2, process="WXWork.exe", title="企业微信")
        self.assertFalse(is_personal_wechat_main(enterprise))
        self.assertIsNone(select_personal_wechat_main([enterprise]))

    def test_wecom_title_defensively_excluded_even_with_wrong_process(self):
        enterprise = make_window(3, process="Weixin.exe", title="企业微信")
        self.assertFalse(is_personal_wechat_main(enterprise))

    def test_small_or_unrelated_weixin_windows_rejected(self):
        small = make_window(4, title="Weixin", rect=(0, 0, 260, 180))
        unrelated = make_window(5, title="图片查看器")
        self.assertFalse(is_personal_wechat_main(small))
        self.assertFalse(is_personal_wechat_main(unrelated))

    def test_minimized_main_is_restorable_but_not_usable_before_restore(self):
        minimized = make_window(
            6, iconic=True, rect=(-16000, -16000, -15843, -15975)
        )
        self.assertTrue(is_personal_wechat_main(minimized))
        self.assertIsNone(select_personal_wechat_main([minimized]))
        self.assertEqual(
            select_personal_wechat_main([minimized], visible_only=False).hwnd,
            minimized.hwnd,
        )

    def test_preferred_visible_window_is_retained(self):
        current = make_window(10, rect=(0, 0, 1000, 700))
        larger = make_window(11, rect=(0, 0, 1600, 1000))
        selected = select_personal_wechat_main(
            [larger, current], preferred_hwnd=current.hwnd
        )
        self.assertEqual(selected.hwnd, current.hwnd)


class WindowRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def recover(self, api, logs):
        return find_and_restore_personal_wechat_main(
            api,
            logger=logs.append,
            timeout_seconds=0.6,
            clock=self.clock,
            sleep=self.sleep,
        )

    def test_visible_personal_wechat_wins_without_restoring_wecom(self):
        personal = make_window(20)
        enterprise = make_window(
            21, process="WXWork.exe", title="企业微信", rect=(0, 0, 2000, 1200)
        )
        api = FakeWindowApi([enterprise, personal])
        logs = []
        self.assertEqual(self.recover(api, logs), personal.hwnd)
        self.assertEqual(api.restored, [])

    def test_hidden_personal_wechat_restored_while_visible_wecom_untouched(self):
        personal = make_window(30, visible=False)
        enterprise = make_window(31, process="WXWork.exe", title="企业微信")
        api = FakeWindowApi([enterprise, personal])
        logs = []
        self.assertEqual(self.recover(api, logs), personal.hwnd)
        self.assertEqual(api.restored, [personal.hwnd])
        self.assertFalse(api.windows[enterprise.hwnd].visible is False)
        self.assertTrue(any("已恢复" in line for line in logs))

    def test_minimized_main_with_tiny_rect_is_restored_before_size_check(self):
        minimized = make_window(
            32, iconic=True, rect=(-16000, -16000, -15843, -15975)
        )
        api = FakeWindowApi([minimized])
        logs = []
        self.assertEqual(self.recover(api, logs), minimized.hwnd)
        self.assertEqual(api.restored, [minimized.hwnd])
        self.assertFalse(api.windows[minimized.hwnd].iconic)
        self.assertTrue(any("最小化" in line for line in logs))

    def test_failed_minimized_restore_does_not_return_minimized_window(self):
        minimized = make_window(
            33, iconic=True, rect=(-16000, -16000, -15843, -15975)
        )
        api = FakeWindowApi([minimized], restore_works=False)
        logs = []
        self.assertEqual(self.recover(api, logs), 0)
        self.assertEqual(api.restored, [minimized.hwnd])

    def test_minimized_tool_window_is_not_restored(self):
        tool = make_window(
            34,
            title="Weixin",
            class_name="Qt51514QWindowToolSaveBits",
            iconic=True,
            rect=(0, 0, 231, 70),
        )
        api = FakeWindowApi([tool])
        logs = []
        self.assertEqual(self.recover(api, logs), 0)
        self.assertEqual(api.restored, [])

    def test_wecom_alone_is_not_restored(self):
        enterprise = make_window(40, process="WXWork.exe", title="企业微信")
        api = FakeWindowApi([enterprise])
        logs = []
        self.assertEqual(self.recover(api, logs), 0)
        self.assertEqual(api.restored, [])
        self.assertTrue(any("已排除企业微信" in line for line in logs))

    def test_failed_restore_returns_zero_instead_of_using_wecom(self):
        personal = make_window(50, visible=False)
        enterprise = make_window(51, process="WXWork.exe", title="企业微信")
        api = FakeWindowApi([enterprise, personal], restore_works=False)
        logs = []
        self.assertEqual(self.recover(api, logs), 0)
        self.assertEqual(api.restored, [personal.hwnd])
        self.assertTrue(any("仍不可见" in line for line in logs))


class WindowGrowTests(unittest.TestCase):
    """被压小的主窗（显示器断电/被拔的典型形态）自动调大后再发送。"""

    def setUp(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def recover(self, api, logs):
        return find_and_restore_personal_wechat_main(
            api,
            logger=logs.append,
            timeout_seconds=0.6,
            clock=self.clock,
            sleep=self.sleep,
        )

    def test_shrunk_visible_main_is_grown_and_accepted(self):
        shrunk = make_window(70, rect=(-6, 1, 650, 453))  # 2026-11-29 夜间事故形态
        api = FakeWindowApi([shrunk])
        logs = []
        self.assertEqual(self.recover(api, logs), shrunk.hwnd)
        self.assertEqual(len(api.resized), 1)
        hwnd, _left, _top, width, height = api.resized[0]
        self.assertEqual((hwnd, width, height), (shrunk.hwnd, 1100, 700))
        self.assertGreaterEqual(api.windows[shrunk.hwnd].width, 800)
        joined = "\n".join(logs)
        self.assertIn("尺寸过小", joined)
        self.assertIn("已调大", joined)

    def test_grow_target_is_clamped_to_work_area(self):
        shrunk = make_window(71, rect=(0, 0, 656, 452))
        api = FakeWindowApi([shrunk], work_area=(0, 0, 1024, 728))
        logs = []
        self.assertEqual(self.recover(api, logs), shrunk.hwnd)
        _hwnd, _left, _top, width, height = api.resized[0]
        self.assertEqual((width, height), (1008, 700))

    def test_tiny_work_area_reports_display_degradation_without_resize(self):
        shrunk = make_window(72, rect=(0, 0, 656, 452))
        api = FakeWindowApi([shrunk], work_area=(0, 0, 640, 480))
        logs = []
        self.assertEqual(self.recover(api, logs), 0)
        self.assertEqual(api.resized, [])
        self.assertIn("疑似显示器断电", "\n".join(logs))

    def test_failed_resize_returns_zero(self):
        shrunk = make_window(73, rect=(0, 0, 656, 452))
        api = FakeWindowApi([shrunk], resize_works=False)
        logs = []
        self.assertEqual(self.recover(api, logs), 0)
        self.assertTrue(any("调整个人微信主窗尺寸失败" in line for line in logs))

    def test_unrelated_small_window_is_not_grown(self):
        enterprise = make_window(
            74, process="WXWork.exe", title="企业微信", rect=(0, 0, 656, 452)
        )
        api = FakeWindowApi([enterprise])
        self.assertEqual(self.recover(api, []), 0)
        self.assertEqual(api.resized, [])


class WindowDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def recover(self, api, logs):
        return find_and_restore_personal_wechat_main(
            api,
            logger=logs.append,
            timeout_seconds=0.6,
            clock=self.clock,
            sleep=self.sleep,
        )

    def test_not_found_logs_size_rejection_reason(self):
        small = make_window(60, title="微信", rect=(0, 0, 500, 400), visible=False)
        logs = []
        self.assertEqual(self.recover(FakeWindowApi([small]), logs), 0)
        joined = "\n".join(logs)
        self.assertIn("诊断", joined)
        self.assertIn("size=500x400低于阈值", joined)

    def test_not_found_logs_process_lookup_failure(self):
        no_process = make_window(61, process="", visible=False)
        logs = []
        self.assertEqual(self.recover(FakeWindowApi([no_process]), logs), 0)
        self.assertIn("process=查询失败", "\n".join(logs))

    def test_not_found_with_only_unrelated_windows_reports_absence(self):
        other = make_window(62, process="other.exe", title="记事本", class_name="Notepad")
        logs = []
        self.assertEqual(self.recover(FakeWindowApi([other]), logs), 0)
        joined = "\n".join(logs)
        self.assertIn("没有任何微信相关窗口", joined)


if __name__ == "__main__":
    unittest.main()
