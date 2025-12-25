#!/bin/bash

# Docker Tray Installer for KDE

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_FILE="docker-tray.desktop"

echo "🐳 Docker Tray Installer"
echo "========================"

# Make the script executable
chmod +x "$SCRIPT_DIR/docker_tray.py"

# Copy to autostart
AUTOSTART_DIR="$HOME/.config/autostart"
mkdir -p "$AUTOSTART_DIR"
cp "$SCRIPT_DIR/$DESKTOP_FILE" "$AUTOSTART_DIR/"

# Copy to applications menu
APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
cp "$SCRIPT_DIR/$DESKTOP_FILE" "$APPS_DIR/"

echo ""
echo "✅ Installation complete!"
echo ""
echo "📍 The app will auto-start on login."
echo "📍 You can also find it in your application menu as 'Docker Tray'."
echo ""
echo "🚀 To run now: $SCRIPT_DIR/docker_tray.py"
echo ""

# Ask to run now
read -p "Start Docker Tray now? [Y/n] " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]] || [[ -z $REPLY ]]; then
    "$SCRIPT_DIR/docker_tray.py" &
    disown
    echo "✅ Docker Tray is now running in your system tray!"
fi
