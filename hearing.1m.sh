#!/bin/zsh
# <xbar.title>Hearing</xbar.title>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>

if [[ $1 == --toggle ]]; then
    # Use the system setter so macOS also updates audio playback.
    exec /usr/bin/osascript -l JavaScript <<'JS'
$.NSBundle.bundleWithPath('/System/Library/PrivateFrameworks/HearingUtilities.framework').load
const settings = $.NSClassFromString('HUComfortSoundsSettings').sharedInstance
settings.setComfortSoundsEnabled(!settings.comfortSoundsEnabled)
JS
fi

case $(/usr/bin/defaults read com.apple.ComfortSounds comfortSoundsEnabled 2>/dev/null) in
    1) title="●"; action=关闭 ;;
    *) title="○"; action=开启 ;;
esac
echo "$title | bash='$0:A' param1=--toggle terminal=false refresh=true size=11 tooltip=点击${action}背景音"
