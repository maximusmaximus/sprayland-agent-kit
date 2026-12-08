#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_crypto import (
    eip191_hash_message,
    generate_evm_wallet,
    keccak256,
    load_or_create_agent_wallet,
    private_key_to_address,
    redact_secrets,
    sign_eip191_message,
    to_checksum_address,
)
from spray_http import clear_owner_pairing, get_owner_pairing, save_owner_pairing


class TestCryptoAndAuth(unittest.TestCase):
    def test_keccak256_known_vectors(self) -> None:
        # Standard Ethereum Keccak-256("") vector
        self.assertEqual(
            keccak256(b"").hex(),
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
        )
        # transfer(address,uint256) selector == a9059cbb
        self.assertTrue(keccak256(b"transfer(address,uint256)").hex().startswith("a9059cbb"))

    def test_known_private_key_address_and_eip191_signature(self) -> None:
        # Hardhat/Foundry standard test account #0 private key (publicly known test vector)
        test_pk = "0x" + "0" * 63 + "1"
        addr = private_key_to_address(test_pk)
        self.assertEqual(addr, "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf")
        self.assertEqual(to_checksum_address(addr.lower()), addr)

        sig = sign_eip191_message(test_pk, "GRAFFILAND Agent Authentication\nNonce: ag_test123")
        self.assertTrue(sig.startswith("0x"))
        self.assertEqual(len(sig), 132)  # 65 bytes hex + 0x
        v = int(sig[-2:], 16)
        self.assertIn(v, (27, 28))

    def test_wallet_persistence_and_owner_pairing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            w1 = load_or_create_agent_wallet(sdir)
            w2 = load_or_create_agent_wallet(sdir)
            self.assertEqual(w1["address"], w2["address"])
            self.assertEqual(w1["privateKey"], w2["privateKey"])

            self.assertIsNone(get_owner_pairing(sdir))
            fake_glp = "-".join(["GLP", "TEST", "1234", "EFGH", "5678"])
            res = save_owner_pairing(fake_glp, label="Max", state_dir=sdir)
            self.assertTrue(res["ok"])
            self.assertEqual(res["maskedCode"], "***5678")
            self.assertEqual(get_owner_pairing(sdir)["pairingCode"], fake_glp)
            clear_owner_pairing(sdir)
            self.assertIsNone(get_owner_pairing(sdir))

    def test_secret_redaction(self) -> None:
        fake_tg = "1234567890:" + "AA" + "FakeTokenForRedactionTest00000"
        fake_vk = "VENICE_INFERENCE_KEY_" + "AbCdEf1234567890"
        fake_glp = "-".join(["GLP", "1234", "ABCD", "5678", "EFGH"])
        sample = f"tok={fake_tg} key={fake_vk} glp={fake_glp}"
        red = redact_secrets(sample)
        self.assertNotIn("FakeTokenForRedaction", red)
        self.assertNotIn("VENICE_INFERENCE_KEY_", red)
        self.assertNotIn("ABCD-5678", red)


if __name__ == "__main__":
    unittest.main()
