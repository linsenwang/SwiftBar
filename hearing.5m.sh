#!/bin/zsh
# <xbar.title>Hearing</xbar.title>
# <swiftbar.runInBash>false</swiftbar.runInBash>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>

cache="$SWIFTBAR_PLUGIN_CACHE_PATH"
[[ -n "$cache" ]] || cache="$HOME/Library/Caches/com.ameba.SwiftBar/Plugins$0:A"
failure="$cache/toggle-failed"
if [[ $1 == --toggle ]]; then
    /bin/mkdir -p "$cache" || exit 1
    if /usr/bin/osascript -l JavaScript >/dev/null 2>&1 <<'JS'
$.NSBundle.bundleWithPath('/System/Library/PrivateFrameworks/HearingUtilities.framework').load
const settings = $.NSClassFromString('HUComfortSoundsSettings').sharedInstance
const target = !settings.comfortSoundsEnabled
settings.setComfortSoundsEnabled(target)
if (Boolean(settings.comfortSoundsEnabled) !== target) throw Error('toggle failed')
JS
    then
        /bin/rm -f "$failure"
    else
        : > "$failure"
        exit 1
    fi
    exit 0
fi

case $(/usr/bin/defaults read com.apple.ComfortSounds comfortSoundsEnabled 2>/dev/null) in
    1) title="●"; tip=点击关闭背景音 ;;
    0) title="○"; tip=点击开启背景音 ;;
    *) title="?"; tip=未能读取背景音状态，点击重试 ;;
esac
if [[ -e "$failure" ]]; then
    title="!$title"
    tip=上次切换失败，点击重试或检查系统背景音设置
fi
echo "$title | bash='$0:A' param1=--toggle terminal=false refresh=true size=11 tooltip=$tip"
