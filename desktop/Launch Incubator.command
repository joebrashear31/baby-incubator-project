#!/bin/zsh
set -eu
cd -- "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v uv >/dev/null; then
  print 'Install uv from https://docs.astral.sh/uv/getting-started/installation/ to launch Incubator.'
  read -r '?Press Return to close.'
  exit 1
fi
for candidate in /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 ${commands[python3]:-}; do
  if [[ -x "$candidate" ]] && "$candidate" -c 'import tkinter, sys; assert sys.version_info >= (3, 11)' 2>/dev/null; then
    exec uv run --python "$candidate" incubator.py
  fi
done
print 'A Python 3.11+ installation with Tkinter is required. The python.org macOS installer includes it.'
read -r '?Press Return to close.'
exit 1
