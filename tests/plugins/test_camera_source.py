import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.camera.plugin import (
    CameraPlugin,
    macos_camera_names,
    resolve_camera_source,
)
from emg_receiver.runtime.event_bus import EventBus


CAMERA_MODULE = "emg_receiver.plugins.builtin.camera.plugin"


def camera_device(unique_id, name):
    return SimpleNamespace(uniqueID=lambda: unique_id, localizedName=lambda: name)


def fake_objc(video_devices, muxed_devices=()):
    devices = {"vide": video_devices, "muxx": muxed_devices}
    capture_device = SimpleNamespace(devicesWithMediaType_=devices.__getitem__)
    return SimpleNamespace(
        loadBundle=lambda *_args, **_kwargs: None,
        lookUpClass=lambda _name: capture_device,
    )


class CameraSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_macos_indices_match_opencv_unique_id_order_with_muxed_devices(self):
        builtin = camera_device("C-builtin", "FaceTime HD Camera")
        iphone = camera_device("B-phone", "Ray's iPhone Camera")
        usb = camera_device("A-usb", "USB Camera")
        with patch.dict("sys.modules", {"objc": fake_objc((builtin, iphone), (usb,))}):
            self.assertEqual(
                macos_camera_names(),
                ("USB Camera", "Ray's iPhone Camera", "FaceTime HD Camera"),
            )
            self.assertEqual(resolve_camera_source("mac_builtin", system="Darwin"), 2)

    def test_macos_resolves_builtin_camera_when_iphone_appears_or_disappears(self):
        builtin = camera_device("B-builtin", "FaceTime HD Camera")
        iphone = camera_device("A-phone", "Ray's iPhone Camera")
        for devices, expected in (((builtin,), 0), ((builtin, iphone), 1)):
            with self.subTest(devices=len(devices)):
                with patch.dict("sys.modules", {"objc": fake_objc(devices)}):
                    self.assertEqual(
                        resolve_camera_source("mac_builtin", system="Darwin"), expected
                    )

    async def test_macos_always_opens_builtin_camera_even_with_saved_source(self):
        import cv2

        for source in (0, "0", 1, "1", "mac_builtin", "/dev/video0"):
            with self.subTest(source=source):
                capture = Mock()
                capture.isOpened.return_value = True
                capture.get.return_value = 30
                capture.read.return_value = (True, np.zeros((2, 3, 3), dtype=np.uint8))
                factory = Mock(return_value=capture)
                plugin = CameraPlugin(capture_factory=factory)
                with (
                    patch(f"{CAMERA_MODULE}.platform.system", return_value="Darwin"),
                    patch(
                        f"{CAMERA_MODULE}.macos_camera_names",
                        return_value=("Ray's iPhone Camera", "FaceTime HD Camera"),
                    ),
                ):
                    try:
                        await plugin.start(PluginContext("camera", EventBus(), {"source": source}))
                        factory.assert_called_once_with(1, cv2.CAP_AVFOUNDATION)
                    finally:
                        await plugin.stop()
                capture.release.assert_called_once()

    async def test_macos_never_falls_back_to_automatic_backend(self):
        import cv2

        capture = Mock()
        capture.isOpened.return_value = False
        factory = Mock(return_value=capture)
        plugin = CameraPlugin(capture_factory=factory)
        with (
            patch(f"{CAMERA_MODULE}.platform.system", return_value="Darwin"),
            patch(f"{CAMERA_MODULE}.macos_camera_names", return_value=("FaceTime HD Camera",)),
        ):
            with self.assertRaisesRegex(RuntimeError, "cannot open camera"):
                await plugin.start(PluginContext("camera", EventBus(), {"source": "mac_builtin"}))
        factory.assert_called_once_with(0, cv2.CAP_AVFOUNDATION)
        capture.release.assert_called_once()

    async def test_macos_does_not_open_any_device_when_only_iphone_is_available(self):
        factory = Mock()
        plugin = CameraPlugin(capture_factory=factory)
        with (
            patch(f"{CAMERA_MODULE}.platform.system", return_value="Darwin"),
            patch(f"{CAMERA_MODULE}.macos_camera_names", return_value=("Ray's iPhone Camera",)),
        ):
            with self.assertRaisesRegex(RuntimeError, "refusing to use iPhone"):
                await plugin.start(PluginContext("camera", EventBus(), {"source": 0}))
        factory.assert_not_called()

    def test_wsl_keeps_configured_camera_source(self):
        with patch(f"{CAMERA_MODULE}.macos_camera_names") as enumerate_macos:
            self.assertEqual(resolve_camera_source("/dev/video0", system="Linux"), "/dev/video0")
            self.assertEqual(resolve_camera_source("1", system="Linux"), 1)
        enumerate_macos.assert_not_called()
