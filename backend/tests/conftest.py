"""The tests never read the .env of the machine they run on, nor write to its data.

A token or a switched-off demo engine there made runs fail in ways no test expected —
and one of them then committed whatever was in the repository of the app itself.
"""
import os
import tempfile

os.environ.update({"APP_TOKEN": "", "APP_HOST": "127.0.0.1", "DEMO_ENGINE": "1", "ALLOW_YOLO": "0",
                   "NOTIFY_WEBHOOK_URL": "", "SYQENZA_PUBLIC_URL": "", "SYQENZA_GLOBAL_WORKDIR": "",
                   "SYQENZA_LAN": "0", "SYQENZA_WORKTREES_DIR": ""})
if "DATA_DIR" not in os.environ:
    _data = tempfile.mkdtemp(prefix="syqenza-tests-")
    os.environ["DATA_DIR"] = _data
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_data}/app.db"
