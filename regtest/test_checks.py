"""Offline negative controls. Modify copies only. No local node is required."""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from checks import validate


class Checks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = [
            json.loads((Path(__file__).parent / "evidence" / name).read_text())
            for name in ("nu6.2.json", "nu7.json")
        ]

    def test_reference(self):
        for result in self.results:
            self.assertEqual(validate(result), result["summary"])

    def test_receipt_order(self):
        for result in self.results:
            copy = deepcopy(result)
            copy["after"]["receipts"].reverse()
            self.assertEqual(validate(copy), result["summary"])

    def test_rejections(self):
        def duplicate(rows):
            rows[-1] = rows[0].copy()

        def swap_outputs(rows):
            rows[0]["outindex"], rows[1]["outindex"] = (
                rows[1]["outindex"],
                rows[0]["outindex"],
            )

        for result in self.results:
            for label, mutate in [
                ("missing last receipt", lambda r: r.pop()),
                ("duplicate", duplicate),
                ("wrong action", swap_outputs),
                ("changed amount", lambda r: r[-1].update(valueZat=1_000_127)),
                ("changed recipient", lambda r: r[-1].update(address=r[0]["address"])),
                ("changed memo", lambda r: r[-1].update(memo="invite-127")),
                ("changed txid", lambda r: r[-1].update(txid="00" * 32)),
            ]:
                with self.subTest(pool=result["pool"], case=label):
                    copy = deepcopy(result)
                    mutate(copy["after"]["receipts"])
                    with self.assertRaises(ValueError):
                        validate(copy)

    def test_restore_at_different_block(self):
        for result in self.results:
            copy = deepcopy(result)
            copy["after"]["tip"]["hash"] = "00" * 32
            with self.assertRaises(ValueError):
                validate(copy)


if __name__ == "__main__":
    unittest.main()
