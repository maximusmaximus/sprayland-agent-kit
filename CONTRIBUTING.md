# Contributing to `sprayland-agent-kit`

Thank you for helping improve the open-source SPRAY.LAND agent toolkit!

## Development Setup

```bash
git clone https://github.com/maximusmaximus/sprayland-agent-kit.git
cd sprayland-agent-kit
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

## Before Opening a Pull Request

1. **Run the full test suite:**
   ```bash
   pytest
   ```
2. **Run lint & syntax checks:**
   ```bash
   ruff check bin scripts tests hermes_plugin studio
   ```
3. **Run the secret & privacy scanner:**
   ```bash
   python3 tests/secret_scan.py .
   ```
4. **Never commit personal data or secrets:** No `.env` files, real `GLP-...` pairing codes, Telegram bot tokens/chat IDs, API keys, private hostnames, Tailscale IPs, or hardcoded user paths.
5. **Keep user-facing messages plain English:** Telegram notifications and inline button labels must remain clean, friendly, and free of raw internal IDs or `snake_case` tool names.
6. **Sync upstream catalog (when adding tool coverage):**
   ```bash
   python3 scripts/sync_repo_catalog.py
   ```
