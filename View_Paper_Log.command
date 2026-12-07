#!/bin/zsh
cd "${0:A:h}"
exec tail -n 20 -F storage/paper-spx-runtime.log
