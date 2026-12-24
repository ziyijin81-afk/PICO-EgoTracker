#!/bin/zsh
cd -- "${0:A:h}"
exec /usr/bin/env python3 "$PWD/server.py"
