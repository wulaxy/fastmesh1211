"""Build AgentKit zips / repo skills from agentkit/SOURCE.md.

  python agentkit/render.py --out DIR [--kit gui|gui-shell|gui-fs|full]
  python agentkit/render.py --write-skills

One source, rendered per module set; never hand-edit kits or
the generated skills/ files.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastmesh1211 import __version__  # noqa: E402
from fastmesh1211.agentkit_render import (  # noqa: E402
    KITS, build_kit, render_body, render_skill, render_top_skill)

SKILL_FRONT = {
    "fastmesh-setup": ("Install, connect, update or troubleshoot "
                       "FastMesh access to the owner's PC."),
    "fastmesh-desktop": ("Observe and operate the owner's "
                         "Windows desktop via FastMesh."),
    "fastmesh-host-io": ("Run commands and manage files on the "
                         "owner's PC via FastMesh."),
}
SKILL_MODULES = {"fastmesh-setup": (),
                 "fastmesh-desktop": ("gui",),
                 "fastmesh-host-io": ("shell", "fs")}


def extra_files(key: str) -> dict[str, bytes]:
    files = {"install.py": ROOT / "agentkit/install.py",
             "client.py": ROOT / "src/fastmesh1211/client.py",
             "cli.py": ROOT / "src/fastmesh1211/cli.py",
             "mcp_server.py": ROOT / "src/fastmesh1211/mcp_server.py"}
    if key == "full":
        files["docs/API.md"] = ROOT / "docs/API.md"
    return {arc: p.read_bytes() for arc, p in files.items()
            if p.is_file()}


def write_skills(source: str) -> None:
    (ROOT / "skills/SKILL.md").write_text(
        render_top_skill(), encoding="utf-8")
    for name, modules in SKILL_MODULES.items():
        front = (f"---\nname: {name}\n"
                 f"description: {SKILL_FRONT[name]}\n---\n\n")
        # setup = common only; desktop/host-io = their module
        # sections without repeating common.
        if modules:
            body = render_body(source, modules)
            common = render_body(source, ())
            body = body[len(common):].lstrip("\n")
        else:
            body = render_body(source, ())
        path = ROOT / "skills" / name / "SKILL.md"
        path.write_text(front + body, encoding="utf-8")
        print(path.relative_to(ROOT),
              len((front + body).encode()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path)
    ap.add_argument("--kit", choices=list(KITS))
    ap.add_argument("--write-skills", action="store_true")
    args = ap.parse_args()
    source = (ROOT / "agentkit/SOURCE.md").read_text(
        encoding="utf-8")
    if args.write_skills:
        write_skills(source)
    if args.out:
        for key in ([args.kit] if args.kit else list(KITS)):
            out = build_kit(key, source, __version__,
                            extra_files(key), args.out)
            print(out, out.stat().st_size)
    if not args.out and not args.write_skills:
        ap.error("give --out DIR and/or --write-skills")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
