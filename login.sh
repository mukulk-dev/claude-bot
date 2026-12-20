#!/usr/bin/env bash
# Browser login on the server's virtual screen. View it through:  ssh -N -L 6080:localhost:6080 oracle
cd "$(dirname "$0")"
pkill -f "websockify.*6080" 2>/dev/null; pkill -x x11vnc 2>/dev/null; pkill -f "Xvfb :99" 2>/dev/null; rm -f /tmp/.X99-lock
export DISPLAY=:99
Xvfb :99 -screen 0 1280x800x24 >/dev/null 2>&1 & XV=$!
sleep 1
x11vnc -display :99 -localhost -nopw -forever -shared -quiet >/dev/null 2>&1 & VNC=$!
websockify --web /usr/share/novnc 127.0.0.1:6080 localhost:5900 >/dev/null 2>&1 & WS=$!
trap 'kill $WS $VNC $XV 2>/dev/null' EXIT
sleep 1
./venv/bin/python login.py "$@"
