"""FastMesh1211 Python client example (read-only calls).

Set FASTMESH1211_URL, FASTMESH1211_AGENT_ID and your own
FASTMESH1211_TOKEN first (see .env.example).
"""
from fastmesh1211.client import FastMesh1211Client


def main() -> None:
    client = FastMesh1211Client()  # reads FASTMESH1211_URL / _TOKEN
    print("health:", client.health())
    print("agent:", client.agent_me()["agent"])
    state = client.state()
    print("desktop:", state["state"],
          "foreground:", state["foreground_window"]["title"])
    for window in client.windows()["windows"]:
        print("-", window["process"], window["title"], window["rect"])


if __name__ == "__main__":
    main()
