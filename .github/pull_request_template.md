## Summary
Briefly describe what this PR changes and why.

## Checklist
- [ ] `pytest` passes locally
- [ ] `ruff check bin scripts tests hermes_plugin studio` passes
- [ ] `python tests/secret_scan.py .` passes (zero secrets or personal/device leaks)
- [ ] No raw IDs or `snake_case` leaks in user-facing Telegram cards
- [ ] Updated docs / tests where applicable
