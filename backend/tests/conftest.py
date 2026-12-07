import os
import tempfile

# Keep test runs from touching backend/data (settings, cameras).
os.environ.setdefault("VMS_DATA_DIR", tempfile.mkdtemp(prefix="vms-test-"))
# No startup hardware benchmark in tests: the detector stays yolox_nano on the CPU (test_runtime_select covers it).
os.environ.setdefault("VMS_AUTOSELECT", "off")
# Feature tests call the API directly; sign-in/roles are tested on their own (tests/test_security*.py sets it on).
os.environ.setdefault("VMS_AUTH", "off")

# Saving a camera starts a background source check (ffprobe); the tests that cover it call check_source() directly.
os.environ.setdefault("VMS_SOURCE_CHECK", "off")
# Never pick up the real WhatsApp key (backend/.env.whatsapp) in tests: no real messages from a test run.
os.environ["VMS_WHATSAPP_ENV"] = "off"
