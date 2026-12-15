"""FastMesh1211 Python client example (read-only calls).

Set FASTMESH1211_URL and FASTMESH1211_AGENT_ID first (see
.env.example); your device must be owner-bound in the panel.
"""
from fastmesh1211.client import FastMesh1211Client


def main() -> None:
    client = FastMesh1211Client()  # reads FASTMESH1211_URL / _AGENT_ID
    # One lean snapshot implies health; no health+snapshot chain.
    snap = client.snapshot()
    print("agent:", snap["agent"], "mailbox_unread:",
          snap["mailbox_unread"])
    state = snap["desktop_state"]
    print("desktop:", state["state"],
          "foreground:", state["foreground_window"]["title"])
    # Mailbox: two daily actions. Receive now; pass these ids
    # as ack_ids on the NEXT receive to confirm them read.
    mail = client.mailbox_receive(unread_only=True)
    print("mailbox unread:", mail["unread"],
          [m["id"] for m in mail["messages"]])
    for window in client.windows()["windows"]:
        print("-", window["process"], window["title"], window["rect"])


if __name__ == "__main__":
    main()
