import subprocess
import unittest

from emg_receiver.wsl_usb import UsbDevice, ensure_wsl_usb, parse_usbipd_list


USBIPD_OUTPUT = """Connected:
BUSID  VID:PID    DEVICE                                      STATE
2-3    8087:0026  Intel(R) Wireless Bluetooth(R)              Not shared
3-2    046d:082b  HD Pro Webcam C920                           Shared
4-1    1234:5678  Already attached device                      Attached
"""


class FakeRunner:
    def __init__(self, listing=USBIPD_OUTPUT):
        self.listing = listing
        self.commands = []

    def __call__(self, command, **_kwargs):
        self.commands.append(command)
        if command[1:] == ["list"]:
            return subprocess.CompletedProcess(command, 0, stdout=self.listing)
        return subprocess.CompletedProcess(command, 0, stdout="")


class WslUsbTests(unittest.TestCase):
    def test_parses_busid_vidpid_and_state_without_printing_device_list(self):
        devices = parse_usbipd_list(USBIPD_OUTPUT)

        self.assertEqual(
            devices[0],
            UsbDevice("2-3", "8087:0026", "Intel(R) Wireless Bluetooth(R)", "Not shared"),
        )
        self.assertEqual(devices[2].state, "Attached")

    def test_not_shared_device_requests_uac_bind_then_attaches(self):
        runner = FakeRunner()
        messages = []

        ensure_wsl_usb(
            bluetooth_vidpid="8087:0026",
            camera_vidpid="046d:082b",
            runner=runner,
            output=messages.append,
        )

        powershell = runner.commands[1]
        self.assertEqual(powershell[:3], ["powershell.exe", "-NoProfile", "-Command"])
        self.assertIn("Start-Process", powershell[3])
        self.assertIn("-Verb RunAs", powershell[3])
        self.assertIn("'2-3'", powershell[3])
        self.assertEqual(
            runner.commands[2],
            ["usbipd.exe", "attach", "--wsl", "--busid", "2-3"],
        )
        self.assertEqual(
            runner.commands[3],
            ["usbipd.exe", "attach", "--wsl", "--busid", "3-2"],
        )
        self.assertFalse(any("Intel(R)" in message for message in messages))

    def test_shared_device_attaches_without_uac(self):
        runner = FakeRunner(USBIPD_OUTPUT.replace("Not shared", "Shared"))

        ensure_wsl_usb(
            bluetooth_vidpid="8087:0026",
            camera_vidpid=None,
            runner=runner,
            output=lambda _message: None,
        )

        self.assertEqual(len(runner.commands), 2)
        self.assertEqual(runner.commands[1][0], "usbipd.exe")

    def test_attached_device_is_not_bound_or_attached_again(self):
        runner = FakeRunner(USBIPD_OUTPUT.replace("Not shared", "Attached"))

        ensure_wsl_usb(
            bluetooth_vidpid="8087:0026",
            camera_vidpid=None,
            runner=runner,
            output=lambda _message: None,
        )

        self.assertEqual(runner.commands, [["usbipd.exe", "list"]])

    def test_missing_optional_camera_does_not_block_bluetooth(self):
        listing = "\n".join(
            line for line in USBIPD_OUTPUT.splitlines() if "046d:082b" not in line
        )
        runner = FakeRunner(listing)

        ensure_wsl_usb(
            bluetooth_vidpid="8087:0026",
            camera_vidpid="046d:082b",
            runner=runner,
            output=lambda _message: None,
        )

        self.assertEqual(runner.commands[-1][-1], "2-3")


if __name__ == "__main__":
    unittest.main()
