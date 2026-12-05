#!/bin/zsh
# Double-click to install the PixelBro Mac node (runs install_mac.sh from this folder in Terminal).
cd "${0:A:h}" && exec zsh install_mac.sh "$@"
