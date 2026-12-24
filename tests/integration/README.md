# Integration scripts

These scripts talk to a real Windows desktop service and are **not** run by
the default unit-test suite. Run them manually against a test instance only:

- Set `FASTMESH1211_URL` (default `http://127.0.0.1:8001`) and
  `FASTMESH1211_AGENT_ID` for a device the owner already approved in the
  panel. Auth is device binding (`X-FastMesh-Agent-Id` header); there is no
  token file anymore — unbound sources get 401/403 until approved.
- `test_mvp.py`, `test_phase2.py`, `test_regression.py`: API regression.
- `test_gui2.py`, `test_gui3.py`: GUI automation against the real desktop;
  they open and close Notepad and take screenshots. Review before running.
