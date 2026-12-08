#!/usr/bin/env python3
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_venice import apply_routing_to_config_yaml, score_models_for_roles


class TestVeniceRouter(unittest.TestCase):
    def test_uncensored_first_role_scoring(self) -> None:
        mock_models = [
            {
                "id": "deepseek-v4-1-flash-1017-uncensored",
                "model_spec": {
                    "privacy": "private",
                    "availableContextTokens": 1000000,
                    "traits": ["app_default", "function_calling_default"],
                    "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
                    "pricing": {"input": {"usd": 0.33}, "output": {"usd": 1.32}},
                },
            },
            {
                "id": "abliteration-abliterated-model-large-v2",
                "model_spec": {
                    "privacy": "anonymized",
                    "availableContextTokens": 1000000,
                    "traits": [],
                    "capabilities": {"supportsFunctionCalling": True, "supportsVision": False, "supportsReasoning": True},
                    "pricing": {"input": {"usd": 3.0}, "output": {"usd": 5.0}},
                },
            },
            {
                "id": "glm-5-3-flash-uncensored",
                "model_spec": {
                    "privacy": "private",
                    "availableContextTokens": 1048576,
                    "traits": [],
                    "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
                    "pricing": {"input": {"usd": 0.165}, "output": {"usd": 0.55}},
                },
            },
            {
                "id": "e2ee-deepseek-v4-1-flash-1017-abliterated",
                "model_spec": {
                    "privacy": "private",
                    "availableContextTokens": 1000000,
                    "traits": [],
                    "capabilities": {"supportsFunctionCalling": True, "supportsVision": False, "supportsReasoning": True},
                    "pricing": {"input": {"usd": 0.375}, "output": {"usd": 1.5}},
                },
            },
            {
                "id": "expensive-xl-censored-model",
                "model_spec": {
                    "privacy": "anonymized",
                    "availableContextTokens": 1000000,
                    "traits": [],
                    "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
                    "pricing": {"input": {"usd": 10.0}, "output": {"usd": 50.0}},
                },
            },
        ]

        roles = score_models_for_roles(mock_models)
        self.assertEqual(roles["main_loop"]["model"], "deepseek-v4-1-flash-1017-uncensored")
        self.assertEqual(roles["architect_3d"]["model"], "abliteration-abliterated-model-large-v2")
        self.assertEqual(roles["fast_scout"]["model"], "glm-5-3-flash-uncensored")
        self.assertEqual(roles["e2ee_fallback"]["model"], "e2ee-deepseek-v4-1-flash-1017-abliterated")
        self.assertNotEqual(roles["vision_qa"]["model"], "expensive-xl-censored-model")

    def test_config_yaml_atomic_patch(self) -> None:
        tpl = Path(__file__).resolve().parent.parent / "config" / "config.template.yaml"
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.yaml"
            shutil.copy2(tpl, cfg)
            new_roles = {
                "main_loop": {"model": "deepseek-v5-flash-uncensored"},
                "architect_3d": {"model": "abliteration-large-v3"},
                "vision_qa": {"model": "deepseek-v5-vl-uncensored"},
                "fast_scout": {"model": "glm-6-flash-uncensored"},
                "e2ee_fallback": {"model": "e2ee-deepseek-v5-abliterated"},
            }
            changed = apply_routing_to_config_yaml(new_roles, config_path=cfg)
            self.assertTrue(changed)
            text = cfg.read_text(encoding="utf-8")
            self.assertIn("default: deepseek-v5-flash-uncensored", text)
            self.assertIn("model: abliteration-large-v3", text)
            self.assertIn("model: glm-6-flash-uncensored", text)
            self.assertIn("model: e2ee-deepseek-v5-abliterated", text)


if __name__ == "__main__":
    unittest.main()
