#!/bin/zsh
# @raycast.schemaVersion 1
# @raycast.title 切换背景音
# @raycast.mode silent
# @raycast.icon 🌊
# @raycast.packageName SwiftBar
# @raycast.description Toggle macOS Background Sounds

dir=$(/usr/bin/defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null)
if [[ -z "$dir" || ! -x "$dir/hearing.5m.sh" ]]; then
    echo "找不到 SwiftBar 背景音插件"
    exit 1
fi

"$dir/hearing.5m.sh" --toggle
result=$?
if /usr/bin/pgrep -xq SwiftBar; then
    /usr/bin/open -g 'swiftbar://refreshplugin?name=hearing'
fi
if (( result != 0 )); then
    echo "背景音切换失败，请检查系统设置"
    exit 1
fi
case $(/usr/bin/defaults read com.apple.ComfortSounds comfortSoundsEnabled 2>/dev/null) in
    1) echo "背景音已开启" ;;
    0) echo "背景音已关闭" ;;
    *) echo "背景音已切换" ;;
esac
