"""Settings for a crewchat bridge, read from crewchat.toml.

The file is looked up in this order: --config, $CREWCHAT_CONFIG, then crewchat.toml in the
current directory or any parent. Without a file the defaults apply and the current
directory is the project. Relative paths in the file are relative to the file itself.

    [hub]
    port = 8765
    data_dir = ".crewchat"            # chat.jsonl and cursors.json
    max_hops = 12                     # agent-to-agent messages before the hub pauses
    quiet_reset_seconds = 300         # quiet time that resets the counter

    [project]
    root = "."                        # main checkout
    worktree = "../{project}-{agent}" # where an agent works; "" if agents share the root
    image_dirs = []                   # more folders whose images may be previewed
"""
import dataclasses
import glob
import os
import pathlib
import re

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

FILE_NAME = "crewchat.toml"
DEFAULT_PORT = 8765
DEFAULT_MAX_HOPS = 12
DEFAULT_QUIET_RESET_SECONDS = 300
DEFAULT_WORKTREE = "../{project}-{agent}"
NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


@dataclasses.dataclass
class Config:
    root: pathlib.Path
    data_dir: pathlib.Path
    port: int = DEFAULT_PORT
    max_hops: int = DEFAULT_MAX_HOPS
    quiet_reset: float = DEFAULT_QUIET_RESET_SECONDS
    worktree: str = DEFAULT_WORKTREE
    image_dirs: tuple = ()
    source: pathlib.Path = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def worktree_of(self, agent):
        """The agent's own checkout if it exists, otherwise the project root."""
        if not self.worktree or not NAME_RE.match(agent or ""):
            return self.root
        path = (self.root / self.worktree.format(project=self.root.name, agent=agent)).resolve()
        return path if path.is_dir() else self.root

    def image_roots(self):
        """Folders the bridge may serve images from: root, all agent checkouts, image_dirs."""
        roots = [self.root]
        if self.worktree:
            pattern = str(self.root / self.worktree.format(project=glob.escape(self.root.name), agent="*"))
            roots += sorted(pathlib.Path(p) for p in glob.glob(pattern))
        roots += list(self.image_dirs)
        resolved = []
        for p in roots:
            try:
                r = pathlib.Path(p).resolve(strict=True)
            except OSError:
                continue
            if r.is_dir() and r not in resolved:
                resolved.append(r)
        return resolved


def find_file(start=None):
    explicit = os.environ.get("CREWCHAT_CONFIG")
    if explicit:
        return pathlib.Path(explicit)
    here = pathlib.Path(start or os.getcwd()).resolve()
    for folder in (here, *here.parents):
        candidate = folder / FILE_NAME
        if candidate.is_file():
            return candidate
    return None


def load(path=None, start=None):
    """Reads the config file (or defaults when there is none)."""
    path = pathlib.Path(path) if path else find_file(start)
    data = {}
    if path is not None:
        if tomllib is None:
            raise SystemExit("crewchat.toml needs Python 3.11 or newer (tomllib)")
        with open(path, "rb") as f:
            data = tomllib.load(f)
        base = path.resolve().parent
    else:
        base = pathlib.Path(start or os.getcwd()).resolve()
    hub = data.get("hub", {})
    project = data.get("project", {})
    unknown = set(data) - {"hub", "project"}
    if unknown:
        raise SystemExit(f"{path}: unknown sections {sorted(unknown)}")
    root = (base / project.get("root", ".")).resolve()
    return Config(
        root=root,
        data_dir=(base / hub.get("data_dir", ".crewchat")).resolve(),
        port=int(hub.get("port", DEFAULT_PORT)),
        max_hops=int(hub.get("max_hops", DEFAULT_MAX_HOPS)),
        quiet_reset=float(hub.get("quiet_reset_seconds", DEFAULT_QUIET_RESET_SECONDS)),
        worktree=str(project.get("worktree", DEFAULT_WORKTREE)),
        image_dirs=tuple((base / d).resolve() for d in project.get("image_dirs", [])),
        source=path,
    )


EXAMPLE = '''# crewchat bridge settings. Paths are relative to this file.

[hub]
port = 8765
data_dir = ".crewchat"            # chat history and read cursors (add to .gitignore)
max_hops = 12                     # agent-to-agent messages without a human before a pause
quiet_reset_seconds = 300         # this much quiet resets the counter

[project]
root = "."                        # the main checkout
worktree = "../{project}-{agent}" # each agent's own checkout; "" when all share the root
image_dirs = []                   # extra folders whose images the chat page may preview
'''
