# Render the README demo with a real terminal.
#
#   vhs docs/demo.tape
#
# Run from the repository root. Requires vhs >= 0.11, ttyd, ffmpeg, ffprobe,
# chrome-cdp on PATH, and port 18765 free. The recording uses an isolated state
# directory under .demo-state and a local fixture server, so it never touches a
# personal browser profile or the public internet.
Output "docs/demo.gif"
Output "docs/demo.mp4"

Require bash
Require chrome-cdp
Require python3

Set Shell "bash"
Set Width 1120
Set Height 620
Set FontSize 18
Set FontFamily "JetBrainsMono NF"
Set Theme "Dracula"
Set Padding 20
Set BorderRadius 8
Set WindowBar Colorful
Set WindowBarSize 36
Set TypingSpeed 22ms
Set CursorBlink false
Set Framerate 30
Set WaitTimeout 120s

Env CHROME_CDP_HOME ".demo-state"
Env CHROME_CDP_NAME "demo"
Env XDG_CONFIG_HOME ".demo-config"
Env NO_PROXY "127.0.0.1,localhost,::1"
Env no_proxy "127.0.0.1,localhost,::1"
Env HTTP_PROXY ""
Env ALL_PROXY ""

Hide
Type "chrome-cdp stop demo >/dev/null 2>&1 || true"
Enter
Type "rm -rf .demo-state .demo-config"
Enter
Type "python3 -m http.server 18765 --bind 127.0.0.1 --directory benchmarks/fixtures >/dev/null 2>&1 &"
Enter
Type "chrome-cdp start --port 0"
Enter
Wait+Screen /listening/
Type "clear"
Enter
Sleep 500ms
Show
Sleep 400ms

Type@22ms "chrome-cdp open http://127.0.0.1:18765/dashboard.html --snap --stats"
Sleep 450ms
Enter
Wait+Screen /Operations Console/
Sleep 2200ms

Type@22ms "chrome-cdp snap -i --stats"
Sleep 450ms
Enter
Wait+Screen /raw AX nodes/
Sleep 1600ms

Type@22ms "chrome-cdp click e4 --stats"
Sleep 450ms
Enter
Wait+Screen /# diff/
Sleep 1800ms

Type@22ms "chrome-cdp net --failed"
Sleep 450ms
Enter
Wait+Screen /failed/
Sleep 2600ms

Hide
Type "chrome-cdp stop demo >/dev/null 2>&1 || true"
Enter
Type "fuser -k 18765/tcp >/dev/null 2>&1 || true"
Enter
Type "rm -rf .demo-state .demo-config"
Enter
Sleep 800ms
Show
