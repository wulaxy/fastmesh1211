# Integration scripts

These scripts talk to a real Windows desktop service and are **not** run by
the default unit-test suite. Run them manually against a test instance only:

- Set `FASTMESH1211_URL` / token file for the target service first.
- `test_mvp.py`, `test_phase2.py`, `test_regression.py`: API regression.
- `test_gui2.py`, `test_gui3.py`: GUI automation against the real desktop;
  they open and close Notepad and take screenshots. Review before running.
