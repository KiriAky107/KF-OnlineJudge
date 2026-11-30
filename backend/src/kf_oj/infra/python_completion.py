"""Static Python completion entry point for the isolated editor analyzer."""

import re
import sys
import sysconfig

import jedi

_KINDS = {
    "class": "type",
    "function": "function",
    "instance": "field",
    "module": "type",
    "property": "field",
    "statement": "variable",
}


def main() -> None:
    stdlib = sysconfig.get_path("stdlib")
    project = jedi.Project(
        "/work",
        smart_sys_path=False,
        load_unsafe_extensions=False,
        sys_path=[stdlib, f"{stdlib}/lib-dynload"],
    )
    jedi.settings.cache_directory = "/tmp/jedi"
    environment = jedi.create_environment(sys.executable, safe=False)
    warmup = jedi.Script(
        "from collections import deque\nitems = []\nitems.app",
        path="/work/warmup.py",
        project=project,
        environment=environment,
    )
    warmup.complete(3, 9)
    print("ready", flush=True)
    header = sys.stdin.buffer.readline()
    if not header:
        return
    line, column = map(int, header.split())
    source = sys.stdin.buffer.read().decode()
    script = jedi.Script(source, path="/work/solution.py", project=project, environment=environment)
    count = 0
    for item in script.complete(line, column):
        name, kind = item.name, _KINDS.get(item.type)
        if kind and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", name):
            print(f"{name}\t{kind}")
            count += 1
            if count >= 40:
                break


if __name__ == "__main__":
    main()
