import unittest

from emg_receiver.cli import parser


class CliTests(unittest.TestCase):
    def test_diagnostic_defaults_to_automatic_device_name_selection(self):
        args = parser().parse_args(["diagnose-time-sync"])

        self.assertEqual(args.command, "diagnose-time-sync")
        self.assertEqual(args.device_name, "EXG_34DA4082")
        self.assertIsNone(args.address)
        self.assertEqual(args.duration, 30)

    def test_training_command_uses_preserved_recordings(self):
        args = parser().parse_args(["train-hand-state"])

        self.assertEqual(args.command, "train-hand-state")
        self.assertTrue(any(path.name == "paper.csv" for path in args.paper))
        self.assertTrue(any(path.name == "stone.csv" for path in args.stone))


if __name__ == "__main__":
    unittest.main()
