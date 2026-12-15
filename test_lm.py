import sys

sys.path.insert(0, 'source/03-protocol-builder/libs/fluentcoder')
import importlib

sys.modules['tecanlab'] = importlib.import_module('fluentcoder')
try:
    from examples.lm_authoring_attempt1 import build_worktable
    wt = build_worktable()
    print("Success")
except Exception:  # noqa: BLE001  # Print any failed example setup for local diagnosis.
    import traceback
    traceback.print_exc()
