#!/usr/bin/env bash
set -e
cd "$HOME/samaritan"
rm -rf dist_surge
mkdir -p dist_surge
cp index.html dist_surge/index.html
cat << 'TXT' > dist_surge/README-SURGE.txt
APS Cyber Sentinel (UI estática) - Patos-PB
Backend/bridge local ou remoto não incluído no bundle estático.
TXT
surge dist_surge aps-cyber-sentinel.surge.sh
